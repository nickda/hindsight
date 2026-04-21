# Hindsight + Claude Code: Installation and CLAUDE.md Migration Guide

How to set up Hindsight as the primary memory store for a Claude Code project, replacing MEMORY.md with hook-driven recall and retention.

Documented from a live migration on the `NAVITAIRE_PROJECTS` workspace, 27 March 2026.

## Prerequisites

- Claude Code CLI installed and working
- `uv` / `uvx` on PATH (used to run `hindsight-api` and `hindsight-embed`)
- A project directory with an existing CLAUDE.md (and optionally a MEMORY.md to migrate)

## 1. Install and start the Hindsight API server

The Hindsight API server (`hindsight-api`) handles memory storage, fact extraction, recall, and retention. It runs locally on a configurable port.

```bash
# Start the server (runs in foreground; use & or a separate terminal)
uvx --from hindsight-api hindsight-api --port 9077 --host 127.0.0.1
```

Verify it is running:

```bash
curl -s http://127.0.0.1:9077/health
# Should return: {"status": "healthy", ...}

curl -s http://127.0.0.1:9077/version
# Returns version info and feature flags
```

The `hindsight-embed` daemon can also auto-start the server. The hooks handle this automatically (see Section 3), but manual start is useful for debugging.

## 2. Create the Hindsight configuration file

The config file lives at `~/.hindsight/claude-code.json`. This is the user-level config that persists across plugin updates.

```bash
mkdir -p ~/.hindsight
```

Create `~/.hindsight/claude-code.json`:

```json
{
  "bankId": "your_project_name",
  "bankMission": "One paragraph describing the project context. This helps Hindsight's fact extraction focus on what matters. Include: domain, key people, workstreams, and technical stack.",
  "retainMission": "What to extract from conversations. Example: 'Extract: technical decisions, architecture patterns, people dynamics, schedule changes. Ignore: routine greetings, file operations, formatting corrections, tool output noise.'",
  "llmProvider": "claude-code",
  "debug": true,
  "recallBudget": "mid",
  "recallMaxTokens": 1536,
  "recallTypes": ["world", "experience", "observation"],
  "recallContextTurns": 2,
  "retainEveryNTurns": 5,
  "retainOverlapTurns": 3,
  "recallPromptPreamble": "Relevant memories from past conversations (prioritize recent when conflicting). Only use memories directly useful for this conversation; ignore the rest:",
  "daemonIdleTimeout": 0,
  "apiPort": 9077,
  "hindsightApiUrl": "http://127.0.0.1:9077"
}
```

The `hindsightApiUrl` field tells hooks to treat the daemon as an external service, disabling all daemon management code in the hooks. This is required when using launchd for daemon lifecycle (see Sections 3 and 6.2).

### Configuration reference

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `bankId` | string | `"claude-code"` | Static bank ID for memory storage. One bank per project. |
| `bankMission` | string | `""` | Project context for Hindsight's reflect/recall intelligence. |
| `retainMission` | string | `null` | Extraction guidance for the retain pipeline. What to keep, what to ignore. |
| `llmProvider` | string | `null` | LLM provider for fact extraction. `"claude-code"` uses the active Claude session. |
| `debug` | bool | `false` | When `true`, logs to stderr (visible in daemon logs). |
| `recallBudget` | string | `"mid"` | Recall depth: `"low"`, `"mid"`, or `"high"`. Higher = more memories, slower. |
| `recallMaxTokens` | int | `1024` | Max tokens for recalled memory context. |
| `recallTypes` | array | `["world", "experience"]` | Memory types to recall. Options: `"world"`, `"experience"`, `"observation"`. |
| `recallContextTurns` | int | `1` | How many recent conversation turns to include in the recall query. |
| `retainEveryNTurns` | int | `10` | Retain fires every N conversation turns. Lower = more frequent retention. |
| `retainOverlapTurns` | int | `2` | Overlap window with previous retention. Prevents gaps at boundaries. |
| `recallPromptPreamble` | string | (see defaults) | Preamble injected before recalled memories in the context. |
| `daemonIdleTimeout` | int | `300` | Seconds before idle daemon shuts down. `0` = never. |
| `apiPort` | int | `9077` | Local port for the Hindsight API. |
| `recallMaxQueryChars` | int | `800` | Max characters in the recall query (truncated if longer). |
| `recallRoles` | array | `["user", "assistant"]` | Which conversation roles to include in multi-turn recall queries. |
| `retainRoles` | array | `["user", "assistant"]` | Which roles to include in retained transcripts. |
| `recallTopK` | int | `null` | Limit recalled memories to top K results. `null` = no limit. |
| `dynamicBankId` | bool | `false` | Derive bank ID from project/session context instead of static `bankId`. |
| `dynamicBankGranularity` | array | `["agent", "project"]` | Fields for dynamic bank ID: `"agent"`, `"project"`, `"session"`, `"channel"`, `"user"`. |
| `hindsightApiUrl` | string | `null` | External API URL. When set, skips local daemon entirely. |
| `hindsightApiToken` | string | `null` | Bearer token for API authentication. |

