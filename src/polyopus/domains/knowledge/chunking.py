"""Knowledge chunking, token estimation and per-KB FTS5 helpers (LV3-02 split)."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection

TENANT = "default"

# docs/13 §3.2.1 CJK estimation: ~1.6 chars per token for Chinese
CHARS_PER_TOKEN = 1.6
TARGET_MIN_TOKENS = 400
TARGET_MAX_TOKENS = 800
OVERLAP_RATIO = 0.12  # spec: 10-15%
# FTS5 bm25() is negative: more negative = stronger match. Abstain only when
# the best hit is barely above zero (weak single-token overlap); zero rows also
# abstain. (The old `< -7` comparison rejected strong multi-term matches.)
ABSTAIN_BM25 = -0.75
TOP_K = 8

FTS_PREFIX = "kb_chunks_fts"


def fts_table(kb_id: str) -> str:
    """One FTS5 table PER KB: BM25's IDF is computed over the whole virtual
    table, so a shared index lets other KBs' chunks dilute this KB's scores
    (seen as false abstains once several KBs exist). kb ids are hex, safe
    as an identifier suffix."""
    return f"{FTS_PREFIX}_{kb_id}"


def _bigram_tokens(text: str) -> str:
    """CJK-aware lexical tokens: bigrams (plus singles) space-joined for FTS5.

    unicode61 does not segment CJK, so we tokenize ourselves. Runs are pulled
    by regex — whitespace splitting would keep "备份，保留" glued as one token.
    Punctuation is dropped, not treated as a word boundary.
    """
    tokens: list[str] = []
    for run in re.findall(r"[一-鿿]+|[A-Za-z0-9_.\-/]+", text):
        if re.match(r"[一-鿿]", run):
            if len(run) == 1:
                tokens.append(run)
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
        else:
            tokens.append(run.lower())
    return " ".join(tokens)


def _match_expression(query: str) -> str:
    """OR-joined quoted terms: recall over AND (FTS5 default is implicit AND)."""
    terms = _bigram_tokens(query).split()
    return " OR ".join(f'"{t}"' for t in terms[:16])


def pg_match_expression(query: str) -> str:
    """PostgreSQL to_tsquery expression from the same CJK-aware bigrams."""
    terms = _bigram_tokens(query).split()[:16]
    return " | ".join("'" + term.replace("'", "''") + "'" for term in terms)


# ---- token estimation (docs/13 §3.2.1) ---------------------------------------


def estimate_tokens(text: str) -> int:
    """CJK ~1.6 chars/token; Latin/JSON ~3 chars/token."""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    return int(cjk / CHARS_PER_TOKEN + (len(text) - cjk) / 3.0)


# ---- chunking: heading-aware, token-budgeted, overlapping --------------------


@dataclass(frozen=True)
class Chunk:
    idx: int
    content: str
    heading_path: str
    char_start: int
    char_end: int


def _split_sections(markdown: str) -> list[tuple[str, str, int]]:
    """Yield (heading_path, body, start_offset) honoring #-### levels."""
    sections: list[tuple[str, str, int]] = []
    heading_stack: list[str] = []
    current_heading = ""
    current_start = 0
    body_lines: list[str] = []

    def flush(next_start: int) -> None:
        if body_lines:
            sections.append((current_heading, "".join(body_lines), current_start))
        body_lines.clear()

    offset = 0
    for line in markdown.splitlines(keepends=True):
        match = re.match(r"^(#{1,3})\s+(.*)$", line.rstrip("\n"))
        if match:
            level = len(match.group(1))
            heading_stack = heading_stack[: level - 1]
            heading_stack.append(match.group(2).strip())
            flush(offset)
            current_heading = " / ".join(heading_stack)
            current_start = offset
        body_lines.append(line)
        offset += len(line)
    flush(offset)
    return sections


def chunk_markdown(markdown: str) -> list[Chunk]:
    """Split per section; oversized sections become overlapping windows."""
    max_chars = int(TARGET_MAX_TOKENS * CHARS_PER_TOKEN)
    overlap = int(max_chars * OVERLAP_RATIO)
    chunks: list[Chunk] = []

    for heading_path, body, start in _split_sections(markdown):
        text = body.strip()
        if not text:
            continue
        if len(text) <= max_chars:
            chunks.append(Chunk(len(chunks), text, heading_path,
                                start, start + len(text)))
            continue
        sentences = [s for s in re.split(r"(?<=[。！？!?.])\s*", text) if s]
        window: list[str] = []
        window_start = 0
        pos = 0
        for sentence in sentences:
            if window and sum(len(s) for s in window) + len(sentence) > max_chars:
                content = "".join(window)
                chunks.append(Chunk(len(chunks), content, heading_path,
                                    start + window_start,
                                    start + window_start + len(content)))
                tail = content[-overlap:]
                window = [tail] if tail else []
                window_start = pos - len(tail)
            window.append(sentence)
            pos += len(sentence)
        if window and "".join(window).strip():
            content = "".join(window)
            chunks.append(Chunk(len(chunks), content, heading_path,
                                start + window_start,
                                start + window_start + len(content)))
    return chunks


# ---- derived FTS index (runtime; rebuilds per KB on ingest) -------------------


def ensure_index(conn: sqlite3.Connection, kb_id: str) -> str:
    table = fts_table(kb_id)
    if dialect_of_connection(conn) == POSTGRESQL:
        # PostgreSQL uses the knowledge_chunks.tsv column + expression GIN
        # index; no per-KB virtual table is needed.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_tsv_gin"
            " ON knowledge_chunks USING GIN"
            " (to_tsvector('simple', COALESCE(tsv, '')))"
        )
        conn.commit()
        return table
    conn.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS "{table}"
        USING fts5(content, kb_id UNINDEXED)
        """
    )
    conn.commit()
    return table


def drop_index(conn: sqlite3.Connection, kb_id: str) -> None:
    """Drop/clear the derived lexical index for one KB."""
    if dialect_of_connection(conn) == POSTGRESQL:
        # Keep the shared GIN index; clear this KB's token cache.
        conn.execute(
            "UPDATE knowledge_chunks SET tsv = NULL WHERE kb_id = ?", (kb_id,),
        )
        conn.commit()
        return
    table = fts_table(kb_id)
    conn.execute(f'DROP TABLE IF EXISTS "{table}"')
    conn.commit()


def _reindex_lexical(conn: sqlite3.Connection, kb_id: str) -> None:
    if dialect_of_connection(conn) == POSTGRESQL:
        ensure_index(conn, kb_id)
        rows = conn.execute(
            "SELECT id, content FROM knowledge_chunks WHERE kb_id = ?", (kb_id,),
        ).fetchall()
        conn.executemany(
            "UPDATE knowledge_chunks SET tsv = ? WHERE id = ?",
            [(_bigram_tokens(str(row["content"])), int(row["id"])) for row in rows],
        )
        conn.commit()
        return
    table = ensure_index(conn, kb_id)
    conn.execute(f'DELETE FROM "{table}" WHERE kb_id = ?', (kb_id,))
    for row in conn.execute(
        "SELECT id, content FROM knowledge_chunks WHERE kb_id = ?", (kb_id,)
    ).fetchall():
        # explicit rowid = knowledge_chunks.id: the search JOINs on f.rowid,
        # so auto-assigned rowids would silently point at the wrong chunk
        conn.execute(
            f'INSERT INTO "{table}"(rowid, content, kb_id) VALUES (?, ?, ?)',
            (int(row["id"]), _bigram_tokens(str(row["content"])), kb_id),
        )
    conn.commit()


