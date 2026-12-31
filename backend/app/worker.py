import argparse
import asyncio
import contextlib
import logging
import signal
import socket
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from .analysis import analyze_and_store
from .database import SessionLocal
from .init_db import init_db
from .llm import close_client
from .repository import MemeRepository

logger = logging.getLogger(__name__)
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_STALE_LOCK_SECONDS = 15 * 60
DEFAULT_BATCH_SIZE = 3


def build_worker_id() -> str:
    """Return a readable unique identifier for this worker process."""
    return f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"


async def process_pending_batch(*, worker_id: str, stale_lock_seconds: int, batch_size: int) -> int:
    """Claim up to ``batch_size`` pending memes and analyse them concurrently.

    Analyses run under the shared LLM semaphore, so a backlog drains in parallel
    instead of one meme at a time.

    Args:
        worker_id: Identifier recorded on the claimed rows.
        stale_lock_seconds: Age after which another worker may reclaim a lock.
        batch_size: Maximum number of memes to claim in one pass.

    Returns:
        The number of memes claimed and analysed in this pass.
    """
    now = datetime.now(UTC)
    stale_before = (now - timedelta(seconds=stale_lock_seconds)).isoformat()
    claimed = []
    db = SessionLocal()
    try:
        repo = MemeRepository(db)
        for _ in range(batch_size):
            meme = repo.claim_pending_analysis(
                worker_id=worker_id,
                now=now.isoformat(),
                stale_before=stale_before,
            )
            if meme is None:
                break
            claimed.append(meme)
    finally:
        db.close()

    if not claimed:
        return 0

    logger.info(
        "Analysing meme_ids=%s with worker_id=%s",
        [meme.id for meme in claimed],
        worker_id,
    )
    await asyncio.gather(*(analyze_and_store(meme, worker_id=worker_id) for meme in claimed))
    return len(claimed)


async def run_worker(
    *,
    worker_id: str | None = None,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    stale_lock_seconds: int = DEFAULT_STALE_LOCK_SECONDS,
    batch_size: int = DEFAULT_BATCH_SIZE,
    once: bool = False,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Run the meme analysis worker loop.

    Args:
        worker_id: Optional stable worker identifier. A unique one is generated when omitted.
        poll_interval_seconds: Seconds to wait between empty queue polls.
        stale_lock_seconds: Age after which locked pending work can be reclaimed.
        batch_size: Maximum number of memes claimed and analysed per pass.
        once: If True, process at most one batch and exit.
        stop_event: Optional event that, when set, ends the loop after the current
            iteration. Used for graceful shutdown on SIGTERM.
    """
    init_db()
    active_worker_id = worker_id or build_worker_id()
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            processed = await process_pending_batch(
                worker_id=active_worker_id,
                stale_lock_seconds=stale_lock_seconds,
                batch_size=batch_size,
            )
            if once:
                return
            if processed:
                continue
            if stop_event is None:
                await asyncio.sleep(poll_interval_seconds)
            else:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_seconds)
                    break
                except TimeoutError:
                    pass
    finally:
        await close_client()


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments for the worker process.

    Args:
        argv: Optional argument sequence. Defaults to ``sys.argv`` when omitted.

    Returns:
        Parsed command-line namespace.
    """
    parser = argparse.ArgumentParser(description="Run the meme analysis worker.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process at most one batch of pending memes and exit.",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        help="Seconds to wait between empty queue polls.",
    )
    parser.add_argument(
        "--stale-lock-seconds",
        type=int,
        default=DEFAULT_STALE_LOCK_SECONDS,
        help="Seconds before an abandoned lock may be reclaimed.",
    )
    parser.add_argument("--worker-id", help="Optional stable worker identifier.")
    return parser.parse_args(argv)


async def _run_with_signals(args: argparse.Namespace) -> None:
    """Run the worker with a SIGTERM handler that requests graceful shutdown."""
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _on_sigterm() -> None:
        logger.info("SIGTERM received; finishing current work and stopping.")
        stop_event.set()

    # add_signal_handler is unavailable on some loops (e.g. Windows/ProactorEventLoop).
    with contextlib.suppress(NotImplementedError):
        loop.add_signal_handler(signal.SIGTERM, _on_sigterm)

    await run_worker(
        worker_id=args.worker_id,
        poll_interval_seconds=args.poll_interval,
        stale_lock_seconds=args.stale_lock_seconds,
        once=args.once,
        stop_event=stop_event,
    )


def main(argv: Sequence[str] | None = None) -> None:
    """Run the worker CLI entrypoint.

    Args:
        argv: Optional argument sequence. Defaults to ``sys.argv`` when omitted.
    """
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_run_with_signals(args))
    except KeyboardInterrupt:
        logger.info("Meme analysis worker stopped.")


if __name__ == "__main__":
    main()
