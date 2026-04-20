"""
Tests for delta retain chunk ordering and duplicate prevention.

Verifies that:
1. Chunks are stored with deterministic indices (not task completion order)
2. Delta retain can correctly identify unchanged chunks on subsequent upserts
3. Repeated upserts of same content don't produce duplicate memory units
"""

import logging
from datetime import datetime, timezone

import pytest

from hindsight_api import RequestContext

logger = logging.getLogger(__name__)


def _ts():
    return datetime.now(timezone.utc).timestamp()


@pytest.mark.asyncio
async def test_repeated_upsert_chunks_not_scrambled(memory, request_context):
    """
    Verify that chunks are stored with correct indices matching the
    deterministic chunking order, not task completion order.

    This is critical for delta retain: if chunk indices don't match the
    deterministic order, delta will think all chunks changed on every
    upsert and fall back to full re-processing.
    """
    bank_id = f"test_chunk_order_{_ts()}"
    document_id = "chunk-order-doc"

    try:
        # Create content that produces multiple distinct chunks
        chunk1_text = "Alice works at Google on Search. " * 100  # ~3300 chars
        chunk2_text = "Bob works at Microsoft on Azure. " * 100  # ~3400 chars
        content = chunk1_text + chunk2_text

        assert len(content) > 6000, "Should produce at least 2 chunks"

        await memory.retain_async(
            bank_id=bank_id,
            content=content,
            context="team info",
            document_id=document_id,
            request_context=request_context,
        )

        # Load chunks from DB and verify order matches deterministic chunking
        from hindsight_api.engine.retain import chunk_storage, fact_extraction

        pool = await memory._get_pool()

        # Get the chunk texts from DB
        async with pool.acquire() as conn:
            chunk_rows = await conn.fetch(
                "SELECT chunk_index, chunk_text, content_hash FROM chunks WHERE bank_id = $1 AND document_id = $2 ORDER BY chunk_index",
                bank_id,
                document_id,
            )

        # Compute expected chunks deterministically (default chunk_size is 3000)
        chunk_size = 3000
        expected_chunks = fact_extraction.chunk_text(content, max_chars=chunk_size)

        logger.info(f"Expected {len(expected_chunks)} chunks, got {len(chunk_rows)} in DB")

        # Verify each chunk at its index has the correct content hash
        for i, expected_text in enumerate(expected_chunks):
            expected_hash = chunk_storage.compute_chunk_hash(expected_text)
            matching_rows = [r for r in chunk_rows if r["chunk_index"] == i]
            assert len(matching_rows) == 1, f"Expected exactly 1 chunk at index {i}, got {len(matching_rows)}"
            actual_hash = matching_rows[0]["content_hash"]
            assert actual_hash == expected_hash, (
                f"Chunk at index {i} has wrong content hash. "
                f"Expected hash of first 50 chars: {repr(expected_text[:50])}, "
                f"got hash of: {repr(matching_rows[0]['chunk_text'][:50])}"
            )

    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