## 3. Configure Claude Code hooks

Only two hooks are needed: recall (on every prompt) and retain (on every assistant response). Daemon lifecycle is handled by launchd (see Section 6.2), not by hooks.

Add the following to `~/.claude/settings.json` under the `"hooks"` key:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/hindsight-integrations/claude-code/scripts/recall.py",
            "timeout": 12
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/hindsight-integrations/claude-code/scripts/retain.py",
            "timeout": 15
          }
        ]
      }
    ],
    "SessionEnd": []
  }
}
```

Replace `/path/to/` with the actual path to the `hindsight-integrations/claude-code/scripts/` directory.

**Do NOT include `SessionStart` or `SessionEnd` hooks.** The `SessionStart` hook attempts to pre-start the daemon, and `SessionEnd` stops it. When daemon lifecycle is managed by launchd, these hooks cause conflicts (race conditions on startup, daemon killed on session close while other clients still need it).

### Hook lifecycle

| Hook | Event | What it does | Timeout |
|------|-------|-------------|---------|
| `recall.py` | `UserPromptSubmit` | Reads the user's prompt (plus recent turns if `recallContextTurns` > 1), queries the Hindsight recall API, and injects matching memories as `<hindsight_memories>` in the assistant's context via `hookSpecificOutput.additionalContext`. | 12s |
| `retain.py` | `Stop` | Reads the conversation transcript, applies the sliding window (`retainEveryNTurns` + `retainOverlapTurns`), formats the transcript, and POSTs it to the retain API (async). Hindsight then extracts facts, generates embeddings, deduplicates, and links entities. | 15s |

### Preventing hooks from managing the daemon

When using launchd for daemon lifecycle, set `hindsightApiUrl` in `~/.hindsight/claude-code.json`:

```json
{
  "hindsightApiUrl": "http://127.0.0.1:9077"
}
```

This tells the recall and retain hooks to treat the daemon as an external server. Without this, the retain hook (`allow_daemon_start=True` in its code) will attempt to start the daemon itself if it's temporarily unreachable during launchd restarts.

## 4. Migrate MEMORY.md content to Hindsight

If you have an existing MEMORY.md, encode its content into Hindsight via the retain API. This is a one-time bulk operation.

### 4.1 Structure the content as MemoryItems

Break MEMORY.md into semantically meaningful items. Each item should be:
- **Self-contained**: one topic, one person, one decision, or one pattern
- **Natural language**: Hindsight extracts facts from prose, not structured tables
- **Tagged**: for scoped recall later

### 4.2 Retain via the API

The retain endpoint accepts batches of items:

```
POST http://127.0.0.1:9077/v1/default/banks/{bank_id}/memories
Content-Type: application/json
```

Request body:

```json
{
  "items": [
    {
      "content": "Edgar Garcia is a Navitaire Platform Engineer. He reports directly to Rahid. He is a conditional process supporter, not a champion. He backs the advisory process because it prevents his changes from failing.",
      "context": "people, customer stakeholders",
      "tags": ["people", "customer", "cultivation"],
      "document_id": "memory_md_person_edgar_garcia",
      "metadata": {
        "person": "Edgar Garcia",
        "role": "Navitaire Platform Engineer"
      }
    }
  ],
  "async": true
}
```

### MemoryItem fields

| Field | Required | Description |
|-------|----------|-------------|
| `content` | Yes | The memory content in natural language. Hindsight extracts facts automatically. |
| `context` | No | Free-text context hint (e.g., `"strategic context, account direction"`). |
| `tags` | No | Array of strings for scoped recall filtering. |
| `document_id` | No | Unique ID for upsert behavior. If the same `document_id` is retained again, the old version is replaced. |
| `metadata` | No | Key-value pairs (string values only). Stored alongside the memory for filtering. |
| `timestamp` | No | ISO 8601 datetime, `null` (defaults to now), or `"unset"` for timeless content. |
| `entities` | No | Pre-identified entities to supplement auto-extraction. Array of `{"text": "...", "type": "..."}`. |
| `strategy` | No | Named retain strategy override (if custom strategies are configured in bank config). |

### 4.3 Batch encoding script

Here is a Python script pattern for bulk encoding. Uses only stdlib (no `requests` dependency):

```python
import json
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:9077"
BANK = "your_bank_id"
URL = f"{BASE}/v1/default/banks/{BANK}/memories"

