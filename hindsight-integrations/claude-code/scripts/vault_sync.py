#!/usr/bin/env python3
"""Sync Obsidian vault notes to a Hindsight memory bank.

Indexes reference-quality vault notes into a dedicated 'vault-knowledge' bank,
enabling the recall hook to surface vault content alongside episodic memories.

Usage:
    python3 vault_sync.py                    # Incremental sync (default)
    python3 vault_sync.py --full             # Full re-index (ignores state)
    python3 vault_sync.py --dry-run          # Show what would be synced
    python3 vault_sync.py --stats            # Show index statistics

Requires a running Hindsight API server.
"""

import hashlib
import urllib.parse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lib.client import HindsightClient
from lib.config import load_config
from lib.daemon import get_api_url

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

VAULT_ROOT = Path(os.path.expanduser("~/Vaults/2025"))
BANK_ID = "vault-knowledge"
STATE_FILE = Path(os.path.expanduser("~/.claude/vault-sync-state.json"))

BANK_MISSION = (
    "You are a knowledge retrieval system for Nick's Obsidian vault. "
    "Return facts about Aviatrix, Azure networking, cloud architecture, "
    "upgrade procedures, and professional reference material. "
    "Prioritize specific technical details, decision criteria, and field "
    "learnings over general descriptions."
)

RETAIN_MISSION = (
    "Extract discrete technical facts, procedures, decision criteria, "
    "and field learnings. Preserve specifics: version numbers, gateway "
    "counts, timeout values, command syntax, Jira ticket IDs. Each fact "
    "should be independently useful without requiring the full document."
)

# Paths to include (relative to VAULT_ROOT)
INCLUDE_PATHS = [
    # Knowledge base
    "30-39-knowledge-base/33-aviatrix",
    "30-39-knowledge-base/31-azure-networking",
    "30-39-knowledge-base/35-nblm-research",
    "30-39-knowledge-base/36-life-skills",
    # AI OS
    "00-09-system/02-scripts-automation/02.02-ai-os/playbooks",
    "00-09-system/02-scripts-automation/02.02-ai-os",
    # Writing and voice
    "10-19-life-admin/11-me-and-other-living-things/11.32-my-thoughts-journalling-diaries-and-other-writing",
    # Beautiful language (quotes, wisdom, humor, professional language)
    "10-19-life-admin/11-me-and-other-living-things/11.85-beautiful-language/11.85.10-Wisdom-Philosophy",
    "10-19-life-admin/11-me-and-other-living-things/11.85-beautiful-language/11.85.20-Humor-Wit",
    "10-19-life-admin/11-me-and-other-living-things/11.85-beautiful-language/11.85.30-Business-Professional",
    # Counselling concepts MOC
    "10-19-life-admin/11-me-and-other-living-things/11.31-psychologist-psychiatrist-and-counselling/concepts",
    # Hobbies and intellectual curiosity
    "10-19-life-admin/11-me-and-other-living-things/11.82-hobbies-and-learning",
]

# Additional specific files to include (relative to VAULT_ROOT)
INCLUDE_FILES = [
    "10-19-life-admin/11-me-and-other-living-things/11.85-beautiful-language/11.85-Index.md",
]

# Patterns to match client CLAUDE.md and MEMORY.md files
CLIENT_PATTERNS = [
    "20-29-professional/22-projects-and-work/**/CLAUDE.md",
    "20-29-professional/22-projects-and-work/**/MEMORY.md",
]

# Exclude patterns (applied after include)
EXCLUDE_PATTERNS = [
    "*/attachments/*",
    "*/.obsidian/*",
    "*/node_modules/*",
]

MIN_FILE_SIZE = 50  # bytes; skip empty stubs


# ---------------------------------------------------------------------------
# Frontmatter extraction
# ---------------------------------------------------------------------------

def extract_frontmatter(content: str) -> dict:
    """Extract YAML frontmatter from markdown content."""
    if not content.startswith("---"):
        return {}
    end = content.find("\n---", 3)
    if end == -1:
        return {}
    fm_text = content[3:end].strip()
    # Simple key-value extraction (avoids PyYAML dependency)
    result = {}
    for line in fm_text.split("\n"):
        line = line.strip()
        if ":" in line and not line.startswith("-"):
            key, _, value = line.partition(":")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if value:
                result[key] = value
    return result