async def test_delta_detects_unchanged_after_first_retain(memory, request_context):
    """
    After first retain stores chunks with correct indices, a second retain
    with identical content should use the delta path and detect all chunks
    as unchanged (no re-processing).
    """
    bank_id = f"test_delta_unchanged_{_ts()}"
    document_id = "delta-unchanged-doc"

    try:
        # Multi-chunk content with distinct sections
        chunk1_text = "Alice works at Google on Search. " * 100
        chunk2_text = "Bob works at Microsoft on Azure. " * 100
        content = chunk1_text + chunk2_text

        # First retain
        v1_units = await memory.retain_async(
            bank_id=bank_id,
            content=content,
            context="team info",
            document_id=document_id,
            request_context=request_context,
        )
        assert len(v1_units) > 0

        pool = await memory._get_pool()
        async with pool.acquire() as conn:
            v1_count = await conn.fetchval(
                "SELECT count(*) FROM memory_units WHERE bank_id = $1 AND document_id = $2",
                bank_id,
                document_id,
            )

        # Second retain — same content, should be detected as unchanged by delta
        v2_units = await memory.retain_async(
            bank_id=bank_id,
            content=content,
            context="team info",
            document_id=document_id,
            request_context=request_context,
        )

        # Delta should detect all unchanged → return empty (no new units)
        assert v2_units == [], f"Delta with unchanged content should return empty, got {len(v2_units)} units"

        # Memory unit count should not change
        async with pool.acquire() as conn:
            v2_count = await conn.fetchval(
                "SELECT count(*) FROM memory_units WHERE bank_id = $1 AND document_id = $2",
                bank_id,
                document_id,
            )
        assert v2_count == v1_count, (
            f"Memory unit count changed on same-content upsert: {v1_count} -> {v2_count}"
        )

        # Third retain — verify stability
        v3_units = await memory.retain_async(
            bank_id=bank_id,
            content=content,
            context="team info",
            document_id=document_id,
            request_context=request_context,
        )
        assert v3_units == [], "Third retain should also detect unchanged"

        async with pool.acquire() as conn:
            v3_count = await conn.fetchval(
                "SELECT count(*) FROM memory_units WHERE bank_id = $1 AND document_id = $2",
                bank_id,
                document_id,
            )
        assert v3_count == v1_count, (
            f"Memory unit count changed on third upsert: {v1_count} -> {v3_count}"
        )

    finally:
        await memory.delete_bank(bank_id, request_context=request_context)


@pytest.mark.asyncio
async def test_stale_request_skipped_when_newer_retain_completed(memory, request_context):
    """
    When two retains race on the same document, the one that started earlier
    (stale) should be skipped if the newer one already completed.

    Simulates: Request B (newer content) completes while Request A (older content)
    was waiting for the advisory lock. When A finally acquires the lock, it sees
    the document was updated after its start_time and skips.
    """
    bank_id = f"test_stale_skip_{_ts()}"
    document_id = "stale-skip-doc"

    try:
        # First: establish the document with initial content
        newer_content = "Alice works at Google. Bob works at Microsoft. Charlie works at Apple."
        await memory.retain_async(
            bank_id=bank_id,
            content=newer_content,
            context="team",
            document_id=document_id,
            request_context=request_context,
        )

        pool = await memory._get_pool()
        async with pool.acquire() as conn:
            after_newer_count = await conn.fetchval(
                "SELECT count(*) FROM memory_units WHERE bank_id = $1 AND document_id = $2",
                bank_id,
                document_id,
            )
        assert after_newer_count > 0, "Should have facts from newer content"

        # Simulate the race condition by pushing the document's updated_at into
        # the future. This makes any new retain appear "stale" (its start_time
        # is before updated_at), as if another request already completed.
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE documents SET updated_at = NOW() + INTERVAL '10 seconds' WHERE id = $1 AND bank_id = $2",
                document_id,
                bank_id,
            )

        # Now try to retain with older/different content. The stale-request check
        # should detect that updated_at > start_time and skip this request.
        older_content = "Alice works at Google."
        result = await memory.retain_async(
            bank_id=bank_id,
            content=older_content,
            context="team",
            document_id=document_id,
            request_context=request_context,
        )

        # The stale request should have been skipped (empty result)
        assert result == [], f"Stale request should return empty, got {result}"

        # Memory units should be unchanged (newer content preserved)
        async with pool.acquire() as conn:
            final_count = await conn.fetchval(
                "SELECT count(*) FROM memory_units WHERE bank_id = $1 AND document_id = $2",
                bank_id,
                document_id,
            )
        assert final_count == after_newer_count, (
            f"Stale request should not change memory units: {after_newer_count} -> {final_count}"
        )

    finally:
        await memory.delete_bank(bank_id, request_context=request_context)
