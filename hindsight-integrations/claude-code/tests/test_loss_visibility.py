"""Retains that fail must not vanish: the hook queues them, vault_sync re-checks what it sent.

2026-12-04 to 12-22 a dead SSO session failed every retain. The hook printed and dropped
about 200 sessions, and vault_sync reported "0 errors" for 272 notes that never landed,
because both post with async=true and a 200 proves nothing about extraction.
"""

import json

import retain
import vault_sync


def test_failed_retain_is_queued_for_the_outbox_bank(tmp_path, monkeypatch):
    outbox = tmp_path / "outbox.jsonl"
    monkeypatch.setattr(retain, "OUTBOX", str(outbox))
    retain._queue_for_replay("navitaire_projects", {"content": "x", "document_id": "s1", "tags": None})
    assert [json.loads(line) for line in outbox.read_text().splitlines()] == [
        {"content": "x", "document_id": "s1"}]


def test_a_retain_for_another_bank_is_not_queued(tmp_path, monkeypatch):
    # The drain replays into navitaire_projects only; queueing would move it to the wrong bank.
    outbox = tmp_path / "outbox.jsonl"
    monkeypatch.setattr(retain, "OUTBOX", str(outbox))
    retain._queue_for_replay("other_bank", {"content": "x", "document_id": "s1"})
    assert not outbox.exists()


class _FakeClient:
    def __init__(self, docs):
        self.docs = docs

    def request(self, method, path, body=None, timeout=10):
        doc_id = path.split("/documents/", 1)[1]
        if doc_id not in self.docs:
            raise RuntimeError(f"HTTP 404 from {path}: not found")
        return {"memory_unit_count": self.docs[doc_id]}


def test_reconcile_drops_a_note_that_never_landed_and_keeps_the_rest():
    state = {"files": {
        "landed.md": {"hash": "a", "pending": True},
        "lost.md": {"hash": "b", "pending": True},
        "empty.md": {"hash": "c", "pending": True},
        "older.md": {"hash": "d"},
    }}
    lost = vault_sync.reconcile_pending(_FakeClient({"landed.md": 3, "empty.md": 0}), state)
    assert lost == 1
    assert "lost.md" not in state["files"]  # syncs again as new on this run
    assert "pending" not in state["files"]["landed.md"]
    # Stored with 0 facts: kept, so a note that yields nothing is not re-sent every day.
    assert "pending" not in state["files"]["empty.md"]
    assert state["files"]["older.md"] == {"hash": "d"}


def test_reconcile_keeps_a_note_pending_when_the_check_itself_fails():
    class _Down:
        def request(self, *a, **k):
            raise RuntimeError("HTTP 503 from x: unavailable")

    state = {"files": {"n.md": {"hash": "a", "pending": True}}}
    assert vault_sync.reconcile_pending(_Down(), state) == 0
    assert state["files"]["n.md"]["pending"] is True
