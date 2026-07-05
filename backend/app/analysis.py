import logging

from .config import get_settings
from .database import SessionLocal
from .llm import LLM_UNAVAILABLE_MESSAGE, analyze_image
from .models import Meme
from .repository import MemeRepository


logger = logging.getLogger(__name__)

# A meme that crashes the worker mid-analysis stays pending and is reclaimed
# after its lock goes stale, so cap the retries: once a claim pushes attempts to
# this many, give up and mark it errored instead of looping on it forever.
MAX_ANALYSIS_ATTEMPTS = 3


async def analyze_and_store(meme: Meme, *, worker_id: str | None = None) -> None:
    """Run LLM analysis on an already-claimed meme and persist the results.

    Takes the Meme the worker already claimed (image bytes included) rather than
    re-fetching it on a new connection. Persisting updates stay conditional on
    ``analysis_status = 'pending'`` and worker ownership, so a manual metadata
    edit that completes during analysis still wins. Gives up and marks the meme
    errored once it has been claimed too many times.

    Args:
        meme: The claimed meme, including its image bytes.
        worker_id: Optional worker owner that must still match the row lock.
    """
    db = SessionLocal()
    repo = MemeRepository(db)
    try:
        if meme.analysis_attempts >= MAX_ANALYSIS_ATTEMPTS:
            repo.set_error(
                meme.id,
                f"Analysis abandoned after {meme.analysis_attempts} attempts.",
                worker_id=worker_id,
            )
            return
        if not get_settings().openai_api_key:
            repo.set_error(meme.id, LLM_UNAVAILABLE_MESSAGE, worker_id=worker_id)
            return
        try:
            payload = await analyze_image(meme.image_data, meme.mime_type)
            repo.update_analysis(meme.id, payload, "done", worker_id=worker_id)
        except Exception as exc:
            logger.exception("Meme analysis failed for meme_id=%s", meme.id)
            repo.set_error(meme.id, str(exc), worker_id=worker_id)
    finally:
        db.close()
