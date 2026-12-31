# Paper to Lesson

Turns a research paper (PDF) or reviewed audio transcript into a narrated lesson with a chalkboard or
whiteboard that draws in step with the audio. See `intent.md` for what it is
and `eval.md` for what "good" means.

## Run

```bash
docker compose up --build
```

Open [Learning Tutor](http://127.0.0.1:8080) in a browser on the same machine.
Docker publishes the app only on IPv4 loopback. Do not expose this single-user
installation through a reverse proxy, a tunnel, or a shared network.

Choose **Open sample lesson** for an audible whiteboard walkthrough with an
original source PDF figure and an AI-generated illustration. It needs no keys.

1. **Models**: connect an account or paste API keys and press Save. Then choose
   a provider and model for each component and save your choices.
   Or press **Use demo for lesson components** to try the app with no
   keys: it makes placeholder lessons from the paper's own sentences, with
   silent audio.
2. **Lessons**: upload a PDF, paste an arXiv / PDF link, or choose **Audio recording**
   and review the transcript before generating. Pick audience,
   length and board, and generate. If "review the plan" is ticked you edit and
   approve the plan before narration is written.
3. Open the lesson overview and choose a chapter. Use the numbered timeline
   markers to jump between chapters. Chapter 1 plays into chapter 2; later quiz
   check-ins can pause playback. **Eval report** (left panel) shows the four
   gates and per-component usage.

During **Draw Along**, generated art appears on the board at its narration cue.
Embedded PDF images can appear next to the board with their source page.
Turn on **Generate AI illustrations** for a lesson to request up to three
images from the selected provider. OpenAI is the default. If generation is
unavailable, the narration and board still play.

On a completed lesson, open **Ask** to record a question of up to 60 seconds.
Choose **Transcribe**, edit the result, then select **Ask** to send it. Use
**Transcribe** in the main navigation to upload audio and copy or download the
edited transcript without creating a lesson. Both upload workflows accept MP3,
WAV, M4A and Ogg, up to 8 minutes and 25 MiB. Audio is sent only when you
select **Transcribe**. The provider’s retention terms apply. The app keeps no
raw audio or transcript history; it stores reviewed text only for audio-source
lessons.

On a completed lesson, choose a section and open **Optional video clip** to
request a six-second, 768p MiniMax-H3 clip. This uses the configured MiniMax
pay-as-you-go key and sends the section title and narration to MiniMax. It does
not interrupt lesson generation or playback. Starting the clip pauses
narration. You can retry a known failure, but an unconfirmed submission cannot
be retried from the app because MiniMax may already have accepted it.

Keys can also be set in a `.env` file next to `docker-compose.yml` (see
`.env.example`). Data lives in two Docker volumes: `lesson-db` (Postgres) and
`lesson-data` (narration, images, video clips, and connections). Connected credentials are stored
separately from API-key settings in `/data/connections/credentials.json` inside
the app container. The file is owner-only. Treat backups of the volume as secrets.

## Remote MCP intake (opt-in)

Expose only the separate MCP service, not the local Learning Tutor app.
This integration uses Streamable HTTP with JSON responses. Use an MCP client
that accepts a configured `Authorization: Bearer <token>` header. OAuth-only
client setup and remote lesson access are not supported.

1. Choose a hostname for MCP and set `MCP_PUBLIC_ORIGIN` to its HTTPS origin,
   without a trailing slash. Create `.mcp-secrets/clients.json` with owner-only
   permissions. Map each stable client name to the lowercase SHA-256 hex digest
   of its own randomly generated token. Use at least 32 bytes of randomness
   encoded as unpadded base64url. Give the token to its client through that
   client's secret store. Do not put tokens in the JSON file, URLs, or logs.
2. Run `MCP_UID=$(id -u) MCP_GID=$(id -g) docker compose --profile mcp up --build`
   as the owner of the credential file. The extra service listens on
   `127.0.0.1:8081`. In your HTTPS ingress, forward **only** `/mcp` to that
   port, preserve the external `Host` and `Authorization` headers, and keep TLS
   verification enabled in clients. Limit bodies to 12 MiB at ingress and
   disable logging of authorization headers and request bodies. Do not
   forward the app at port 8080 or PostgreSQL. For example, use a dedicated
   Caddy site block:

   ```caddyfile
   mcp.example.org {
       handle /mcp {
           request_body {
               max_size 12582912
           }
           reverse_proxy 127.0.0.1:8081
       }
       handle {
           respond 404
       }
   }
   ```

3. Point the client at `https://mcp.example.org/mcp`. After it connects and
   discovers tools, call `submit_lesson` with a stable `idempotency_key` for
   that request, and exactly one `source` object:

   | `source.kind` | Other `source` fields |
   | --- | --- |
   | `arxiv` | `reference`: arXiv ID or `https://arxiv.org/abs/…` or `/pdf/…` link |
   | `pdf` | `filename`, `content_base64`: display name and base64-encoded PDF bytes (up to 8 MiB decoded) |
   | `text` | `text`: source text (up to 400,000 characters) |

   Optional `title`, `audience` and `length` are top-level fields. Audience
   accepts `beginner`, `undergrad`, `researcher`, or `expert`; length accepts
   `short`, `standard`, or `deep`. The defaults are `undergrad` and `standard`.
   The tool returns `submission_id` and `status`; call `get_submission_status`
   with that ID. On `busy`, wait and retry; reuse the same key with the same
   arguments if delivery was uncertain.
4. In the local app, select **MCP submissions**. Review the source and
   provider choices. Select **Approve and generate** to start generation
   (provider charges may apply) or **Reject submission** to discard the source.
   Unreviewed submissions expire after seven days. The generated lesson still
   has the usual editable plan review. MCP lessons use source text; remote PDF
   uploads do not retain the original file or its figures.

To revoke a client, remove its entry from `clients.json`. To rotate a
credential, replace its digest under the same client name and update the
client's secret. Replace the file atomically; the daemon rereads it before each
request. To turn off remote intake, remove the HTTPS route and run
`docker compose --profile mcp stop mcp`. The local app keeps working.

## Provider accounts and billing

| Models choice | Used for | Usage or charges |
| --- | --- | --- |
| ChatGPT plan | Text | Eligible ChatGPT plan usage or ChatGPT credits |
| Connected OpenRouter | Text, including available Grok models, and Eleven v3 narration | Credits on the authorized OpenRouter account |
| Direct Grok | Text | Grok developer API billing via `XAI_API_KEY` or a saved Grok key |
| OpenAI, Claude, Gemini, manual OpenRouter | Text, narration or illustrations, depending on the provider | The respective developer API key |
| ElevenLabs | Narration and Scribe v3 transcription | `ELEVENLABS_API_KEY` or a saved ElevenLabs key |
| MiniMax | Text, narration, transcription and illustrations | Select pay-as-you-go or eligible M Plan quota or Credits per use |
| MiniMax-H3 | On-demand video clip | Explicitly select pay-as-you-go; the app does not support M Plan video |

Connecting an account does not select it for any component or replace any
manual API key. The Claude, Gemini, and Grok choices do not use consumer
subscription allowances. Generated illustrations do not use ChatGPT plan usage.
Save MiniMax keys separately as `MINIMAX_API_KEY` and `MINIMAX_M_PLAN_API_KEY`,
or under the corresponding entries in **Models**. The app never switches to
the other key after an eligibility or quota error.

Use **Continue with ChatGPT** to authorize plan use or reauthorize a saved
account. Check **Manage ChatGPT usage** to see usage and limits. Use **Connect
OpenRouter** to authorize a separate inference key without pasting one.
Disconnecting OpenRouter removes that key from the app. To revoke it, use
**OpenRouter key settings**. Reconnecting creates a new key.

New lessons retain their selected models and connected accounts for background
generation. If you switch accounts or reconnect OpenRouter, a pending lesson
does not silently use the new account. **Retry with current Models settings**
explicitly applies the new selections to unfinished work. The interactive tutor
uses current settings when you ask a question.

### Live provider smoke check

Use a short, non-sensitive PDF and accept that these checks may incur charges.
Start by selecting the demo provider for all components. Then test one route at
a time:

1. Sign in with an eligible ChatGPT account, approve plan use, select **Using
   ChatGPT plan** and a listed model for **Paper reader**, then generate a lesson.
   Confirm the text returned and check ChatGPT usage.
2. Authorize OpenRouter, select **Connected OpenRouter** and a listed voice for
   **Narrator voice**, then generate another lesson and listen to it. Check
   OpenRouter activity for the connected key.
3. Save a Grok developer key, choose **Direct Grok** and a listed text model for
   **Paper reader**, then generate a lesson and verify Grok developer usage.
4. Select **ElevenLabs** for **Transcription** and submit a short, non-sensitive
   audio file. Check the transcript and ElevenLabs usage. Select an ElevenLabs
   narrator voice and verify that a separate lesson still plays.
5. Save both MiniMax key types. Select **MiniMax** and **M Plan quota or
   Credits** for Transcription. Select **MiniMax** and **Pay as you go** for
   Narrator voice and a system voice. Transcribe a recording and generate a
   lesson; check that the two operations used the intended usage sources in
   the vendor console. Validate text and opted-in illustrations one route at a
   time. A quota rejection should not switch billing sources.
6. Select **MiniMax** and **Pay as you go** for Video. Generate a clip on one
   completed lesson and verify playback and pay-as-you-go usage.

## How it is built

| Path | What |
|---|---|
| `app/agents.py` | Orchestrator and the three specialists (lesson planner, narrator, board artist) |
| `app/evals.py` | Judge and tutor agents, the eval report, offline eval CLI |
| `app/board.py`, `app/media.py` | Board timing and checks, PDF image extraction and illustration selection |
| `app/providers.py`, `app/minimax.py`, `app/elevenlabs.py` | Per-use routing and provider calls |
| `app/audio_input.py`, `app/clips.py` | Audio validation and background video jobs |
| `app/mock.py` | The no-key demo provider |
| `app/main.py` | HTTP API |
| `app/static/` | Browser player, plan review, report, model settings |

The orchestrator is code, not a model: it runs each specialist, checks the
result against the gates, sends failures back with the exact problems (two
redo rounds each), and flags whatever still fails. Each finished step is saved
to Postgres, so a restart resumes where it stopped.

## Eval

Every lesson gets a report automatically. To re-judge a finished lesson from
scratch and run the 10-question tutor set (written for "Attention Is All You
Need"):

```bash
docker compose exec app python -m app.evals <lesson-id> --tutor
```

Gate 4's multi-run checks are manual: generate the test paper three times,
restart the app container mid-run (`docker compose restart app`), and repeat
with a second provider on each component.

## Tests

Install FFmpeg for media tests and use Linux with `libseccomp.so.2` for the
isolated PDF parser tests. The Docker image includes both dependencies.
Set `TEST_CLIP_DATABASE_URL` to a disposable PostgreSQL database to also run the
clip concurrency, restart, retry, and deletion integration test.
Set `TEST_MCP_DATABASE_URL` to run the MCP HTTPS and approval integration tests.

```bash
pip install -r requirements.txt && python -m pytest tests -q
```
