import json
from dataclasses import dataclass


def parse_tags(value: object) -> list:
    """Parse a stored tags value into a list.

    Args:
        value: A list, a JSON-encoded string, or any other value.

    Returns:
        The parsed list, or an empty list when the value is missing or invalid.
    """
    if isinstance(value, list):
        return value
    if not value or not isinstance(value, str):
        return []
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


@dataclass(slots=True)
class MemeMetadata:
    """Meme fields exposed by the API, without the image or thumbnail BLOBs.

    ``tags`` holds the raw JSON string as stored; the Pydantic response schemas
    parse it into a list. ``rank`` is only populated for search results.
    """

    id: int
    filename: str
    mime_type: str
    sha256: str
    uploaded_at: str
    description: str | None
    why_funny: str | None
    references: str | None
    use_cases: str | None
    tags: str | None
    analysis_status: str
    analysis_error: str | None
    rank: float | None = None


@dataclass(slots=True)
class Meme:
    """Data class representing a meme row from the database."""

    id: int
    filename: str
    mime_type: str
    sha256: str
    phash: str
    image_data: bytes
    uploaded_at: str
    description: str | None = None
    why_funny: str | None = None
    references: str | None = None
    use_cases: str | None = None
    tags: str | None = None
    analysis_status: str = "pending"
    analysis_error: str | None = None
    analysis_locked_at: str | None = None
    analysis_worker_id: str | None = None
    analysis_attempts: int = 0
    thumbnail_data: bytes | None = None