items = [
    # People
    {
        "content": "Alice is the technical lead. She prefers concise pull request descriptions.",
        "context": "people, preferences",
        "tags": ["people", "preferences"],
        "document_id": "memory_md_person_alice",
    },
    # Strategic context
    {
        "content": "The project deadline is March 30. Easter freeze runs April 2-7.",
        "context": "schedule, constraints",
        "tags": ["schedule"],
        "document_id": "memory_md_schedule_constraints",
    },
    # ... more items
]

BATCH_SIZE = 10
for i in range(0, len(items), BATCH_SIZE):
    batch = items[i:i+BATCH_SIZE]
    payload = {"items": batch, "async": True}
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        URL,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        body = json.loads(resp.read().decode())
        print(f"Batch {i+1}-{min(i+BATCH_SIZE, len(items))}: {body.get('success')}")
```

### 4.4 Verify operations completed

Bulk retains with `async: true` queue background operations. Check their status:

```bash
curl -s "http://127.0.0.1:9077/v1/default/banks/{bank_id}/operations" | python3 -m json.tool
```

Each operation shows `status` (`pending`, `processing`, `completed`, `failed`).

### 4.5 Archive the original MEMORY.md

Once encoding is verified, archive MEMORY.md:

```bash
mv MEMORY.md MEMORY_$(date +%Y-%m-%d)_archived.md
```

### Recommended content categories

When breaking down MEMORY.md, group items by category and use consistent `document_id` prefixes and tags:

| Category | `document_id` prefix | Tags | What to include |
|----------|---------------------|------|-----------------|
| People | `person_{name}` | `["people"]` | Role, relationship dynamics, communication preferences, timezone |
| Strategy | `strategy_{topic}` | `["strategy"]` | Account direction, internal alignment, competitive positioning |
| Workstreams | `workstream_{name}` | `["workstreams"]` | Status, blockers, key dates, dependencies |
| Patterns | `pattern_{topic}` | `["patterns"]` | Recurring behaviors, counts, current mitigation |
| Preferences | `pref_{topic}` | `["preferences", "feedback"]` | User corrections, confirmed approaches, writing style rules |
| Technical | `tech_{topic}` | `["technical"]` | Code behavior, architecture patterns, topology |
| Process | `process_{topic}` | `["process"]` | SLAs, review standards, meeting formats |

## 5. Update CLAUDE.md for Hindsight

Replace MEMORY.md references in CLAUDE.md with Hindsight-aware instructions. The key principle: hooks handle routine recall and retention automatically, so CLAUDE.md should not instruct the agent to make manual API calls for normal operation.

### 5.1 "Before you do anything" section

**Before (MEMORY.md):**
```markdown
2. **Read MEMORY.md in this folder.** This file contains accumulated context
   from previous sessions. Use this context to inform all outputs.
```

**After (Hindsight):**
```markdown
2. **Check Hindsight context.** The `UserPromptSubmit` hook auto-recalls
   relevant memories from Hindsight and injects them as `<hindsight_memories>`
   in your context. Read these before starting work. They contain people,
   strategy, technical decisions, patterns, and preferences from previous
   sessions. No manual API calls needed for routine recall.
```

### 5.2 Filing rules

Remove MEMORY.md from root file exceptions:

**Before:**
```markdown
- **No loose files at the project root** (CLAUDE.md, INDEX.md, MEMORY.md,
  and nick-writing-style-latest.md are the only exceptions)
```

**After:**
```markdown
- **No loose files at the project root** (CLAUDE.md, INDEX.md,
  and nick-writing-style-latest.md are the only exceptions)
