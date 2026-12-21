from pathlib import Path


REFERENCE_FILE = Path(__file__).resolve().with_name("readme_en.md")
MAX_REFERENCE_CHARS = 12000


def load_api_reference() -> str:
    """Load the short English API map for both LLM providers."""
    try:
        text = REFERENCE_FILE.read_text(encoding="utf-8")
    except OSError:
        return "API reference unavailable. Use only registered Python tools."
    return text[:MAX_REFERENCE_CHARS]
