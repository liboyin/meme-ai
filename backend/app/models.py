from dataclasses import dataclass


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