```

### 5.3 Tooling section

Update the Hindsight entry to reflect hook-driven operation:

```markdown
- **Hindsight memory plugin** (hindsight-memory, project scope): **Primary
  memory store** for this project. Bank ID: `your_bank_id`. Config:
  `~/.hindsight/claude-code.json`. Daemon logs:
  `~/.hindsight/profiles/claude-code.log`. Debug mode is ON (set `debug: false`
  in config to disable). Hooks handle all routine recall and retention
  automatically:
  - `UserPromptSubmit` hook: auto-recalls relevant memories into
    `<hindsight_memories>` context on every prompt
  - `Stop` hook: auto-retains conversation transcript every N turns
    (with overlap window)
  - Manual API calls (`http://127.0.0.1:9077`) only needed for bulk
    operations or targeted queries outside the normal conversation flow
```

### 5.4 "AFTER COMPLETING ALL TASKS" section

Replace MEMORY.md write instructions with a passive acknowledgment that the hook handles retention:

**Before (MEMORY.md):**
```markdown
# AFTER COMPLETING ALL TASKS:

Update MEMORY.md with information that will be useful in future sessions.

**Write to MEMORY.md:**
- New people or changes to relationship dynamics
- Strategic context shifts
- Patterns observed
- Feedback or preferences expressed
- Hard rules or conventions
```

**After (Hindsight):**
```markdown
# AFTER COMPLETING ALL TASKS:

The `Stop` hook auto-retains conversation transcript to Hindsight every N
turns. This captures most learnings without manual intervention.

**No action needed** for routine retention. The hook extracts facts from
the conversation automatically.

**Do NOT duplicate** what other systems already track:
- What was done (the tracker is the record)
- Filing records (the filesystem is the record)
- Comms log entries (the spreadsheet is the record)
- Tracker status snapshots or change lists
- Meeting prep or scheduling details
```

### 5.5 What to keep in CLAUDE.md

CLAUDE.md still serves a purpose even with Hindsight. Keep these sections because they must load every session without depending on recall relevance:

- **Identity and context** (who the user is, what the project is)
- **Filing rules** (deterministic, not something recall should gate)
- **Key conventions** (tracker IDs, date formats, em dash ban)
- **People quick-reference table** (fast lookup; Hindsight has deeper context)
- **Terms glossary** (domain vocabulary the agent needs immediately)
- **Tooling inventory** (what tools are available and how to use them)
- **Preferences** (hard rules that apply to every response)
- **AFTER EVERY ACTION** procedural checklist (deterministic steps)

Do not duplicate this content in Hindsight. It already loads via CLAUDE.md on every session.

## 6. Claude Desktop integration (MCP)

Claude Desktop has no hooks, but the Hindsight API exposes a built-in MCP server at `/mcp/{bank_id}/`. This gives Claude Desktop 26 tools (retain, recall, reflect, mental models, directives, etc.) scoped to a single bank.

### 6.1 Add to Claude Desktop config

**File:** `~/Library/Application Support/Claude/claude_desktop_config.json`

Add to the `mcpServers` object:

```json
"hindsight": {
  "command": "npx",
  "args": [
    "-y",
    "mcp-remote",
    "http://localhost:9077/mcp/navitaire_projects/"
  ]
}
```

Replace `9077` with your API port and `navitaire_projects` with your bank ID. No authentication needed for local access.

Claude Desktop does not support HTTP transport (`url` field) natively. The `mcp-remote` package bridges HTTP MCP servers to the stdio transport that Claude Desktop expects.

### 6.2 Daemon lifecycle via launchd

The Hindsight plugin installs its own launchd agent at `~/Library/LaunchAgents/io.vectorize.hindsight-api.plist`. This plist runs `hindsight-api` directly via `uvx` with `KeepAlive: true`, so the daemon starts on login and auto-restarts on crash. **You do not need to create a custom plist.**

Check if it's installed:

```bash
ls ~/Library/LaunchAgents/io.vectorize.hindsight-api.plist
launchctl list | grep hindsight
```

If not present, install it by running a Claude Code session with the Hindsight plugin enabled (the plugin registers the plist on first use), or create it manually following the pattern below.

**Do not create a second plist.** Two plists targeting the same port will fight for the bind, causing a crash loop ("address already in use").

#### If you need to create the plist manually

**File:** `~/Library/LaunchAgents/io.vectorize.hindsight-api.plist`

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>io.vectorize.hindsight-api</string>
    <key>ProgramArguments</key>
    <array>
        <string>/Users/you/.local/bin/uvx</string>
        <string>--from</string>
        <string>hindsight-api</string>
        <string>hindsight-api</string>
        <string>--port</string>
        <string>9077</string>
        <string>--host</string>
        <string>127.0.0.1</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HINDSIGHT_API_DATABASE_URL</key>
        <string>postgresql://hindsight:hindsight@localhost:5432/hindsight</string>
        <key>HINDSIGHT_API_LLM_PROVIDER</key>
        <string>claude-code</string>
        <key>HINDSIGHT_API_EMBEDDINGS_LOCAL_FORCE_CPU</key>
        <string>1</string>
        <key>HINDSIGHT_API_RERANKER_LOCAL_FORCE_CPU</key>
        <string>1</string>
        <key>PATH</key>
        <string>/Users/you/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/Users/you/.hindsight/profiles/claude-code.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/you/.hindsight/profiles/claude-code.log</string>
</dict>
</plist>
```

