"""Policy knowledge base in Postgres: pgvector for semantic search + full-text search,
fused with Reciprocal Rank Fusion (hybrid retrieval)."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import asyncpg

from .embeddings import Embedder


@dataclass
class Chunk:
    doc: str          # file name, e.g. leave_policy.md
    title: str        # document title
    section: str      # "## " heading
    content: str


@dataclass
class Hit:
    chunk_id: int
    doc: str
    title: str
    section: str
    content: str
    vector_score: float   # cosine similarity
    rrf: float


def chunk_markdown(path: Path, max_chars: int = 900) -> list[Chunk]:
    """One chunk per '## ' section; long sections are split on paragraph boundaries."""
    text = path.read_text(encoding="utf-8")
    title_m = re.search(r"^# (.+)$", text, re.M)
    title = title_m.group(1).strip() if title_m else path.stem
    parts = re.split(r"^## ", text, flags=re.M)
    intro, sections = parts[0], parts[1:]
    out: list[Chunk] = []
    intro_body = re.sub(r"^# .+$", "", intro, flags=re.M).strip()
    if intro_body:
        out.append(Chunk(path.name, title, "Overview", intro_body))
    for sec in sections:
        heading, _, body = sec.partition("\n")
        body = body.strip()
        buf = ""
        for para in body.split("\n\n"):
            if buf and len(buf) + len(para) > max_chars:
                out.append(Chunk(path.name, title, heading.strip(), buf.strip()))
                buf = ""
            buf += para + "\n\n"
        if buf.strip():
            out.append(Chunk(path.name, title, heading.strip(), buf.strip()))
    return out


def _vec_literal(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


class PolicyStore:
    def __init__(self, pool: asyncpg.Pool, embedder: Embedder):
        self.pool, self.embedder = pool, embedder

    async def ensure_schema(self) -> None:
        dim = self.embedder.dim
        async with self.pool.acquire() as c:
            await c.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await c.execute("CREATE TABLE IF NOT EXISTS kb_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            # Recreate the chunk table if the embedding dimension changed.
            cur = await c.fetchval("SELECT value FROM kb_meta WHERE key = 'dim'")
            if cur is not None and int(cur) != dim:
                await c.execute("DROP TABLE IF EXISTS policy_chunks")
                await c.execute("DELETE FROM kb_meta")
            await c.execute(
                f"""
                CREATE TABLE IF NOT EXISTS policy_chunks (
                    id        SERIAL PRIMARY KEY,
                    doc       TEXT NOT NULL,
                    title     TEXT NOT NULL,
                    section   TEXT NOT NULL,
                    content   TEXT NOT NULL,
                    embedding vector({dim}) NOT NULL,
                    tsv       tsvector GENERATED ALWAYS AS
                              (to_tsvector('english', title || ' ' || section || ' ' || content)) STORED
                )"""
            )
            await c.execute(
                "CREATE INDEX IF NOT EXISTS policy_chunks_hnsw ON policy_chunks "
                "USING hnsw (embedding vector_cosine_ops)"
            )
            await c.execute("CREATE INDEX IF NOT EXISTS policy_chunks_tsv ON policy_chunks USING gin (tsv)")
            await c.execute(
                "INSERT INTO kb_meta (key, value) VALUES ('dim', $1) ON CONFLICT (key) DO UPDATE SET value = $1",
                str(dim),
            )

    async def ingest(self, docs_dir: Path) -> int:
        """(Re)index the policy folder if the files or the embedder changed. Returns chunk count."""
        files = sorted(docs_dir.glob("*.md"))
        h = hashlib.sha256(self.embedder.name.encode())
        for f in files:
            h.update(f.name.encode())
            h.update(f.read_bytes())
        digest = h.hexdigest()
        async with self.pool.acquire() as c:
            if await c.fetchval("SELECT value FROM kb_meta WHERE key = 'corpus'") == digest:
                return await c.fetchval("SELECT count(*) FROM policy_chunks")
        chunks = [ch for f in files for ch in chunk_markdown(f)]
        # Embed title + section with the body so short sections still match their topic.
        vecs = await self.embedder.embed(
            [f"{c.title}. {c.section}. {c.content}" for c in chunks], is_query=False
        )
        async with self.pool.acquire() as c, c.transaction():
            await c.execute("TRUNCATE policy_chunks RESTART IDENTITY")
            await c.executemany(
                "INSERT INTO policy_chunks (doc, title, section, content, embedding) VALUES ($1,$2,$3,$4,$5::vector)",
                [(ch.doc, ch.title, ch.section, ch.content, _vec_literal(v)) for ch, v in zip(chunks, vecs)],
            )
            await c.execute(
                "INSERT INTO kb_meta (key, value) VALUES ('corpus', $1) ON CONFLICT (key) DO UPDATE SET value = $1",
                digest,
            )
        return len(chunks)

    async def search(self, query: str, k: int = 4, pool_size: int = 12) -> list[Hit]:
        """Hybrid search: top-N by vector distance and top-N by full-text rank, fused with RRF."""
        [qv] = await self.embedder.embed([query], is_query=True)
        rows = await self.pool.fetch(
            """
            WITH v AS (
                SELECT id, 1 - (embedding <=> $1::vector) AS vscore,
                       row_number() OVER (ORDER BY embedding <=> $1::vector) AS r
                FROM policy_chunks ORDER BY embedding <=> $1::vector LIMIT $3
            ),
            t AS (
                SELECT id, row_number() OVER (ORDER BY ts_rank_cd(tsv, q) DESC) AS r
                FROM policy_chunks, websearch_to_tsquery('english', $2) q
                WHERE tsv @@ q ORDER BY ts_rank_cd(tsv, q) DESC LIMIT $3
            ),
            f AS (
                SELECT id, sum(1.0 / (60 + r)) AS rrf FROM (
                    SELECT id, r FROM v UNION ALL SELECT id, r FROM t
                ) u GROUP BY id
            )
            SELECT p.id, p.doc, p.title, p.section, p.content, f.rrf,
                   1 - (p.embedding <=> $1::vector) AS vscore
            FROM f JOIN policy_chunks p USING (id)
            ORDER BY f.rrf DESC LIMIT $4
            """,
            _vec_literal(qv), _or_query(query), pool_size, k,
        )
        return [
            Hit(r["id"], r["doc"], r["title"], r["section"], r["content"], float(r["vscore"]), float(r["rrf"]))
            for r in rows
        ]


def _or_query(q: str) -> str:
    """websearch_to_tsquery ANDs words; OR them so partial keyword matches still rank."""
    words = re.findall(r"[A-Za-z0-9]+", q)
    return " or ".join(words) if words else q
