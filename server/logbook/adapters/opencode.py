"""OpenCode: sessions with any provider OpenCode is connected to (open-weight models and others).

OpenCode 2.x keeps everything in SQLite (~/.local/share/opencode/opencode.db). The hook reads it
(tables session_v2 and session_message) and sends lines in this shape:

- {"type": "session", "session": {id, title, directory, agent, model: {id, providerID}, cost, tokens_*, version,
                                  time_created, time_updated}}
- {"type": "message", "id", "seq", "kind", "time_created", "data": {...}}

`kind` is OpenCode's message type: user, assistant, synthetic (shell output), system, idle, model-switched.
`data` is OpenCode's own message JSON, with reasoning text dropped and long strings shortened by the hook.
"""
import base64
import json
import re
from datetime import datetime, timezone

from .base import Message, Parsed, Usage

AGENT = "opencode"
PROVIDER = "opencode"

WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")
SESSION_ID = re.compile(r"^ses_[A-Za-z0-9]{6,60}$")
# Only the local web UI of OpenCode's background service; it needs a one-time pairing per browser.
WEB_URL = re.compile(r"^http://(127\.0\.0\.1|localhost|\[::1\]):\d{2,5}$")
TOOL_TYPES = {"tool", "tool-call", "tool_call", "tool-use", "tool_use", "toolCall"}


def _ts_ms(ms) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc) if ms else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _model(m) -> tuple[str, str]:
    """(model id, provider id) from {"id"|"modelID", "providerID"} or its JSON text."""
    if isinstance(m, str):
        try:
            m = json.loads(m)
        except ValueError:
            return m, ""
    if not isinstance(m, dict):
        return "", ""
    return str(m.get("id") or m.get("modelID") or ""), str(m.get("providerID") or "")


def _tool_name(part: dict) -> str:
    for key in ("tool", "name", "toolName"):
        v = part.get(key)
        if isinstance(v, str) and v:
            return v
        if isinstance(v, dict) and v.get("name"):
            return str(v["name"])
    return "tool"


def parse(lines: list[dict], context: dict) -> Parsed:
    out = Parsed()
    s = out.session
    model = ""
    pending_tools: list[str] = []

    def seen(ts):
        if ts:
            out.first_ts = min(out.first_ts or ts, ts)
            out.last_ts = max(out.last_ts or ts, ts)

    for line in lines:
        if not isinstance(line, dict):
            continue
        if line.get("type") == "session":
            se = line.get("session") or {}
            mid, prov = _model(se.get("model"))
            if mid:
                model = mid
                s.setdefault("_models", set()).add(f"{prov}/{mid}" if prov else mid)
            if str(se.get("title") or "").strip():
                s["agent_title"] = str(se["title"]).strip()[:300]
            if se.get("directory"):
                s["cwd"] = str(se["directory"])
            web = str(se.get("web_url") or "").rstrip("/")
            if WEB_URL.match(web) and SESSION_ID.match(str(se.get("id") or "")):
                key = base64.urlsafe_b64encode(web.encode()).decode().rstrip("=")
                s["resume_url"] = f"{web}/server/{key}/session/{se['id']}"
            if se.get("version"):
                s["agent_version"] = str(se["version"])
            try:
                if se.get("cost"):
                    s["cost_usd"] = round(float(se["cost"]), 4)
            except (TypeError, ValueError):
                pass
            seen(_ts_ms(se.get("time_created")))
            seen(_ts_ms(se.get("time_updated")))
            continue
        if line.get("type") != "message":
            continue
        data = line.get("data") or {}
        kind = line.get("kind")
        mid_ = str(line.get("id") or "")
        ts = _ts_ms((data.get("time") or {}).get("created") or line.get("time_created"))
        seen(ts)
        if not mid_:
            continue
        if kind == "user":
            text = str(data.get("text") or (data.get("metadata") or {}).get("displayText") or "").strip()
            if text:
                out.messages.append(Message(external_id=mid_, role="user", ts=ts, text=text))
        elif kind == "assistant":
            m_id, prov = _model(data.get("model"))
            if m_id:
                model = m_id
                s.setdefault("_models", set()).add(f"{prov}/{m_id}" if prov else m_id)
            texts = []
            for part in data.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and part.get("text"):
                    texts.append(str(part["text"]))
                elif part.get("type") in TOOL_TYPES:
                    pending_tools.append(_tool_name(part))
            tok = data.get("tokens") or {}
            cache = tok.get("cache") or {}
            if tok:
                out.usage.append(Usage(response_id=mid_, model=model, ts=ts,
                                       input_tokens=int(tok.get("input") or 0),
                                       output_tokens=int(tok.get("output") or 0) + int(tok.get("reasoning") or 0),
                                       cache_read_tokens=int(cache.get("read") or 0),
                                       cache_creation_tokens=int(cache.get("write") or 0)))
            text = "\n\n".join(texts).strip()
            if text:
                out.messages.append(Message(external_id=mid_, role="assistant", ts=ts, text=text, model=model,
                                            tool_names=pending_tools))
                pending_tools = []
        elif kind == "synthetic" and (data.get("metadata") or {}).get("source") == "shell":
            pending_tools.append("shell")
    return out


def resume_command(external_id: str, cwd: str) -> str:
    cmd = f"opencode --session {external_id}" if SESSION_ID.match(external_id) else "opencode"
    if not cwd:
        return cmd
    return f'cd "{cwd}"; {cmd}' if WINDOWS_PATH.match(cwd) else f'cd "{cwd}" && {cmd}'
