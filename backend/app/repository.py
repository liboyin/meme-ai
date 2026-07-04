import json
import re
import sqlite3
from collections.abc import Mapping
from typing import Any, Literal

from .models import Meme

FTS_TOKEN_PATTERN = re.compile(r"\w+", re.UNICODE)
SortBy = Literal["uploaded_at", "filename", "phash"]
SortOrder = Literal["asc", "desc"]

LIST_MEME_ORDER_BY: dict[tuple[SortBy, SortOrder], str] = {
    ("uploaded_at", "desc"): "uploaded_at DESC, id DESC",
    ("uploaded_at", "asc"): "uploaded_at ASC, id ASC",
    ("filename", "asc"): "filename COLLATE NOCASE ASC, id ASC",
    ("filename", "desc"): "filename COLLATE NOCASE DESC, id DESC",
    ("phash", "asc"): "phash ASC, id ASC",
    ("phash", "desc"): "phash DESC, id DESC",
}

# All columns except image_data, used by metadata-only queries.
_METADATA_COLUMNS = (
    'id, filename, mime_type, sha256, phash, uploaded_at,'
    ' description, why_funny, "references", use_cases, tags,'
    ' analysis_status, analysis_error'
)


class DuplicateMemeError(ValueError):
    """Raised when inserting a meme whose sha256 already exists."""

    def __init__(self, sha256: str, *, existing_id: int | None = None):
        self.sha256 = sha256
        self.existing_id = existing_id
        super().__init__("A meme with the same sha256 already exists.")


