# Agent Logbook – Concept

Status: draft from 2026-12-07, kept as design notes. The README describes what is built.

## Goal

A good-looking web UI that brings order to AI agent sessions, regardless of agent, account or device.
Not a new tool to work in, but a directory to **find** and **resume** sessions. The core is search:
"In which session did I discuss X with the agent?"

Single user. Works in any browser on Windows, macOS, Linux and mobile.

## Requirements

1. **Sources:** Claude Code (CLI, desktop app, remote control, cloud), Codex, OpenCode (any model provider).
2. **Accounts:** several accounts per provider. An account is a label, not a user.
3. **Folders:** user-built tree of projects and sub-projects; sessions are moved by drag & drop or a "Move to …" menu.
4. **Segments:** parts of a session that belong to another topic can be assigned to other folders.
5. **Full-text search** across all transcripts; a hit opens the transcript at that message.
6. **Titles:** sessions are named by rules and by an LLM, and renamed as they grow. Manual titles are never overwritten.
7. **Per session:** agent, model(s), account, machine/cloud, tokens, context window fill, status.
8. **Subscription usage** per provider and account.
9. **Resume:** link to open the session, or the command to continue it (`claude --resume …`, `codex resume …`).
10. **Upload:** session files and exports by hand or drag & drop.
11. **Login:** username, password, TOTP.

## Architecture

```
 Claude Code sessions ──(hook after each turn)───┐
 Codex / OpenCode ──(collector on each machine)──┼──► POST /api/ingest ──► FastAPI ──► PostgreSQL
 Cloud session list, status, usage ──(poller)────┤                            │
 Upload / drag & drop ───────────────────────────┘                            ▼
                                                                 Web UI, reverse proxy, login + TOTP
```

### Sources (adapters)

Every agent is an **adapter** that turns its native format into the common model. New agents are added as new adapters.

1. **Claude Code hook** – a `Stop` hook receives the transcript path and sends new lines to `/api/ingest`.
   No tokens used, near real time. Works locally (`~/.claude/settings.json`) and in cloud sessions (environment setup script).
2. **Poller** – fetches lightweight data on a schedule: session list, status, "waiting for you", subscription usage.
3. **Collector** – small cross-platform program that watches local agent folders (`~/.claude/projects`, `~/.codex/sessions`,
   OpenCode storage), imports history on first run, buffers offline.
4. **Upload** – files and exports dropped into the UI.

Each source has its own upload-only key. Sessions are merged by agent + session id, messages by their id, so ingest is idempotent.
Secrets in transcripts (API keys, tokens, private keys, passwords) are redacted before storage, in the collector and on the server.

### Server

FastAPI + psycopg, PostgreSQL with `pg_trgm` (later `pgvector`), Docker Compose, app bound to localhost behind a reverse proxy.
Configuration only through environment and config files – nothing personal in the repository.

## Data model (first draft)

| Table | Content |
|---|---|
| `accounts` | provider, label, plan |
| `sources` | hook / collector / poller / upload, account, machine, key hash, last seen |
| `folders` | tree: `parent_id`, name, order |
| `sessions` | agent, external id, account, origin (cloud/remote/local), machine, repo/cwd, original title, title, title locked, summary, models, timestamps, status, tokens, context used/max, resume link/command, folder |
| `messages` | session, external id, sequence, role, time, **text only**, tool name, `tsv`, later embedding |
| `segments` | message range of a session with its own title and folder |
| `titles` | title history with reason |
| `usage_snapshots` | account, window (5 h, week, extra, credits, …), utilization, reset time, observed at, source |

## Search

- PostgreSQL full text: `websearch_to_tsquery` over several language configs, ranking, highlighted snippets (`ts_headline`).
- Trigram similarity (`pg_trgm`) for spelling variants and speech-to-text errors.
- Filters: folder, agent, account, model, period, origin.
- Results grouped by session; a click opens the transcript at the message.
- Later: semantic search with a local multilingual embedding model (pluggable: local or any OpenAI-compatible embeddings API),
  combined with full text.
- Later: an MCP server (`search_sessions`) so agents themselves can answer "where did we discuss X?".

## UI

- **Left:** folder tree, "Inbox" (unsorted), smart views: *Waiting for you*, *Today*, *Recent*.
- **Top:** search (`/`) and one usage bar per plan and account, with reset time and "as of …".
- **Center:** session cards with agent, model, account, origin, tokens, context bar, status.
- **Detail:** transcript with summary, segments, title history, *Open* / *Copy resume command*.
- Drag & drop on desktop, "Move to …" menu on touch devices. Light and dark theme. UI in English and German.

## Titles

- Default scheme (configurable): `<Area> · <Project> · <What it is about>`. Area and project come from the folder tree.
- Rules: concrete subject and outcome in 3–8 words, ticket numbers first, no dates, no agent names, no filler words, max ~80 chars.
- Renamed on import, after significant growth and when the session goes idle. Manual titles are locked. History is kept.
- The LLM also suggests folders and segments; applied after confirmation.
- LLM provider is pluggable: Claude Code headless (`claude -p`) with your own subscription, Anthropic API, or any OpenAI-compatible API.

## Subscription usage

| Provider | Source | Reliability |
|---|---|---|
| Claude | rate-limit events of Claude Code sessions (5 h, week, extra usage) | works, but **undocumented fields – experimental** |
| OpenAI / Codex | rate limits in local Codex session files | to be verified |
| Other providers | provider CLI/API where available, otherwise estimate from token usage | per adapter |

## Security

- Single user, password + TOTP, lockout after failed attempts, recovery codes, session timeout.
- Upload keys are hashed, upload-only and individually revocable.
- Database without public port. Transcripts are sensitive: deploy behind TLS, ideally also behind a VPN.

## Open source rules

- Code, docs and commit messages in English; UI in English and German.
- No personal data in the repository: no real transcripts, hostnames, accounts or keys. Tests use invented fixtures only.
- Secret scanning in CI. Agents as adapters. One-command install with Docker Compose.

## Roadmap

| Stage | Scope |
|---|---|
| 1 | Server skeleton, login + TOTP, data model, Claude Code hook (local + cloud), poller (sessions, status, Claude usage), import of existing Claude sessions, folder tree with drag & drop, full-text + trigram search with jump to message, session badges, "waiting for you", upload |
| 2 | Codex, OpenCode, more usage sources, LLM titles, semantic search, segments, MCP server |
| 3 | claude.ai export import, more agents, auto-filing, statistics (tokens per project) |
| v1 | First public release |
