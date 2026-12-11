# Agent Logbook

**Find every conversation you ever had with your coding agents.**

Agent Logbook is a self-hosted web app that collects the sessions of your AI coding agents –
**Claude Code, Codex and OpenCode** – from all your machines and gives them order.

![Folders, session list and a conversation](docs/screenshots/overview.png)

- **Inbox** – every new session lands here, whatever agent, machine or account it came from.
- **Folders** – build your own tree of projects and sub-projects and move sessions into it. Select all, move, delete.
- **Full-text search** – "in which session did we talk about the bucket?" Whole words first, then spelling
  variants; one click jumps to the message.
- **At a glance** – agent, model, account, machine, tokens, how full the context window is.
- **Back to work** – open a session in VS Code (Claude Code), the Codex app or OpenCode, or copy the resume command.
- **Usage** – the 5-hour and weekly limits of your Claude and Codex plans, and what OpenCode sessions cost.
- **Trash** – deleted sessions can be restored, or removed for good.
- English and German UI, light and dark mode, works on the phone.

Single user, runs on your own server with Docker and PostgreSQL. Login with password and TOTP.

| Search | Usage | Dark mode |
| --- | --- | --- |
| ![Search](docs/screenshots/search.png) | ![Usage](docs/screenshots/usage.png) | ![Dark mode](docs/screenshots/dark.png) |

*The screenshots show invented demo data (`tools/demo_seed.py`).*

## How it works

```
 Claude Code ── Stop hook + status line ──┐
 Codex ──────── Stop hook (reads SQLite) ─┼──► Agent Logbook API ──► PostgreSQL
 OpenCode ───── plugin (reads SQLite) ────┘           │
                                                      ▼
                                       Web UI (inbox, folders, search, usage)
```

One Python script ([hooks/logbook_hook.py](hooks/logbook_hook.py), standard library only) runs on each
machine. After every answer it sends only what is new; the server removes duplicates, so sending twice is harmless.
The same script imports everything that is already on the machine.

## Quick start

### 1. Server

You need a Linux server with Docker and a domain name for HTTPS.

```bash
git clone https://github.com/o15r/agent-logbook.git && cd agent-logbook
cp .env.example .env            # set POSTGRES_PASSWORD and LOGBOOK_SECRET_KEY (see the comment in the file)
docker compose up -d --build
docker compose exec app python -m logbook.cli create-user yourname
docker compose exec app python -m logbook.cli add-source laptop --kind hook
```

`add-source` prints an upload token once. Keep it for step 3.

The app listens on `127.0.0.1:8020`. Put a reverse proxy with TLS in front, for example Caddy:

```
logbook.example.com {
    reverse_proxy 127.0.0.1:8020
}
```

### 2. Log in

Open `https://logbook.example.com`, log in and scan the QR code with an authenticator app.
Keep the recovery codes somewhere safe.

### 3. Each machine

Requires Python 3.8 or newer. Download the script from your own server.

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

The installer asks for the upload token. Then, for the agents you use:

| Agent | Live from now on | Import what is already there |
| --- | --- | --- |
| Claude Code | `--install` (above) | `--import` |
| Codex | `--codex-install --url … --account …` | `--codex-import` |
| OpenCode | `--opencode-install --url … --account …` | `--opencode-import` |

`--account` is a label of your choice (for example `work` or `private`) to tell two subscriptions apart.
Existing settings and other tools' hooks stay; a backup is written before any change.
Details, what exactly is sent, and how to switch it off: [hooks/README.md](hooks/README.md).

### Update

```bash
cd agent-logbook && git pull && docker compose up -d --build
```

Then download the script again on each machine (the `Invoke-WebRequest` or `curl` line from step 3).

## Security

The Logbook stores full conversations, including anything that was pasted into them. Nothing is redacted.
Run it behind HTTPS only. See [SECURITY.md](SECURITY.md), also for reporting a vulnerability.

## Develop

```bash
cd server
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
# tests need an empty PostgreSQL database that may be wiped
LOGBOOK_TEST_DATABASE_URL=postgresql://user:pw@localhost:5432/logbook_test PYTHONPATH=.:tests .venv/bin/pytest
```

Try the UI with invented data: create an empty database, then
`PYTHONPATH=server python tools/demo_seed.py` (same `LOGBOOK_*` variables as the server).

Layout: `server/logbook` (FastAPI app: `ingest.py`, `api.py`, `auth.py`, `adapters/` with one parser per agent,
`static/` the web UI – plain HTML/CSS/JS, no build step), `hooks/` (the upload script), `tools/` (development helpers).
A new agent needs an adapter in `server/logbook/adapters/` and a reader in the hook script.

## Planned

- Titles by an LLM, following your own naming rules.
- Claude Code cloud sessions without a hook in the environment.

Ideas and bug reports are welcome as GitHub issues. [docs/CONCEPT.md](docs/CONCEPT.md) has the original design notes.

## License

[MIT](LICENSE)
