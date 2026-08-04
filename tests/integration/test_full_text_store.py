"""Integration tests for the normalized full-text store (migration 006).

Verify that full-text content + content hash + provenance round-trip through
``article_full_text``, that abstract-only articles produce no row, and that
:meth:`ArticleStore.backfill_full_text_table` populates historical rows.

They require a live PostgreSQL instance configured via SYNTHSCHOLAR_TEST_PG_DSN.

Run with:
    SYNTHSCHOLAR_TEST_PG_DSN=postgresql://user:pass@localhost/testdb \
        pytest tests/integration/test_full_text_store.py -v
"""

from __future__ import annotations

import os
import pathlib

import pytest

pytestmark = pytest.mark.integration

PG_DSN = os.getenv("SYNTHSCHOLAR_TEST_PG_DSN", "")
_MIGRATIONS = pathlib.Path(__file__).parents[2] / "synthscholar" / "cache" / "migrations"


@pytest.fixture
def pg_dsn():
    if not PG_DSN:
        pytest.skip("SYNTHSCHOLAR_TEST_PG_DSN not set — skipping integration tests")
    return PG_DSN


async def _apply_migrations(dsn: str) -> None:
    """Apply the migrations this feature depends on (idempotent — IF NOT EXISTS)."""
    import psycopg

    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        for name in ("001_initial.sql", "006_add_full_text_table.sql"):
            sql = (_MIGRATIONS / name).read_text()
            await conn.execute(sql)


@pytest.fixture
async def store(pg_dsn):
    from synthscholar.cache.article_store import ArticleStore

    await _apply_migrations(pg_dsn)
    async with ArticleStore(dsn=pg_dsn) as s:
        assert s._has_full_text_table, "migration 006 should be detected"
        yield s


def _article(pmid: str, **kw):
    from synthscholar.models import Article

    return Article(pmid=pmid, title=kw.pop("title", f"Article {pmid}"), **kw)


async def _cleanup(store, pmids: list[str]) -> None:
    async with store._pool.connection() as conn:
        await conn.execute("DELETE FROM article_full_text WHERE pmid = ANY(%s)", (pmids,))
        await conn.execute("DELETE FROM article_store WHERE pmid = ANY(%s)", (pmids,))


# ── full-text row round-trip ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_full_text_upsert_creates_provenance_row(store):
    from synthscholar.provenance import content_sha256

    pmid = "ft-001"
    body = "BODY TEXT " * 50
    art = _article(
        pmid, abstract="abs", full_text=body,
        content_sha256=content_sha256(body), full_text_source="pmc_oa",
        full_text_retrieved_at="2026-07-13T10:00:00+00:00",
    )
    await _cleanup(store, [pmid])
    try:
        await store.upsert_articles([art])

        # Row exists with correct hash / size / provenance / timestamp.
        async with store._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT content_sha256, content_size_bytes, full_text_source, "
                    "content, retrieved_at FROM article_full_text WHERE pmid = %s",
                    (pmid,),
                )
                row = await cur.fetchone()
        assert row is not None
        sha, size, source, content, retrieved_at = row
        assert sha == content_sha256(body)
        assert size == len(body.encode("utf-8"))
        assert source == "pmc_oa"
        assert content == body
        assert retrieved_at is not None  # stamped from the article's timestamp

        # get_by_pmids hydrates full text + provenance back onto the Article.
        got = await store.get_by_pmids([pmid])
        assert len(got) == 1
        assert got[0].full_text == body
        assert got[0].content_sha256 == content_sha256(body)
        assert got[0].full_text_source == "pmc_oa"
    finally:
        await _cleanup(store, [pmid])


@pytest.mark.asyncio
async def test_abstract_only_article_has_no_full_text_row(store):
    pmid = "ft-002"
    art = _article(pmid, abstract="abstract only, no body")
    await _cleanup(store, [pmid])
    try:
        await store.upsert_articles([art])
        async with store._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT 1 FROM article_full_text WHERE pmid = %s", (pmid,)
                )
                assert await cur.fetchone() is None
    finally:
        await _cleanup(store, [pmid])


@pytest.mark.asyncio
async def test_source_preserved_when_reupserted_without_source(store):
    """A later upsert lacking provenance must not clobber a known source."""
    pmid = "ft-003"
    body = "content body"
    await _cleanup(store, [pmid])
    try:
        await store.upsert_articles(
            [_article(pmid, full_text=body, full_text_source="unpaywall_pdf")]
        )
        # Re-upsert same body but with empty source (e.g. from a cache prefill).
        await store.upsert_articles([_article(pmid, full_text=body, full_text_source="")])
        async with store._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT full_text_source FROM article_full_text WHERE pmid = %s",
                    (pmid,),
                )
                (source,) = await cur.fetchone()
        assert source == "unpaywall_pdf"
    finally:
        await _cleanup(store, [pmid])


# ── backfill ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_backfill_populates_historical_rows(store):
    from synthscholar.provenance import content_sha256

    pmid = "ft-004"
    body = "legacy full text stored before migration 006"
    await _cleanup(store, [pmid])
    try:
        # Simulate a legacy row: full_text in article_store, none in the new table.
        async with store._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO article_store (pmid, title, full_text) VALUES (%s,%s,%s)",
                (pmid, "Legacy", body),
            )
        backfilled = await store.backfill_full_text_table()
        assert backfilled >= 1

        async with store._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT content_sha256, full_text_source FROM article_full_text "
                    "WHERE pmid = %s",
                    (pmid,),
                )
                row = await cur.fetchone()
        assert row is not None
        assert row[0] == content_sha256(body)
        assert row[1] == ""  # provenance unknown for historical rows

        # Idempotent: a second run backfills nothing new for this pmid.
        again = await store.backfill_full_text_table()
        async with store._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT COUNT(*) FROM article_full_text WHERE pmid = %s", (pmid,)
                )
                (n,) = await cur.fetchone()
        assert n == 1
        assert isinstance(again, int)
    finally:
        await _cleanup(store, [pmid])
