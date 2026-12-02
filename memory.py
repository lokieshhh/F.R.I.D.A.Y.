"""Structured 3-layer persistent SQLite memory for FRIDAY (Profile, Episodic Logs, and FTS5 Recall)."""

from __future__ import annotations

import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable

import config

_db_lock = threading.Lock()
_initialized_dbs: set[str] = set()

_CITY_PATTERN = re.compile(
    r"\b(?:i live in|i am from|i'm from|my city is)\s+([A-Za-z][A-Za-z\s.-]{1,35}?)(?:[.,!?]|$)",
    re.IGNORECASE,
)


def new_session_id() -> str:
    """Return a short unique session identifier."""
    return uuid.uuid4().hex[:12]


@contextmanager
def db():
    """Open and initialize FRIDAY's local SQLite database safely (WAL mode + FTS5)."""
    db_path = config.DB_PATH
    db_key = str(db_path)
    with _db_lock:
        conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            if db_key not in _initialized_dbs:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS notes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        title TEXT NOT NULL,
                        content TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS todos (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        task TEXT NOT NULL,
                        done INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS memories (
                        key TEXT PRIMARY KEY,
                        category TEXT NOT NULL,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS conversations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL,
                        summarized INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS session_summaries (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        turns_count INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                        source_type UNINDEXED,
                        ref_id UNINDEXED,
                        title,
                        body,
                        created_at UNINDEXED
                    )
                    """
                )
                _backfill_fts_if_empty(conn)
                _initialized_dbs.add(db_key)
            yield conn
            conn.commit()
        finally:
            conn.close()


def _backfill_fts_if_empty(conn: sqlite3.Connection) -> None:
    """Index pre-existing notes/facts/summaries once when upgrading an existing DB."""
    count = conn.execute("SELECT COUNT(*) FROM memory_fts").fetchone()[0]
    if count > 0:
        return
    for r in conn.execute("SELECT id, title, content, created_at FROM notes").fetchall():
        conn.execute(
            "INSERT INTO memory_fts (source_type, ref_id, title, body, created_at) VALUES (?, ?, ?, ?, ?)",
            ("note", str(r["id"]), r["title"], r["content"], r["created_at"]),
        )
    for r in conn.execute("SELECT key, category, value, updated_at FROM memories").fetchall():
        conn.execute(
            "INSERT INTO memory_fts (source_type, ref_id, title, body, created_at) VALUES (?, ?, ?, ?, ?)",
            ("fact", r["key"], f"{r['key']} ({r['category']})", r["value"], r["updated_at"]),
        )


def upsert_fts_entry(
    conn: sqlite3.Connection,
    source_type: str,
    ref_id: str,
    title: str,
    body: str,
    created_at: str,
) -> None:
    """Insert or replace one entry in the FTS5 index."""
    conn.execute(
        "DELETE FROM memory_fts WHERE source_type = ? AND ref_id = ?",
        (source_type, str(ref_id)),
    )
    conn.execute(
        "INSERT INTO memory_fts (source_type, ref_id, title, body, created_at) VALUES (?, ?, ?, ?, ?)",
        (source_type, str(ref_id), title, body, created_at),
    )


def delete_fts_entry(conn: sqlite3.Connection, source_type: str, ref_id: str) -> None:
    conn.execute(
        "DELETE FROM memory_fts WHERE source_type = ? AND ref_id = ?",
        (source_type, str(ref_id)),
    )


def get_memory_summary(limit: int = 12) -> str:
    """Return Layer-1 core profile facts for system prompt injection."""
    with db() as conn:
        rows = conn.execute(
            "SELECT key, category, value FROM memories ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    if not rows:
        return ""
    lines = [f"- {r['key']} ({r['category']}): {r['value']}" for r in rows]
    return "Known personal facts about the user:\n" + "\n".join(lines)


def log_turn(session_id: str, user_text: str, assistant_text: str) -> None:
    """Persist one completed dialogue exchange to Layer-2 episodic logs and FTS5."""
    u = (user_text or "").strip()
    a = (assistant_text or "").strip()
    if not u and not a:
        return
    now = datetime.now().isoformat(timespec="seconds")
    with db() as conn:
        if u:
            cur_u = conn.execute(
                "INSERT INTO conversations (session_id, role, content, summarized, created_at) VALUES (?, 'user', ?, 0, ?)",
                (session_id, u, now),
            )
            upsert_fts_entry(conn, "turn", f"u_{cur_u.lastrowid}", "User said", u, now)
        if a:
            cur_a = conn.execute(
                "INSERT INTO conversations (session_id, role, content, summarized, created_at) VALUES (?, 'assistant', ?, 0, ?)",
                (session_id, a, now),
            )
            upsert_fts_entry(conn, "turn", f"a_{cur_a.lastrowid}", "FRIDAY replied", a, now)


def maybe_capture_profile_fact(user_text: str) -> None:
    """Conservatively capture explicit location disclosures without cluttering facts."""
    match = _CITY_PATTERN.search((user_text or "").strip())
    if not match:
        return
    city = match.group(1).strip(" .,-!?")
    if 2 <= len(city) <= 35:
        now = datetime.now().isoformat(timespec="seconds")
        with db() as conn:
            conn.execute(
                """
                INSERT INTO memories (key, category, value, updated_at)
                VALUES ('user_city', 'personal', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (city, now),
            )
            upsert_fts_entry(conn, "fact", "user_city", "user_city (personal)", city, now)


def load_recent_history(limit: int = 6) -> list[dict[str, str]]:
    """Restore the most recent dialogue turns cleanly across restarts."""
    with db() as conn:
        rows = conn.execute(
            "SELECT role, content FROM conversations ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def summarize_unsaved_turns(
    session_id: str,
    summarizer_fn: Callable[[str], str] | None = None,
    min_messages: int = 6,
) -> dict[str, Any]:
    """Compress unsummarized session turns into a durable Layer-2 episodic summary."""
    with db() as conn:
        rows = conn.execute(
            "SELECT id, role, content FROM conversations WHERE session_id = ? AND summarized = 0 ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        if len(rows) < min_messages:
            return {"status": "skipped", "reason": "too_few_turns", "count": len(rows)}

        transcript = "\n".join(f"{r['role'].capitalize()}: {r['content']}" for r in rows[-20:])
        summary = ""
        if summarizer_fn is not None:
            try:
                summary = (summarizer_fn(transcript) or "").strip()
            except Exception:
                summary = ""
        if not summary:
            # Fast offline/fallback digest keeping first & latest user topics
            user_lines = [r["content"] for r in rows if r["role"] == "user"]
            summary = "Discussed: " + "; ".join(line[:90] for line in user_lines[:4])

        now = datetime.now().isoformat(timespec="seconds")
        cur = conn.execute(
            "INSERT INTO session_summaries (session_id, summary, turns_count, created_at) VALUES (?, ?, ?, ?)",
            (session_id, summary, len(rows), now),
        )
        ids = [r["id"] for r in rows]
        placeholders = ",".join("?" for _ in ids)
        conn.execute(f"UPDATE conversations SET summarized = 1 WHERE id IN ({placeholders})", ids)
        upsert_fts_entry(conn, "summary", str(cur.lastrowid), f"Session {session_id}", summary, now)
        return {"status": "summarized", "id": cur.lastrowid, "turns": len(rows), "summary": summary}


def _fts_query_tokens(text: str) -> str:
    words = re.findall(r"[A-Za-z0-9]{2,}", text or "")
    stop = {"what", "when", "where", "which", "about", "remember", "recall", "did", "with", "that", "this", "from", "have", "your", "friday"}
    terms = [w for w in words if w.lower() not in stop]
    if not terms:
        terms = words
    return " OR ".join(f'"{t}"' for t in terms[:8])


def search_fts(query: str, limit: int = 5, source_types: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """Search facts, notes, episodic summaries, and past turns via SQLite FTS5 BM25."""
    fts_q = _fts_query_tokens(query)
    if not fts_q:
        return []

    sql = (
        "SELECT source_type, ref_id, title, body, created_at, bm25(memory_fts) AS rank "
        "FROM memory_fts WHERE memory_fts MATCH ?"
    )
    params: list[Any] = [fts_q]
    if source_types:
        placeholders = ",".join("?" for _ in source_types)
        sql += f" AND source_type IN ({placeholders})"
        params.extend(source_types)
    sql += " ORDER BY rank LIMIT ?"
    params.append(limit)

    with db() as conn:
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            like = f"%{query.strip()}%"
            rows = conn.execute(
                "SELECT source_type, ref_id, title, body, created_at FROM memory_fts "
                "WHERE title LIKE ? OR body LIKE ? LIMIT ?",
                (like, like, limit),
            ).fetchall()
    return [dict(r) for r in rows]


def search_relevant_context(user_text: str, limit: int = 3) -> str:
    """Automatically surface compact matching notes/summaries/memories for the current turn."""
    # Prefer durable sources (summary, note, fact) first, then past turns
    hits = search_fts(user_text, limit=limit, source_types=("summary", "note", "fact"))
    if not hits:
        return ""
    lines = [f"- [{h['source_type']}] {h['title']}: {str(h['body'])[:140]}" for h in hits]
    return "Relevant recalled context:\n" + "\n".join(lines)
