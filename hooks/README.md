# Upload hook (Claude Code, Codex, OpenCode)

One script, `logbook_hook.py`, sends sessions of all three agents to Agent Logbook. The sections below
cover [Claude Code](#install), [Codex](#codex-openai) and [OpenCode](#opencode-open-weight-models).

`logbook_hook.py` sends Claude Code transcripts to Agent Logbook. Claude Code runs it after every assistant
turn (`Stop` hook). It uploads only the new lines since the last run, without images or other base64 data,
and never blocks Claude Code: on any error it logs to `~/.agent-logbook/hook.log` and retries next turn.

Requirements: Python 3.8+ (standard library only).

## Install

Quick way: the server offers the script for download. It asks for the upload token, copies itself to
`~/.agent-logbook/`, adds the `Stop` hook and the `env` values to `~/.claude/settings.json` and keeps every
other setting (a backup is written as `settings.json.bak-agent-logbook` before the first change).
Running it again updates the token and the hook without adding a second entry.

Windows (PowerShell):

```powershell
$d = "$env:USERPROFILE\.agent-logbook"; New-Item -ItemType Directory -Force $d | Out-Null
Invoke-WebRequest -UseBasicParsing https://logbook.example.com/static/hook/logbook_hook.py -OutFile "$d\logbook_hook.py"
python "$d\logbook_hook.py" --install --url https://logbook.example.com --account work
```

Linux and macOS:

```bash
mkdir -p ~/.agent-logbook && curl -fsSL https://logbook.example.com/static/hook/logbook_hook.py -o ~/.agent-logbook/logbook_hook.py
python3 ~/.agent-logbook/logbook_hook.py --install --url https://logbook.example.com --account work
```

### Subscription usage

The installer also sets the hook as Claude Code's status line. Claude Code passes the subscription limits
(5-hour and weekly window, `rate_limits` in the status line input) to it; the hook sends them to
`/api/usage` at most every 5 minutes or when they change, in a background process, and then prints the
previous status line unchanged (saved in `~/.agent-logbook/statusline_original.json`).

### Import existing sessions

After the install, send all transcripts that are already on the machine (`~/.claude/projects`):

```bash
python3 ~/.agent-logbook/logbook_hook.py --import --dry-run   # list only
python3 ~/.agent-logbook/logbook_hook.py --import             # send; --days 30 limits the age
```

It uses URL, token and account from `settings.json`, shows progress per transcript and can be repeated:
only lines that were not sent yet go out, and the hook continues from there.

Manual way:

1. Copy `logbook_hook.py` to a stable place, e.g. `~/.agent-logbook/logbook_hook.py`.
2. Add the hook to `~/.claude/settings.json` (user level, applies to all projects):

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "timeout": 15,
            "command": "python3 ~/.agent-logbook/logbook_hook.py"
          }
        ]
      }
    ]
  },
  "env": {
    "AGENT_LOGBOOK_URL": "https://logbook.example.com",
    "AGENT_LOGBOOK_TOKEN": "<upload token of this source>",
    "AGENT_LOGBOOK_ACCOUNT": "work"
  }
}
```

The `env` block is passed to Claude Code and to its hooks. Keep the token out of shared or committed settings files.

### Cloud sessions

In a cloud environment, let the environment's setup script write the hook script and the settings before the
session starts, and allow the Agent Logbook host in the environment's network settings. Put the token in the
environment's secrets, not in the script.

## What is sent

`POST /api/ingest` (gzip JSON) with agent, account, machine, session id, remote session id (cloud),
working directory, the byte offset in the transcript and the new transcript lines.
The server deduplicates by message id, so re-sending is harmless.
For sessions of the Claude desktop app (Code tab) the hook also sends the app's own session id and title,
read from the app's `claude-code-sessions/**/local_*.json`, so the session has the same name as in the app.

## Verified (2026-12-07)

- Manual run on a 3.2 MB cloud transcript: 417 lines sent in 0.3 s (1.5 MB after removing images),
  second run sends nothing.
- Registered as `Stop` hook in a running cloud session: fired automatically about 3 s after the turn ended,
  without restarting Claude Code, and sent only the new lines.

## Codex (OpenAI)

The same script also covers Codex (desktop app and CLI). Codex keeps its threads in SQLite under
`~/.codex` (`state_*.sqlite`: threads, `thread_history_*.sqlite`: items); the script only reads them.

```
python logbook_hook.py --codex-install --url https://logbook.example.com --account work
python logbook_hook.py --codex-import            # all existing threads, safe to repeat
```

`--codex-install` adds a `Stop` hook to `~/.codex/hooks.json` (other hooks stay; a backup is written
first) and saves URL, token and account in `~/.agent-logbook/codex.json`. Pressing Enter at the token
prompt reuses the token of the Claude Code hook. The hook returns at once and sends new items in a
background process. Codex may ask you to review the new hook once.

Subscription usage: after each sync (at most every 5 minutes) the script starts `codex app-server`,
asks `account/rateLimits/read` and reports the 5-hour and weekly windows to `/api/usage`.

Helper threads (guardian review, sub-agents) are skipped; reasoning items are not sent; long command
output and diffs are shortened; generated images are left out. In the Logbook, "Open in Codex" opens
`codex://threads/<id>`.

## OpenCode (open-weight models)

OpenCode 2.x keeps its sessions in `~/.local/share/opencode/opencode.db` (SQLite). The same script reads it
read-only and sends new messages; a small plugin starts the sync after each answer.

```powershell
python logbook_hook.py --opencode-install --url https://logbook.example.com --account work
python logbook_hook.py --opencode-import          # all existing sessions, safe to repeat (--dry-run to count)
```

- `--opencode-install` saves URL, token and account in `~/.agent-logbook/opencode_logbook.json` and writes
  `~/.config/opencode/plugins/agent-logbook.js`. Other plugins stay. Restart OpenCode once.
- The plugin waits for OpenCode's idle event and starts `logbook_hook.py --opencode-sync` in the background.
  Results and errors go to `~/.agent-logbook/hook.log`.
- Skipped: sub-agent sessions, the instructions block (`system`), the model's reasoning text.
- OpenCode reports a price per session (API list price). The usage page shows its sums over 24 hours,
  7 days and 30 days. That is not what a subscription plan has used.
- To switch it off, delete `agent-logbook.js` from the plugins folder.
- "Open in OpenCode" in the Logbook opens the session in the browser, in the web UI of OpenCode's background
  service (`http://127.0.0.1:28894` by default; another address with `--web` at install). The desktop app has
  no link that opens one session, so this is the way to continue a session from the Logbook. Each browser has to be
  paired once: run `opencode pair` and open the link it prints. Do not share that link.