class MemeRepository:
    """Data-access layer for meme CRUD, search, and analysis operations."""

    def __init__(self, db: sqlite3.Connection):
        """Initialise the repository with a SQLite connection.

        Args:
            db: An open SQLite connection.
        """
        self.db = db

    @staticmethod
    def _safe_parse_tags(tags: Any) -> list[Any]:
        """Parse a tags value into a list, handling JSON strings and invalid data.

        Args:
            tags: A list, JSON string, or other value.

        Returns:
            A list of tag values, or an empty list on failure.
        """
        if isinstance(tags, list):
            return tags
        if not tags or not isinstance(tags, str):
            return []
        try:
            parsed = json.loads(tags)
        except (json.JSONDecodeError, TypeError):
            return []
        return parsed if isinstance(parsed, list) else []

    @staticmethod
    def _row_to_meme(row: sqlite3.Row) -> Meme:
        """Convert a SQLite Row to a Meme dataclass instance."""
        return Meme(**dict(row))

    @classmethod
    def _api_payload(
        cls,
        meme: Mapping[str, Any],
        *,
        include_rank: bool = False,
    ) -> dict[str, Any]:
        """Build an API-ready dict from a meme row mapping.

        Args:
            meme: A dict-like row mapping from a database query.
            include_rank: If True, include the rank/score field.

        Returns:
            Dict suitable for JSON serialisation in API responses.
        """
        payload: dict[str, Any] = {
            "id": meme.get("id"),
            "filename": meme.get("filename"),
            "mime_type": meme.get("mime_type"),
            "sha256": meme.get("sha256"),
            "uploaded_at": meme.get("uploaded_at"),
            "description": meme.get("description"),
            "why_funny": meme.get("why_funny"),
            "references": meme.get("references"),
            "use_cases": meme.get("use_cases"),
            "tags": cls._safe_parse_tags(meme.get("tags")),
            "analysis_status": meme.get("analysis_status"),
            "analysis_error": meme.get("analysis_error"),
        }
        if include_rank:
            payload["rank"] = meme.get("score")
        return payload

    def get_by_sha256(self, sha256: str) -> Meme | None:
        """Fetch a meme by its sha256 hash, or None if not found."""
        row = self.db.execute("SELECT * FROM memes WHERE sha256 = ?", (sha256,)).fetchone()
        if row is None:
            return None
        return self._row_to_meme(row)

    def create_meme(
        self,
        *,
        filename: str,
        mime_type: str,
        sha256: str,
        phash: str,
        image_data: bytes,
        uploaded_at: str,
        description: str | None = None,
        why_funny: str | None = None,
        references: str | None = None,
        use_cases: str | None = None,
        tags: str | None = None,
        analysis_status: str = "pending",
        analysis_error: str | None = None,
        thumbnail_data: bytes | None = None,
    ) -> Meme:
        """Insert a new meme row and return the created Meme.

        Args:
            filename: Original upload filename.
            mime_type: Detected image MIME type.
            sha256: Hex sha256 digest of the image bytes.
            phash: Perceptual hash hex string.
            image_data: Raw image bytes.
            uploaded_at: ISO-8601 upload timestamp.
            description: Optional analysis description.
            why_funny: Optional analysis explanation.
            references: Optional analysis references.
            use_cases: Optional analysis use cases.
            tags: Optional JSON-encoded tag list.
            analysis_status: Initial analysis status.
            analysis_error: Optional initial analysis error.
            thumbnail_data: Optional WEBP thumbnail bytes.

        Returns:
            The newly created Meme.

        Raises:
            DuplicateMemeError: If a meme with the same sha256 already exists.
        """
        try:
            cursor = self.db.execute(
                """
                INSERT INTO memes (
                    filename,
                    mime_type,
                    sha256,
                    phash,
                    image_data,
                    uploaded_at,
                    description,
                    why_funny,
                    "references",
                    use_cases,
                    tags,
                    analysis_status,
                    analysis_error,
                    thumbnail_data
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    filename,
                    mime_type,
                    sha256,
                    phash,
                    image_data,
                    uploaded_at,
                    description,
                    why_funny,
                    references,
                    use_cases,
                    tags,
                    analysis_status,
                    analysis_error,
                    thumbnail_data,
                ),
            )
        except sqlite3.IntegrityError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                existing = self.get_by_sha256(sha256)
                raise DuplicateMemeError(
                    sha256,
                    existing_id=existing.id if existing is not None else None,
                ) from exc
            raise
        self.db.commit()
        row_id = cursor.lastrowid
        if row_id is None:
            raise RuntimeError("SQLite did not return a row id for the new meme.")
        meme = self.get_full(row_id)
        if meme is None:
            raise RuntimeError("Failed to load newly created meme.")
        return meme

    def get_full(self, meme_id: int) -> Meme | None:
        """Fetch a meme by ID including image_data, or None if not found."""
        row = self.db.execute("SELECT * FROM memes WHERE id = ?", (meme_id,)).fetchone()
        if row is None:
            return None
        return self._row_to_meme(row)

    def get_thumbnail(self, meme_id: int) -> tuple[bytes, str, str] | None:
        """Fetch a meme's thumbnail bytes, media type, and sha256, or None if not found.

        Serves the stored WEBP thumbnail when present and only reads the large
        original BLOB as a fallback for rows created before thumbnails existed.

        Args:
            meme_id: ID of the meme whose thumbnail to fetch.

        Returns:
            Tuple of (image bytes, media type, sha256), or None if the meme
            does not exist.
        """
        row = self.db.execute(
            "SELECT thumbnail_data, sha256 FROM memes WHERE id = ?", (meme_id,)
        ).fetchone()
        if row is None:
            return None
        if row["thumbnail_data"] is not None:
            return row["thumbnail_data"], "image/webp", row["sha256"]
        fallback = self.db.execute(
            "SELECT image_data, mime_type FROM memes WHERE id = ?", (meme_id,)
        ).fetchone()
        if fallback is None:
            return None
        return fallback["image_data"], fallback["mime_type"], row["sha256"]

    @staticmethod
    def _list_order_by(sort_by: SortBy, sort_order: SortOrder) -> str:
        """Return the SQL ORDER BY clause for the given sort parameters.

        Raises:
            ValueError: If the sort combination is not supported.
        """
        try:
            return LIST_MEME_ORDER_BY[(sort_by, sort_order)]
        except KeyError as exc:
            raise ValueError(f"Unsupported meme sort: {sort_by} {sort_order}") from exc

    def get_metadata(self, meme_id: int) -> dict | None:
        """Fetch a single meme's metadata without loading image_data."""
        row = self.db.execute(
            f"SELECT {_METADATA_COLUMNS} FROM memes WHERE id = ?", (meme_id,)
        ).fetchone()
        if row is None:
            return None
        return self._api_payload(dict(row))

    def list_memes(
        self,
        page: int,
        page_size: int,
        *,
        sort_by: SortBy = "uploaded_at",
        sort_order: SortOrder = "desc",
    ) -> tuple[list[dict], int]:
        """Return a paginated list of meme metadata dicts and the total count.

        Args:
            page: 1-based page number.
            page_size: Number of items per page.
            sort_by: Column to sort by.
            sort_order: Ascending or descending.

        Returns:
            Tuple of (list of meme API payloads, total meme count).
        """
        order_by = self._list_order_by(sort_by, sort_order)
        total_row = self.db.execute("SELECT COUNT(*) AS total FROM memes").fetchone()
        total = int(total_row["total"]) if total_row is not None else 0
        rows = self.db.execute(
            f"""
            SELECT {_METADATA_COLUMNS} FROM memes
            ORDER BY {order_by}
            LIMIT ? OFFSET ?
            """,
            (page_size, (page - 1) * page_size),
        ).fetchall()
        return [self._api_payload(dict(row)) for row in rows], total

    def pending_statuses(self) -> list[dict]:
        """Return id and analysis_status for all pending or errored memes."""
        rows = self.db.execute(
            """
            SELECT id, analysis_status
            FROM memes
            WHERE analysis_status IN ('pending', 'error')
            ORDER BY id DESC
            """
        ).fetchall()
        return [{"id": row["id"], "analysis_status": row["analysis_status"]} for row in rows]

    def claim_pending_analysis(self, *, worker_id: str, now: str, stale_before: str) -> Meme | None:
        """Lock and return the next pending meme for worker analysis.

        The public ``analysis_status`` remains ``pending`` while a worker owns
        the row. Lock fields are private queue metadata, so the frontend can
        keep polling the existing status contract.

        Args:
            worker_id: Stable identifier for the worker process claiming work.
            now: Current UTC timestamp to store as the lock time.
            stale_before: Lock timestamps at or before this value may be reclaimed.

        Returns:
            The claimed meme including image bytes, or ``None`` when no work is available.
        """
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute(
                """
                SELECT id
                FROM memes
                WHERE analysis_status = 'pending'
                  AND (analysis_locked_at IS NULL OR analysis_locked_at <= ?)
                ORDER BY id ASC
                LIMIT 1
                """,
                (stale_before,),
            ).fetchone()
            if row is None:
                self.db.commit()
                return None

            meme_id = int(row["id"])
            self.db.execute(
                """
                UPDATE memes
                SET analysis_locked_at = ?,
                    analysis_worker_id = ?,
                    analysis_attempts = analysis_attempts + 1
                WHERE id = ? AND analysis_status = 'pending'
                """,
                (now, worker_id, meme_id),
            )
            locked = self.db.execute("SELECT * FROM memes WHERE id = ?", (meme_id,)).fetchone()
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

        if locked is None:
            return None
        return self._row_to_meme(locked)

    def update_analysis(
        self,
        meme_id: int,
        payload: dict,
        status: str,
        error: str | None = None,
        *,
        worker_id: str | None = None,
    ) -> None:
        """Store LLM analysis results for a meme.

        Only applies the update when the meme still has ``analysis_status =
        'pending'``.  This makes the call a no-op if the meme was deleted or
        if the user manually edited the metadata while analysis was in-flight
        (which sets the status to ``'done'`` via ``update_search_fields``).

        Args:
            meme_id: ID of the meme to update.
            payload: Dict with description, why_funny, references, use_cases, tags.
            status: New analysis_status value (e.g. "done").
            error: Optional error message.
            worker_id: Optional worker owner required to match before updating.
        """
        cursor = self.db.execute(
            """
            UPDATE memes
            SET description = ?,
                why_funny = ?,
                "references" = ?,
                use_cases = ?,
                tags = ?,
                analysis_status = ?,
                analysis_error = ?,
                analysis_locked_at = NULL,
                analysis_worker_id = NULL
            WHERE id = ? AND analysis_status = 'pending'
              AND (? IS NULL OR analysis_worker_id = ?)
            """,
            (
                payload.get("description"),
                payload.get("why_funny"),
                payload.get("references"),
                payload.get("use_cases"),
                json.dumps(payload.get("tags", [])),
                status,
                error,
                meme_id,
                worker_id,
                worker_id,
            ),
        )
        if cursor.rowcount:
            self.db.commit()

    def update_search_fields(self, meme_id: int, payload: Mapping[str, Any]) -> dict | None:
        """Overwrite a meme's searchable fields and mark analysis as done.

        Runs a single UPDATE rather than a prior existence-check SELECT.
        If no row is matched, returns ``None``.

        Args:
            meme_id: ID of the meme to update.
            payload: Dict with description, why_funny, references, use_cases, tags.

        Returns:
            Updated meme metadata dict, or None if the meme doesn't exist.
        """
        cursor = self.db.execute(
            """
            UPDATE memes
            SET description = ?, why_funny = ?, "references" = ?,
                use_cases = ?, tags = ?, analysis_status = ?, analysis_error = NULL,
                analysis_locked_at = NULL, analysis_worker_id = NULL
            WHERE id = ?
            """,
            (
                payload.get("description"),
                payload.get("why_funny"),
                payload.get("references"),
                payload.get("use_cases"),
                json.dumps(payload.get("tags", [])),
                "done",
                meme_id,
            ),
        )
        if not cursor.rowcount:
            return None
        self.db.commit()
        return self.get_metadata(meme_id)

    def set_error(self, meme_id: int, message: str, *, worker_id: str | None = None) -> None:
        """Mark a pending meme's analysis as errored with the given message.

        Args:
            meme_id: ID of the meme to mark as errored.
            message: Error message to truncate and store.
            worker_id: Optional worker owner required to match before updating.
        """
        cursor = self.db.execute(
            """
            UPDATE memes
            SET analysis_status = ?,
                analysis_error = ?,
                analysis_locked_at = NULL,
                analysis_worker_id = NULL
            WHERE id = ? AND analysis_status = 'pending'
              AND (? IS NULL OR analysis_worker_id = ?)
            """,
            ("error", message[:200], meme_id, worker_id, worker_id),
        )
        if cursor.rowcount:
            self.db.commit()

    def delete(self, meme_id: int) -> bool:
        """Delete a meme by ID. Returns True if a row was deleted."""
        cursor = self.db.execute("DELETE FROM memes WHERE id = ?", (meme_id,))
        deleted = cursor.rowcount > 0
        if deleted:
            self.db.commit()
        return deleted

    @staticmethod
    def _build_fts_query(query: str) -> str:
        """Convert a user query into an FTS5 MATCH expression with prefix wildcards."""
        tokens: list[str] = []
        seen: set[str] = set()
        for token in FTS_TOKEN_PATTERN.findall(query.lower()):
            if token not in seen:
                seen.add(token)
                tokens.append(f"{token}*")
        return " OR ".join(tokens)

    def search_fts(self, query: str, limit: int = 20) -> list[dict]:
        """Search memes using FTS5 full-text search, ranked by BM25.

        Args:
            query: User search string.
            limit: Maximum number of results.

        Returns:
            List of meme API payloads with rank scores.
        """
        fts_query = self._build_fts_query(query)
        if not fts_query:
            return []

        rows = self.db.execute(
            """
            SELECT
                   m.id,
                   m.filename,
                   m.mime_type,
                   m.sha256,
                   m.uploaded_at,
                   m.description,
                   m.why_funny,
                   m."references" AS "references",
                   m.use_cases,
                   m.tags,
                   m.analysis_status,
                   m.analysis_error,
                   bm25(memes_fts) AS score
            FROM memes_fts
            JOIN memes m ON m.id = memes_fts.rowid
            WHERE memes_fts MATCH ?
            ORDER BY score
            LIMIT ?
            """,
            (fts_query, limit),
        ).fetchall()
        return [self._api_payload(dict(row), include_rank=True) for row in rows]
