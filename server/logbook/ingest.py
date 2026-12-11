"""POST /api/ingest: store uploaded transcript lines and update the session."""
import gzip
import hashlib
import json
import re
import zlib
from datetime import datetime, timezone

from fastapi import HTTPException, Request
from psycopg.types.json import Jsonb

from . import config
from .adapters import ADAPTERS
from .adapters.claude_code import parse_ts
from .db import conn
from .redact import redact_obj, redact_text


async def read_body(request: Request) -> dict:
    limit = config.MAX_INGEST_MB * 1024 * 1024
    raw = await request.body()
    if request.headers.get("Content-Encoding", "").lower() == "gzip":
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            raw = d.decompress(raw, limit + 1)
        except (zlib.error, gzip.BadGzipFile):
            raise HTTPException(400, "Invalid gzip body.")
    if len(raw) > limit:
        raise HTTPException(413, f"Upload larger than {config.MAX_INGEST_MB} MB.")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "Invalid JSON.")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected a JSON object.")
    return payload


def _line_hash(line) -> str:
    return hashlib.sha256(json.dumps(line, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _account_id(c, source: dict, provider: str, label: str) -> int | None:
    if source.get("account_id"):
        return source["account_id"]
    label = (label or "default").strip()[:100] or "default"
    row = c.execute(
        """INSERT INTO accounts (provider, label) VALUES (%s, %s)
           ON CONFLICT (provider, label) DO UPDATE SET label = EXCLUDED.label RETURNING id""",
        (provider, label),
    ).fetchone()
    return row["id"]


APP_SESSION_ID = re.compile(r"^local_[0-9a-f-]{36}$")


def strip_nul(obj):
    """PostgreSQL text and jsonb cannot hold NUL characters (\\u0000); drop them."""
    if isinstance(obj, str):
        return obj.replace("\x00", "") if "\x00" in obj else obj
    if isinstance(obj, list):
        return [strip_nul(v) for v in obj]
    if isinstance(obj, dict):
        return {strip_nul(k): strip_nul(v) for k, v in obj.items()}
    return obj


def ingest(source: dict, payload: dict) -> dict:
    agent = payload.get("agent")
    adapter = ADAPTERS.get(agent)
    if not adapter:
        raise HTTPException(422, f"Unknown agent: {agent!r}")
    external_id = str(payload.get("session_id") or "").strip()
    if not external_id or len(external_id) > 200:
        raise HTTPException(422, "session_id is required.")
    lines = payload.get("lines") or []
    if not isinstance(lines, list):
        raise HTTPException(422, "lines must be a list.")

    payload = strip_nul(payload)
    lines = [redact_obj(line) for line in payload.get("lines") or []]
    parsed = adapter.parse(lines, payload)
    s = parsed.session
    # The Claude desktop app keeps its own title and id; its title wins over the transcript's.
    app_id = str(payload.get("app_session_id") or "")
    if APP_SESSION_ID.match(app_id):
        s["app_session_id"] = app_id
    app_title = str(payload.get("app_title") or "").strip()
    if app_title:
        s["agent_title"] = app_title[:300]
    models = sorted(s.pop("_models", set()))
    machine = str(payload.get("machine") or "")[:200]

    with conn() as c:
        account_id = _account_id(c, source, adapter.PROVIDER, payload.get("account"))
        origin = s.get("origin") or ("upload" if source["kind"] == "upload" else "local")
        row = c.execute(
            """INSERT INTO sessions (agent, external_id, account_id, origin, machine, cwd)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (agent, external_id) DO UPDATE SET updated_at = now()
               RETURNING *""",
            (agent, external_id, account_id, origin, machine, str(payload.get("cwd") or "")),
        ).fetchone()
        sid = row["id"]
        if row["purged"]:  # deleted for good: keep it out
            return {"session": sid, "ignored": True, "lines": len(lines)}

        # Raw events (deduplicated by content)
        new_events = 0
        for line in lines:
            r = c.execute(
                """INSERT INTO events (session_id, line_hash, type, ts, data) VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (session_id, line_hash) DO NOTHING RETURNING id""",
                (sid, _line_hash(line), str(line.get("type", ""))[:100] if isinstance(line, dict) else "",
                 parse_ts(line.get("timestamp")) if isinstance(line, dict) else None, Jsonb(line)),
            ).fetchone()
            new_events += 1 if r else 0

        # Searchable messages
        for m in parsed.messages:
            c.execute(
                """INSERT INTO messages (session_id, external_id, role, ts, model, text, tool_names, sidechain)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (session_id, external_id) DO UPDATE SET text = EXCLUDED.text,
                     tool_names = EXCLUDED.tool_names, model = EXCLUDED.model""",
                (sid, m.external_id, m.role, m.ts, m.model, redact_text(m.text), m.tool_names, m.sidechain),
            )

        # Token usage per response; streamed lines repeat a response with growing numbers
        for u in parsed.usage:
            c.execute(
                """INSERT INTO responses (session_id, response_id, model, ts, input_tokens, output_tokens,
                                          cache_read_tokens, cache_creation_tokens)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (session_id, response_id) DO UPDATE SET
                     input_tokens = GREATEST(responses.input_tokens, EXCLUDED.input_tokens),
                     output_tokens = GREATEST(responses.output_tokens, EXCLUDED.output_tokens),
                     cache_read_tokens = GREATEST(responses.cache_read_tokens, EXCLUDED.cache_read_tokens),
                     cache_creation_tokens = GREATEST(responses.cache_creation_tokens, EXCLUDED.cache_creation_tokens),
                     ts = COALESCE(responses.ts, EXCLUDED.ts)""",
                (sid, u.response_id, u.model, u.ts, u.input_tokens, u.output_tokens,
                 u.cache_read_tokens, u.cache_creation_tokens),
            )

        # Session fields from this batch
        sets, vals = [], []
        for key in ("cwd", "git_branch", "agent_version", "agent_title", "remote_id", "origin", "resume_url",
                    "app_session_id"):
            if s.get(key):
                sets.append(f"{key} = %s")
                vals.append(str(s[key]))
        if "cost_usd" in s:
            sets.append("cost_usd = GREATEST(cost_usd, %s)")
            vals.append(s["cost_usd"])
        if models:
            sets.append("models = ARRAY(SELECT DISTINCT unnest(models || %s::text[]) ORDER BY 1)")
            vals.append(models)
        if parsed.first_ts:
            sets.append("started_at = LEAST(COALESCE(started_at, %s), %s)")
            vals += [parsed.first_ts, parsed.first_ts]
        if parsed.last_ts:
            sets.append("last_activity_at = GREATEST(COALESCE(last_activity_at, %s), %s)")
            vals += [parsed.last_ts, parsed.last_ts]
        if machine:
            sets.append("machine = %s")
            vals.append(machine)
        if sets:
            c.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id = %s", (*vals, sid))

        _refresh_totals(c, sid, adapter)
        _apply_agent_title(c, sid)

        c.execute(
            "UPDATE sources SET last_seen_at = now(), last_machine = %s WHERE id = %s", (machine or None, source["id"])
        )
        result = c.execute("SELECT id, title, message_count FROM sessions WHERE id = %s", (sid,)).fetchone()

    return {
        "session": result["id"],
        "title": result["title"],
        "messages": result["message_count"],
        "new_events": new_events,
        "lines": len(lines),
    }


def _refresh_totals(c, sid: int, adapter) -> None:
    c.execute(
        """UPDATE sessions s SET
             input_tokens = t.i, output_tokens = t.o, cache_read_tokens = t.cr, cache_creation_tokens = t.cc,
             message_count = (SELECT count(*) FROM messages WHERE session_id = s.id)
           FROM (SELECT COALESCE(sum(input_tokens), 0) i, COALESCE(sum(output_tokens), 0) o,
                        COALESCE(sum(cache_read_tokens), 0) cr, COALESCE(sum(cache_creation_tokens), 0) cc
                 FROM responses WHERE session_id = %s) t
           WHERE s.id = %s""",
        (sid, sid),
    )
    # Context fill: last response of the main model (most output), ignoring small helper models.
    main = c.execute(
        """SELECT model, max(input_tokens + cache_read_tokens + cache_creation_tokens) AS peak
           FROM responses WHERE session_id = %s GROUP BY model ORDER BY sum(output_tokens) DESC LIMIT 1""",
        (sid,),
    ).fetchone()
    if main:
        last = c.execute(
            """SELECT input_tokens + cache_read_tokens + cache_creation_tokens + output_tokens AS ctx
               FROM responses WHERE session_id = %s AND model = %s ORDER BY ts DESC NULLS LAST LIMIT 1""",
            (sid, main["model"]),
        ).fetchone()
        window = adapter.context_window(main["model"], main["peak"]) if hasattr(adapter, "context_window") else 0
        c.execute("UPDATE sessions SET context_tokens = %s, context_window = %s WHERE id = %s",
                  (last["ctx"], window, sid))
    if hasattr(adapter, "resume_command"):
        r = c.execute("SELECT external_id, cwd FROM sessions WHERE id = %s", (sid,)).fetchone()
        c.execute(
            "UPDATE sessions SET resume_command = %s WHERE id = %s",
            (adapter.resume_command(r["external_id"], r["cwd"]), sid),
        )


def _apply_agent_title(c, sid: int) -> None:
    """Use the agent's own title until the user or the LLM names the session."""
    r = c.execute("SELECT title, agent_title, title_locked FROM sessions WHERE id = %s", (sid,)).fetchone()
    if r["title_locked"] or not r["agent_title"] or r["title"] == r["agent_title"]:
        return
    last = c.execute(
        "SELECT reason FROM titles WHERE session_id = %s ORDER BY id DESC LIMIT 1", (sid,)
    ).fetchone()
    if r["title"] and last and last["reason"] != "agent":
        return  # named by LLM: keep
    c.execute("UPDATE sessions SET title = %s WHERE id = %s", (r["agent_title"], sid))
    c.execute("INSERT INTO titles (session_id, title, reason) VALUES (%s, %s, 'agent')", (sid, r["agent_title"]))


USAGE_PROVIDERS = {"anthropic", "openai", "opencode"}
USAGE_WINDOWS = re.compile(r"^[a-z0-9_]{1,40}$")


def usage(source: dict, payload: dict) -> dict:
    """Store subscription usage reported by a source (Claude Code status line, Codex app server).

    {"provider": "anthropic", "account": "work", "source": "statusline",
     "windows": {"five_hour": {"used_percentage": 42, "resets_at": 1796600000}, "seven_day": {...}}}
    """
    provider = str(payload.get("provider") or "anthropic")
    if provider not in USAGE_PROVIDERS:
        raise HTTPException(422, f"Unknown provider: {provider!r}")
    windows = payload.get("windows")
    if not isinstance(windows, dict) or not windows:
        raise HTTPException(422, "windows is required.")
    stored = 0
    with conn() as c:
        account_id = _account_id(c, source, provider, payload.get("account"))
        for name, w in list(windows.items())[:10]:
            if not USAGE_WINDOWS.match(str(name)) or not isinstance(w, dict):
                continue
            try:
                pct = float(w["used_percentage"])
            except (KeyError, TypeError, ValueError):
                continue
            resets = w.get("resets_at")
            resets_at = None
            if isinstance(resets, (int, float)):
                resets_at = datetime.fromtimestamp(resets, timezone.utc)
            elif resets:
                resets_at = parse_ts(resets)
            c.execute(
                """INSERT INTO usage_snapshots (account_id, window_name, utilization, resets_at, source, observed_at)
                   VALUES (%s, %s, %s, %s, %s, now())""",
                (account_id, name, max(0.0, min(pct, 100.0)) / 100, resets_at,
                 str(payload.get("source") or source.get("kind") or "")[:50]),
            )
            stored += 1
        # keep one week of history
        c.execute("DELETE FROM usage_snapshots WHERE observed_at < now() - interval '7 days' AND source <> 'demo'")
        c.execute("UPDATE sources SET last_seen_at = now() WHERE id = %s", (source["id"],))
    return {"stored": stored}
