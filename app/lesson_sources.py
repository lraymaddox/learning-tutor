"""Source and lesson options shared by local creation and MCP intake."""
import io

LENGTHS = {"short": (5, 3), "standard": (15, 5), "deep": (30, 8)}
AUDIENCES = {
    "beginner": "a curious beginner with no background in the field",
    "undergrad": "an undergraduate studying the field",
    "researcher": "a researcher from a different field",
    "expert": "an expert who only wants the paper's contributions",
}
PAPER_LIMIT = 400_000
MIN_PDF_WORDS = 200


def pdf_reader(data):
    from pypdf import PdfReader

    return PdfReader(io.BytesIO(data))
