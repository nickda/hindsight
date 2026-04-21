# Enabling Hindsight for Claude Code

Hindsight gives Claude Code long-term memory across conversations. It recalls relevant context before each response and retains new facts after each response, stored in a PostgreSQL-backed knowledge base.

This guide covers the one-time global setup (hooks + daemon) and per-project configuration.

## Prerequisites

- Hindsight repo cloned locally (this repo)
- Python 3.10+
- The Hindsight daemon running (`hindsight-api --daemon`)

## Step 1: Install the hooks (one time, global)

Claude Code hooks live in `~/.claude/settings.json`. Add the four Hindsight hooks to the `hooks` object. Adjust the path to match where you cloned this repo.

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/hindsight/hindsight-integrations/claude-code/scripts/session_start.py",
            "timeout": 5
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/hindsight/hindsight-integrations/claude-code/scripts/recall.py",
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
            "command": "python3 /path/to/hindsight/hindsight-integrations/claude-code/scripts/retain.py",
            "timeout": 15
          }
        ]
      }
    ],
    "SessionEnd": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/hindsight/hindsight-integrations/claude-code/scripts/session_end.py",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

These hooks are global. They fire in every Claude Code session, regardless of working directory. The per-project behavior comes from the config file (Step 2).

## Step 2: Configure per-project memory banks

The config file at `~/.hindsight/claude-code.json` controls which memory bank Hindsight reads from and writes to. There are two approaches.

### Option A: Static bank ID (simple, one project at a time)

Set a fixed `bankId`. All conversations use this single bank. Good when you work primarily in one project directory.

```json
{
  "bankId": "my_project",
  "bankMission": "Short description of the project and what matters.",
  "retainMission": "What to extract and what to ignore.",
  "llmProvider": "claude-code",
  "debug": true,
  "recallBudget": "mid",
  "recallMaxTokens": 1536,
  "recallTypes": ["world", "experience", "observation"],
  "recallContextTurns": 2,
  "retainEveryNTurns": 5,
  "retainOverlapTurns": 3,
  "apiPort": 9077,
  "daemonIdleTimeout": 0
}
```

To switch projects, update `bankId`, `bankMission`, and `retainMission` to match the new project. Each `bankId` creates an isolated knowledge base; memories from one bank never leak into another.

### Option B: Dynamic bank ID (automatic, multi-project)

Set `dynamicBankId: true` and Hindsight derives the bank name from context. The `dynamicBankGranularity` array controls what fields compose the bank ID.

```json
{
  "dynamicBankId": true,
  "dynamicBankGranularity": ["agent", "project"],
  "bankMission": "General purpose Claude Code assistant.",
  "retainMission": "Extract technical decisions, architecture, preferences. Ignore routine file operations.",
  "llmProvider": "claude-code",
  "debug": true,
  "apiPort": 9077
}
```

With `["agent", "project"]`, the bank ID becomes `claude-code::DIRECTORY_NAME` where `DIRECTORY_NAME` is the basename of your working directory. So:

| Working directory | Bank ID |
|---|---|
| `~/Projects/webapp` | `claude-code::webapp` |
| `~/Downloads/NAVITAIRE_PROJECTS` | `claude-code::NAVITAIRE_PROJECTS` |
| `~/Code/infra-terraform` | `claude-code::infra-terraform` |

Available granularity fields:

| Field | Source | Use case |
|---|---|---|
| `agent` | `agentName` config (default: "claude-code") | Separate banks per agent type |
| `project` | Basename of the working directory (`cwd`) | Separate banks per project folder |
| `session` | `session_id` from Claude Code | Per-session isolation (rarely useful) |
| `channel` | `HINDSIGHT_CHANNEL_ID` env var | Multi-channel bots (Telegram, Discord) |
| `user` | `HINDSIGHT_USER_ID` env var | Multi-user deployments |

### Which option to choose?

- **Static** (`dynamicBankId: false`): Best when you want full control over bank naming and mission descriptions per project. You write a tailored `retainMission` that tells Hindsight exactly what matters for that engagement.
- **Dynamic** (`dynamicBankId: true`): Best when you work across many directories and want zero-config separation. The trade-off is a generic `bankMission` shared across all projects.