def extract_tags(content: str, frontmatter: dict) -> list:
    """Extract tags from frontmatter."""
    tags = []
    if "tags" in frontmatter:
        # Single tag on the same line
        tags.append(frontmatter["tags"])
    # Also look for YAML list tags in raw content
    in_tags = False
    for line in content.split("\n"):
        stripped = line.strip()
        if stripped == "tags:":
            in_tags = True
            continue
        if in_tags:
            if stripped.startswith("- "):
                tags.append(stripped[2:].strip())
            else:
                in_tags = False
    return tags


def extract_title(content: str, filepath: Path) -> str:
    """Extract the H1 title or fall back to filename."""
    for line in content.split("\n"):
        if line.startswith("# "):
            return line[2:].strip()
    return filepath.stem


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------

def discover_files() -> list:
    """Discover all vault files to index based on include paths and patterns."""
    files = set()

    # Include directories
    for rel_path in INCLUDE_PATHS:
        dir_path = VAULT_ROOT / rel_path
        if dir_path.is_dir():
            for f in dir_path.rglob("*.md"):
                if f.stat().st_size >= MIN_FILE_SIZE:
                    files.add(f)

    # Include specific files
    for rel_path in INCLUDE_FILES:
        f = VAULT_ROOT / rel_path
        if f.is_file() and f.stat().st_size >= MIN_FILE_SIZE:
            files.add(f)

    # Client patterns (glob)
    for pattern in CLIENT_PATTERNS:
        for f in VAULT_ROOT.glob(pattern):
            if f.is_file() and f.stat().st_size >= MIN_FILE_SIZE:
                files.add(f)

    # Apply excludes
    filtered = []
    for f in sorted(files):
        rel = str(f.relative_to(VAULT_ROOT))
        excluded = False
        for pattern in EXCLUDE_PATTERNS:
            # Simple glob-style matching
            if _matches_glob(rel, pattern):
                excluded = True
                break
        if not excluded:
            filtered.append(f)

    return filtered


def _matches_glob(path: str, pattern: str) -> bool:
    """Simple glob matching for exclude patterns."""
    # Convert glob to regex
    regex = pattern.replace(".", r"\.").replace("**/", "(.*/)?").replace("*", "[^/]*")
    return bool(re.match(regex, path))


# ---------------------------------------------------------------------------
# State management
# ---------------------------------------------------------------------------

def load_state() -> dict:
    """Load sync state from disk."""
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {"files": {}, "last_sync": None, "version": 1}


