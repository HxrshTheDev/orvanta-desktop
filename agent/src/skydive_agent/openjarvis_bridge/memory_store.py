"""Isolated SQLite/FTS5 memory store for OpenJarvis inside Skydive.

Uses Python 3.13's built-in sqlite3 + ENABLE_FTS5 so no compiled Rust extension
is required for portable Windows builds, and redacts credentials before write.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.events import EventBus, EventType, get_event_bus
from openjarvis.tools.storage._stubs import MemoryBackend, RetrievalResult
from openjarvis.tools.storage.chunking import ChunkConfig
from openjarvis.tools.storage.ingest import ingest_path
from skydive_agent.redact import redact

_SENSITIVE_SOURCE_PARTS = (
    ".env",
    ".hermes",
    ".ssh",
    ".aws",
    ".gnupg",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "secrets",
)


def is_sensitive_ingest_path(path: Path) -> bool:
    """Return True if *path* looks like a credential/private key location."""
    lower = str(path.resolve()).replace("/", "\\").lower()
    name = path.name.lower()
    if name in (".env", ".npmrc", ".netrc", ".pypirc") or name.startswith(".env."):
        return True
    if name.endswith((".pem", ".key", ".pfx", ".p12")):
        return True
    return any(part in lower for part in _SENSITIVE_SOURCE_PARTS)


class SkydiveSQLiteMemory(MemoryBackend):
    """Pure-Python SQLite FTS5 backend matching OpenJarvis's MemoryBackend ABC."""

    backend_id: str = "skydive-sqlite-fts5"

    def __init__(self, db_path: str | Path, *, bus: EventBus | None = None) -> None:
        self._db_path = ":memory:" if str(db_path) == ":memory:" else str(Path(db_path).resolve())
        self._bus = bus or get_event_bus()
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._fts5 = self._has_fts5()
        self._init_schema()

    def _has_fts5(self) -> bool:
        try:
            opts = self._conn.execute("PRAGMA compile_options").fetchall()
            return any("FTS5" in row[0].upper() for row in opts)
        except sqlite3.Error:
            return False

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    metadata TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                )
                """
            )
            if self._fts5:
                self._conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts
                    USING fts5(content, source, content='documents', content_rowid='rowid', tokenize='porter unicode61')
                    """
                )
                self._conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS documents_fts_ai AFTER INSERT ON documents BEGIN
                        INSERT INTO documents_fts(rowid, content, source)
                        VALUES (new.rowid, new.content, new.source);
                    END
                    """
                )
                self._conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS documents_fts_ad AFTER DELETE ON documents BEGIN
                        INSERT INTO documents_fts(documents_fts, rowid, content, source)
                        VALUES ('delete', old.rowid, old.content, old.source);
                    END
                    """
                )

    def store(
        self,
        content: str,
        *,
        source: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        clean_content = redact(str(content or "")).strip()
        if not clean_content:
            raise ValueError("Cannot store empty memory content")
        doc_id = uuid.uuid4().hex
        now = time.time()
        meta_json = json.dumps(metadata or {}, default=str)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO documents (id, content, source, metadata, created_at) VALUES (?, ?, ?, ?, ?)",
                (doc_id, clean_content, str(source or ""), meta_json, now),
            )
        self._bus.publish(
            EventType.MEMORY_STORE,
            {"backend": self.backend_id, "doc_id": doc_id, "source": str(source or "")},
        )
        return doc_id

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        q = str(query or "").strip()
        if not q:
            return []
        limit = max(1, min(int(top_k), 50))
        results: list[RetrievalResult] = []
        with self._lock:
            if self._fts5:
                terms = re.findall(r"\w+", q)
                if terms:
                    fts_query = " OR ".join(f'"{t}"' for t in terms[:12])
                    try:
                        rows = self._conn.execute(
                            """
                            SELECT d.id, d.content, d.source, d.metadata, d.created_at,
                                   bm25(documents_fts) AS rank_score
                            FROM documents_fts
                            JOIN documents d ON documents_fts.rowid = d.rowid
                            WHERE documents_fts MATCH ?
                            ORDER BY rank_score ASC, d.created_at DESC
                            LIMIT ?
                            """,
                            (fts_query, limit),
                        ).fetchall()
                        for doc_id, content, source, meta_raw, created_at, rank_score in rows:
                            results.append(
                                RetrievalResult(
                                    content=content,
                                    score=round(-float(rank_score or 0.0), 4),
                                    source=source,
                                    metadata={
                                        **json.loads(meta_raw or "{}"),
                                        "doc_id": doc_id,
                                        "created_at": created_at,
                                    },
                                )
                            )
                    except sqlite3.Error:
                        results = []
            if not results:
                like_pat = f"%{q}%"
                rows = self._conn.execute(
                    """
                    SELECT id, content, source, metadata, created_at
                    FROM documents
                    WHERE content LIKE ? OR source LIKE ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (like_pat, like_pat, limit),
                ).fetchall()
                for doc_id, content, source, meta_raw, created_at in rows:
                    results.append(
                        RetrievalResult(
                            content=content,
                            score=1.0,
                            source=source,
                            metadata={
                                **json.loads(meta_raw or "{}"),
                                "doc_id": doc_id,
                                "created_at": created_at,
                            },
                        )
                    )
        self._bus.publish(
            EventType.MEMORY_RETRIEVE,
            {"backend": self.backend_id, "query": redact(q), "num_results": len(results)},
        )
        return results

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, content, source, metadata, created_at FROM documents ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        return [
            {
                "id": doc_id,
                "content": content,
                "source": source,
                "metadata": json.loads(meta_raw or "{}"),
                "created_at": created_at,
            }
            for doc_id, content, source, meta_raw, created_at in rows
        ]

    def delete(self, doc_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            return cur.rowcount > 0

    def clear(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM documents")

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM documents").fetchone()
            return int(row[0]) if row else 0

    def ingest_consented_path(
        self,
        path: str | Path,
        *,
        chunk_size: int = 512,
        chunk_overlap: int = 64,
    ) -> dict[str, Any]:
        target = Path(path).expanduser().resolve()
        if not target.exists():
            raise FileNotFoundError(f"Path not found: {target}")
        if is_sensitive_ingest_path(target):
            raise PermissionError(f"Refused to index sensitive path: {target}")
        chunks = ingest_path(target, config=ChunkConfig(chunk_size=chunk_size, chunk_overlap=chunk_overlap))
        doc_ids: list[str] = []
        for ch in chunks:
            doc_id = self.store(
                ch.content,
                source=ch.source or str(target),
                metadata={"chunk_index": ch.index},
            )
            doc_ids.append(doc_id)
        return {"ok": True, "path": str(target), "chunks": len(doc_ids), "doc_ids": doc_ids}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