You can also combine them: use static for your primary project, then temporarily flip to dynamic when doing ad-hoc work elsewhere.

## Step 3: Verify it works

1. Start a new Claude Code session (hooks only fire in sessions started after installation).
2. Send any prompt.
3. Check the daemon log for recall activity:

```bash
tail -20 ~/.hindsight/profiles/claude-code.log
```

You should see `[RECALL <bank-id>]` entries showing the query and result count.

4. If `debug: true` is set in your config, you will also see `[Hindsight]` lines in Claude Code's stderr output showing hook execution details.

5. After a few conversation turns, the `Stop` hook fires `retain.py`, which extracts and stores facts. Subsequent sessions will recall those facts on relevant prompts.

## Quick smoke test (no Claude Code needed)

Pipe a fake hook input into the recall script to confirm connectivity:

```bash
echo '{"prompt":"test recall","session_id":"smoke-test"}' | \
  python3 /path/to/hindsight/hindsight-integrations/claude-code/scripts/recall.py
```

Expected output (with `debug: true`):

```
[Hindsight] Hook input keys: ['prompt', 'session_id']
[Hindsight] Existing server healthy on port 9077
[Hindsight] Recalling from bank '<your-bank-id>', query length: 11
[Hindsight] No memories found
```

"No memories found" is normal for an empty bank. The important thing is that it connects and queries without errors.

## Config reference

All fields in `~/.hindsight/claude-code.json`, with defaults:

| Field | Default | Description |
|---|---|---|
| `bankId` | `"claude-code"` | Static bank name (used when `dynamicBankId` is false) |
| `bankMission` | `""` | Describes the bank's purpose; sent to the LLM for retention context |
| `retainMission` | `null` | What to extract/ignore during retention; falls back to `bankMission` |
| `dynamicBankId` | `false` | Derive bank ID from context instead of using static `bankId` |
| `dynamicBankGranularity` | `["agent", "project"]` | Fields to compose dynamic bank IDs |
| `bankIdPrefix` | `""` | Optional prefix prepended to all bank IDs |
| `agentName` | `"claude-code"` | Agent name used in dynamic bank derivation |
| `llmProvider` | `null` | LLM provider for the daemon (e.g., `"claude-code"`) |
| `autoRecall` | `true` | Enable automatic recall on `UserPromptSubmit` |
| `autoRetain` | `true` | Enable automatic retention on `Stop` |
| `recallBudget` | `"mid"` | Recall depth: `"low"`, `"mid"`, or `"high"` |
| `recallMaxTokens` | `1024` | Max tokens in recalled memory block |
| `recallTypes` | `["world", "experience"]` | Memory types to recall (`world`, `experience`, `observation`) |
| `recallContextTurns` | `1` | Number of prior turns to include in the recall query |
| `recallMaxQueryChars` | `800` | Truncate recall query to this length |
| `retainEveryNTurns` | `10` | Run retention every N conversation turns |
| `retainOverlapTurns` | `2` | Overlap window for retention context |
| `apiPort` | `9077` | Port the Hindsight daemon listens on |
| `daemonIdleTimeout` | `0` | Seconds before daemon auto-stops (0 = never) |
| `debug` | `false` | Log debug output to stderr and daemon log |

## Troubleshooting

**Hooks not firing:** Start a new session. Hooks only activate for sessions started after installation. Verify the hooks exist in `~/.claude/settings.json` under the correct event names.

**"API not responding":** Check if the daemon is running: `ps aux | grep hindsight-api`. Start it with `hindsight-api --daemon --idle-timeout 0 --port 9077`.

**Wrong bank:** With `debug: true`, check the `[Hindsight] Recalling from bank '...'` log line. If using static mode, verify `bankId` in `~/.hindsight/claude-code.json`. If using dynamic mode, verify your working directory name matches expectations.

**Memories not accumulating:** Retention fires on the `Stop` hook, which runs at the end of each Claude Code response. Short conversations (one or two turns) may not trigger retention if `retainEveryNTurns` is set high. Lower it to 3 or 5 for faster accumulation.

**Duplicate recall blocks:** If you see the same memories repeated twice in the prompt context, check that you don't have both the plugin system and manual hooks active simultaneously. Use one or the other.