def save_state(state: dict):
    """Save sync state to disk."""
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state["last_sync"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def compute_hash(content: str) -> str:
    """Compute SHA-256 hash of file content."""
    return hashlib.sha256(content.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Sync logic
# ---------------------------------------------------------------------------

def sync_file(client: HindsightClient, filepath: Path, content: str, frontmatter: dict) -> bool:
    """Retain a single vault note to the vault-knowledge bank."""
    rel_path = str(filepath.relative_to(VAULT_ROOT))
    title = extract_title(content, filepath)
    tags = extract_tags(content, frontmatter)

    metadata = {}
    if frontmatter.get("source"):
        metadata["source"] = frontmatter["source"]
    if frontmatter.get("jd"):
        metadata["jdex"] = frontmatter["jd"]
    if tags:
        metadata["vault_tags"] = ",".join(tags)

    context_str = f"Vault note: {title} ({rel_path})"

    try:
        client.retain(
            bank_id=BANK_ID,
            content=content,
            document_id=rel_path,
            context=context_str,
            metadata=metadata,
            timeout=30,
        )
        return True
    except Exception as e:
        print(f"  ERROR retaining {rel_path}: {e}", file=sys.stderr)
        return False


def connect() -> HindsightClient:
    """Client for the local Hindsight API; exits when it cannot be reached."""
    config = load_config()

    def _dbg(*a):
        if config.get("debug"):
            print("[vault_sync]", *a, file=sys.stderr)

    try:
        api_url = get_api_url(config, debug_fn=_dbg, allow_daemon_start=False)
    except RuntimeError as e:
        print(f"ERROR: Cannot connect to Hindsight API: {e}", file=sys.stderr)
        sys.exit(1)
    return HindsightClient(api_url, config.get("hindsightApiToken"))


def reconcile_pending(client: HindsightClient, state: dict) -> int:
    """Check the notes sent by earlier runs; drop any that never landed, so they sync again.

    Retains are async: a 200 at send time proves nothing. On 2026-12-21 a run reported
    "114 synced, 0 errors" while every extraction failed on an expired SSO token, and the
    notes were skipped as unchanged from then on. A note stored with 0 facts is kept and
    reported: some notes yield none, and re-sending them daily would not change that.
    Returns how many were dropped.
    """
    lost = 0
    for rel_path, entry in list(state["files"].items()):
        if not entry.get("pending"):
            continue
        path = (f"/v1/default/banks/{urllib.parse.quote(BANK_ID, safe='')}"
                f"/documents/{urllib.parse.quote(rel_path, safe='/')}")
        try:
            doc = client.request("GET", path, timeout=10)
        except RuntimeError as e:
            if "HTTP 404" in str(e):
                del state["files"][rel_path]
                lost += 1
                print(f"  LOST: {rel_path} (sent earlier, never stored; syncing again)")
            # Any other failure: leave it pending and check on the next run.
            continue
        entry.pop("pending", None)
        if not doc.get("memory_unit_count"):
            print(f"  WARN: {rel_path} stored with 0 facts")
    return lost


def run_sync(full: bool = False, dry_run: bool = False, stats_only: bool = False):
    """Main sync entrypoint."""
    # Discover files
    files = discover_files()

    if stats_only:
        state = load_state()
        indexed = len(state.get("files", {}))
        print(f"Vault files discovered: {len(files)}")
        print(f"Files in index: {indexed}")
        print(f"Last sync: {state.get('last_sync', 'never')}")
        return

    # Load state
    state = load_state()
    if full:
        state["files"] = {}
    elif not dry_run and any(e.get("pending") for e in state["files"].values()):
        lost = reconcile_pending(connect(), state)
        save_state(state)
        if lost:
            print(f"Vault sync: {lost} notes sent earlier never landed in Hindsight; syncing them again")

    # Determine what needs syncing
    new_files = []
    changed_files = []
    unchanged = 0

    for filepath in files:
        rel_path = str(filepath.relative_to(VAULT_ROOT))
        content = filepath.read_text(encoding="utf-8", errors="replace")
        content_hash = compute_hash(content)

        prev = state["files"].get(rel_path)
        if prev and prev.get("hash") == content_hash:
            unchanged += 1
            continue

        if prev:
            changed_files.append((filepath, content, content_hash))
        else:
            new_files.append((filepath, content, content_hash))

    print(f"Vault sync: {len(files)} discovered, {len(new_files)} new, "
          f"{len(changed_files)} changed, {unchanged} unchanged")

    if dry_run:
        for filepath, _, _ in new_files:
            print(f"  NEW: {filepath.relative_to(VAULT_ROOT)}")
        for filepath, _, _ in changed_files:
            print(f"  CHANGED: {filepath.relative_to(VAULT_ROOT)}")
        return

    if not new_files and not changed_files:
        print("Nothing to sync.")
        return

    # Connect to Hindsight
    client = connect()

    # Ensure bank mission is set
    try:
        client.set_bank_mission(
            BANK_ID,
            mission=BANK_MISSION,
            retain_mission=RETAIN_MISSION,
        )
    except Exception:
        pass  # the bank and its mission usually exist already

    # Sync files
    synced = 0
    errors = 0
    to_sync = new_files + changed_files

    for i, (filepath, content, content_hash) in enumerate(to_sync, 1):
        rel_path = str(filepath.relative_to(VAULT_ROOT))
        frontmatter = extract_frontmatter(content)
        label = "NEW" if (filepath, content, content_hash) in new_files else "UPD"
        print(f"  [{i}/{len(to_sync)}] {label}: {rel_path}")

        if sync_file(client, filepath, content, frontmatter):
            # Pending until the next run finds the document stored (reconcile_pending).
            state["files"][rel_path] = {
                "hash": content_hash,
                "synced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "pending": True,
            }
            synced += 1
        else:
            errors += 1

    save_state(state)
    print(f"\nDone: {synced} synced, {errors} errors, {unchanged} unchanged")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    full = "--full" in args
    dry_run = "--dry-run" in args
    stats_only = "--stats" in args

    run_sync(full=full, dry_run=dry_run, stats_only=stats_only)
