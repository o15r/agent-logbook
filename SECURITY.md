# Security

Agent Logbook stores the full text of your agent conversations. Those conversations often contain source
code, file paths, customer names and sometimes secrets that were pasted into a prompt or printed by a
command. Treat the Logbook server like the machines the sessions came from.

## What is sent and stored

- The hook sends the conversation text, tool names and short tool output, the working directory, the
  machine name, the account label you chose, model names and token counts.
- Left out: images and other base64 data, the models' reasoning text (Codex, OpenCode), OpenCode's
  instructions block. Long command output and diffs are shortened.
- **Nothing is redacted.** If an API key appears in a conversation, it will be stored in the Logbook as well.
- The server keeps everything in its own PostgreSQL database. It sends nothing to third parties.

## How the server protects it

- One user, password (Argon2) plus TOTP, recovery codes; logins are locked for a while after repeated failures.
- Session cookies are `HttpOnly`, `Secure` and `SameSite=Strict`; the UI runs under a strict
  Content Security Policy without inline scripts or styles.
- Upload tokens are stored as hashes, belong to one source and can be revoked.
- The app listens on `127.0.0.1` only. Put a reverse proxy with TLS in front of it and **never expose
  it over plain HTTP**: the hook sends the token and the conversations with every request.

## Recommendations

- Keep `.env` (database password, `LOGBOOK_SECRET_KEY`) out of version control and readable only by root.
- Back up the database, and protect the backups the same way.
- Use one upload token per machine, so you can revoke a single one.
- Delete sessions you do not want to keep. Emptying the trash removes their content from the database; only a
  stub with the agent and session id stays, so the hook does not upload them again.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on this repository. You will get an answer within a week.