Replace `/Users/you/` paths with your actual home directory. Replace the `PATH` value to include your `uvx` location.

Load the plist:

```bash
launchctl load ~/Library/LaunchAgents/io.vectorize.hindsight-api.plist
```

To unload:

```bash
launchctl unload ~/Library/LaunchAgents/io.vectorize.hindsight-api.plist
```

#### Key details

- **Cold start takes ~30 seconds** (loading `BAAI/bge-small-en-v1.5` embeddings and `cross-encoder/ms-marco-MiniLM-L-6-v2` reranker models). The health endpoint at `http://127.0.0.1:9077/health` returns `{"status":"healthy","database":"connected"}` once ready.
- **`KeepAlive: true`** restarts the daemon automatically if it exits. The daemon periodically crashes due to a Python 3.13 mutex bug (`PyMutex_Unlock: unlocking mutex that is not locked`) and loky semaphore leaks in the local embedding model pool. Each restart takes ~30s for model reload. This is an upstream issue, not a Hindsight bug.
- **Prerequisite:** A PostgreSQL database named `hindsight` must exist at the URL specified. If `hindsight-embed` was used previously, it created one. Create manually if needed: `createdb hindsight`.

#### Lessons learned (pitfalls to avoid)

1. **Do not use `hindsight-embed daemon start` in a launchd plist.** It spawns a detached background process and exits immediately. Launchd sees exit code 0 and considers the job done. When the background daemon later crashes, launchd does not restart it.
2. **Do not create a second plist.** The Hindsight plugin installs `io.vectorize.hindsight-api.plist` automatically. A custom `com.hindsight.daemon.plist` on the same port causes both to fight for the bind in a crash loop.
3. **Remove `SessionStart` and `SessionEnd` hooks** from Claude Code's `settings.json` when using launchd. `SessionStart` tries to pre-start the daemon (race condition), and `SessionEnd` kills it (breaks other clients). See Section 3.
4. **Set `hindsightApiUrl` in the config** to prevent the retain hook from attempting daemon management. See Section 3.

### 6.3 Behavior differences: hooks vs. MCP

| Feature | Claude Code (hooks) | Claude Desktop (MCP) |
|---------|-------------------|---------------------|
| Recall | Automatic every prompt (invisible) | Claude calls `recall` tool |
| Retain | Automatic every 5 turns (invisible) | Claude calls `retain` tool |
| Reflect | Not available via hooks | Available as tool |
| Mental models | Not available via hooks | Full CRUD available |
| Directives | Not available via hooks | Create/list/delete |

Both clients read/write to the same bank, so memories are shared across Claude Code and Claude Desktop.

### 6.4 CLAUDE.md guidance for Claude Desktop

Add to the Tooling section of your project's CLAUDE.md:

```markdown
- **Claude Desktop (MCP):** No hooks available. Use the `hindsight` MCP server
  tools directly. Call `recall` at conversation start to load relevant context.
  Call `retain` when important facts, decisions, or preferences are shared.
  Call `reflect` for synthesized analysis across memories.
```

The MCP tool descriptions already include "Use this tool PROACTIVELY," but explicit CLAUDE.md instructions improve reliability.

## 8. Useful API endpoints

For debugging and manual operations after setup.

### Health and status

