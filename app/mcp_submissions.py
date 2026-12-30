"""Persistence shared by remote intake and local approval."""
import asyncio
import logging
from uuid import uuid4

from psycopg import Error as DatabaseError

from . import db

PENDING_LIMIT = 20

STATUS = """CASE
    WHEN s.decision = 'approved' THEN coalesce(l.status, 'removed')
    WHEN s.decision = 'pending' AND s.expires_at <= now() THEN 'expired'
    WHEN s.decision = 'pending' THEN 'pending_approval'
    ELSE s.decision END"""
STATUS_QUERY = f"""SELECT s.id, s.fingerprint, {STATUS} AS status
                   FROM mcp_submissions s LEFT JOIN lessons l ON l.id = s.lesson_id"""


class IntakeError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def busy():
    return IntakeError("busy", "Intake is busy or your pending queue is full. Try again later.")


def result(row):
    return {"submission_id": str(row["id"]), "status": row["status"]}


def repeat(row, fingerprint):
    if row["fingerprint"] != fingerprint:
        raise IntakeError("conflict", "This idempotency key was already used for a different submission.")
    return result(row)


async def replay(client, key, fingerprint):
    row = await db.one(STATUS_QUERY + " WHERE s.client_id=%s AND s.idempotency_key=%s", client, key)
    return repeat(row, fingerprint) if row else None


async def status(client, submission_id):
    row = await db.one(STATUS_QUERY + " WHERE s.client_id=%s AND s.id=%s", client, submission_id)
    if row is None:
        raise IntakeError("not_found", "No such submission.")
    return result(row)


async def save(client, key, fingerprint, title, kind, reference, text, audience, length):
    async with db.pool.connection() as conn, conn.transaction():
        # Serialize the per-client quota check and insert, including concurrent retries.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("mcp:" + client,))
        cur = await conn.execute(STATUS_QUERY + " WHERE s.client_id=%s AND s.idempotency_key=%s", (client, key))
        row = await cur.fetchone()
        if row:
            return repeat(row, fingerprint)
        cur = await conn.execute(
            """SELECT count(*) AS total FROM mcp_submissions
               WHERE client_id=%s AND decision='pending' AND expires_at > now()""", (client,),
        )
        if (await cur.fetchone())["total"] >= PENDING_LIMIT:
            raise busy()
        submission_id = uuid4()
        await conn.execute(
            """INSERT INTO mcp_submissions
               (id, client_id, idempotency_key, fingerprint, title, source_kind, source_ref, source_text, audience, length)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (submission_id, client, key, fingerprint, title, kind, reference, text, audience, length),
        )
        return {"submission_id": str(submission_id), "status": "pending_approval"}


async def pending():
    return await db.q(
        """SELECT id, client_id, title, source_kind, source_ref, audience, length, created_at
           FROM mcp_submissions WHERE decision='pending' AND expires_at > now() ORDER BY created_at, id""",
    )


async def inspect(submission_id):
    return await db.one(
        """SELECT id, client_id, title, source_kind, source_ref, source_text, audience, length
           FROM mcp_submissions WHERE id=%s AND decision='pending' AND expires_at > now()""", submission_id,
    )


async def decide(submission_id, routing=None):
    async with db.pool.connection() as conn, conn.transaction():
        cur = await conn.execute("SELECT * FROM mcp_submissions WHERE id=%s FOR UPDATE", (submission_id,))
        row = await cur.fetchone()
        if row is None:
            raise IntakeError("not_found", "No such submission.")
        if row["decision"] == "approved" and routing is not None and row["lesson_id"]:
            return {"lesson_id": str(row["lesson_id"])}, None
        if row["decision"] == "rejected" and routing is None:
            return {"status": "rejected"}, None
        decision = "approved" if routing is not None else "rejected"
        cur = await conn.execute(
            """UPDATE mcp_submissions SET decision=%s, source_text=NULL, title='', source_ref='', settled_at=now()
               WHERE id=%s AND decision='pending' AND expires_at > clock_timestamp() RETURNING id""",
            (decision, submission_id),
        )
        if not await cur.fetchone():
            raise IntakeError("conflict", "This submission is no longer pending.")
        if decision == "rejected":
            return {"status": "rejected"}, None
        lesson_id = uuid4()
        options = {"audience": row["audience"], "length": row["length"], "board": "chalk", "review": True,
                   "generate_images": False, "source_kind": "text" if row["source_kind"] == "text" else "pdf"}
        await conn.execute(
            "INSERT INTO lessons(id,title,options,paper_text,state) VALUES (%s,%s,%s,%s,%s)",
            (lesson_id, row["title"], db.Jsonb(options), row["source_text"],
             db.Jsonb({"source_images": [], "routing": routing})),
        )
        await conn.execute("UPDATE mcp_submissions SET lesson_id=%s WHERE id=%s", (lesson_id, submission_id))
        return {"lesson_id": str(lesson_id)}, lesson_id


async def delete_lesson(lesson_id):
    async with db.pool.connection() as conn, conn.transaction():
        await conn.execute("UPDATE mcp_submissions SET settled_at=now() WHERE lesson_id=%s", (lesson_id,))
        await conn.execute("DELETE FROM lessons WHERE id=%s", (lesson_id,))


async def expire_and_purge():
    await db.q(
        """UPDATE mcp_submissions
           SET decision='expired', source_text=NULL, title='', source_ref='', settled_at=expires_at
           WHERE decision='pending' AND expires_at <= now()""",
    )
    await db.q(
        "DELETE FROM mcp_submissions WHERE lesson_id IS NULL AND settled_at <= now() - interval '30 days'",
    )


async def maintain():
    while True:
        try:
            await expire_and_purge()
        except DatabaseError:
            logging.getLogger(__name__).warning("Could not clean up expired MCP submissions.")
        await asyncio.sleep(60)