```bash
# Health check
curl http://127.0.0.1:9077/health

# Version and feature flags
curl http://127.0.0.1:9077/version

# Bank statistics (memory counts, entity counts)
curl http://127.0.0.1:9077/v1/default/banks/{bank_id}/stats
```

### Memory operations

```bash
# List all memory units
curl "http://127.0.0.1:9077/v1/default/banks/{bank_id}/memories/list"

# Recall (search memories)
curl -X POST "http://127.0.0.1:9077/v1/default/banks/{bank_id}/memories/recall" \
  -H "Content-Type: application/json" \
  -d '{"query": "What do we know about Edgar?", "max_tokens": 1024, "budget": "mid"}'

# List entities (people, concepts, etc.)
curl "http://127.0.0.1:9077/v1/default/banks/{bank_id}/entities"

# List async operations (check bulk retain progress)
curl "http://127.0.0.1:9077/v1/default/banks/{bank_id}/operations"

# Get bank config
curl "http://127.0.0.1:9077/v1/default/banks/{bank_id}/config"

# Memory graph (for visualization)
curl "http://127.0.0.1:9077/v1/default/banks/{bank_id}/graph"
```

### Daemon management

```bash
# Check what is listening on the Hindsight port
lsof -i :9077

# Check running Hindsight processes
ps aux | grep hindsight | grep -v grep

# Daemon logs (when debug is enabled)
cat ~/.hindsight/profiles/claude-code.log
```

## 9. Troubleshooting

**Recall hook returns no memories:**
- Check that the daemon is running: `curl http://127.0.0.1:9077/health`
- Check bank has memories: `curl http://127.0.0.1:9077/v1/default/banks/{bank_id}/stats`
- Check debug logs: `~/.hindsight/profiles/claude-code.log`
- Verify `autoRecall` is not set to `false` in config

**Retain hook not firing:**
- The `Stop` hook fires every `retainEveryNTurns` turns (default: 10, configured: 5 for Navitaire)
- Short sessions may end before the threshold is reached
- Check `autoRetain` is not `false` in config
- Check operations endpoint for failed retains

**Daemon won't start:**
- Verify `uvx` is on PATH: `which uvx`
- Check port is not already in use: `lsof -i :9077`
- Check for duplicate launchd plists: `ls ~/Library/LaunchAgents/*hindsight*` (there should be exactly one)
- Check the launchd job status: `launchctl list | grep hindsight`
- Read daemon logs: `tail -50 ~/.hindsight/profiles/claude-code.log`

**"Address already in use" crash loop:**
- Two processes are competing for port 9077. Common causes:
  - Two launchd plists targeting the same port (see Section 6.2, pitfall #2)
  - A `SessionStart` hook starting the daemon while launchd also starts it
  - An orphaned process from a previous crash still holding the port
- Fix: `pkill -9 -f "hindsight-api --port 9077"`, wait 3s, let launchd restart cleanly
- Prevent: ensure only one plist exists, remove `SessionStart`/`SessionEnd` hooks, set `hindsightApiUrl`

**Daemon crashes every 1-2 minutes (Python 3.13):**
- Known issue: `Fatal Python error: PyMutex_Unlock: unlocking mutex that is not locked` and `resource_tracker: leaked semaphore objects` in logs.
- Root cause: Python 3.13 mutex bug interacting with the `loky` multiprocessing pool used by the local embedding/reranker models (`BAAI/bge-small-en-v1.5`, `cross-encoder/ms-marco-MiniLM-L-6-v2`).
- Impact: daemon restarts automatically via `KeepAlive`, with ~30s downtime per restart (model reload). Recall/retain hooks will time out silently during the gap but succeed on the next prompt.
- Workaround: none currently. Wait for Python 3.13 patch or Hindsight to drop the `loky` dependency.
- This does not cause data loss. Retained memories are written to PostgreSQL before the crash.

**Hook timeout errors:**
- The `UserPromptSubmit` hook has a 12s timeout. If the daemon is restarting (see above), recall may time out silently.
- The `Stop` hook has a 15s timeout. Retain is async, so the POST itself is fast; only the queuing can timeout.
- Increase timeouts in `~/.claude/settings.json` if needed.

**Stale memories after MEMORY.md re-encoding:**
- Use `document_id` on every item. Re-running the encoding script with the same `document_id` values will upsert (replace old versions).
- To clear everything and start fresh: `DELETE http://127.0.0.1:9077/v1/default/banks/{bank_id}/memories`
