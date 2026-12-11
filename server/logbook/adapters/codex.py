"""Codex (OpenAI): the Codex desktop app and CLI keep their threads in SQLite under ~/.codex.

The hook reads them (state_5.sqlite: threads, thread_history_1.sqlite: thread_items) and sends
lines in this shape:

- {"type": "thread", "thread": {id, title, cwd, model, tokens_used, git_branch, cli_version, ...}}
- {"type": "item", "thread_id", "turn_id", "item_id", "ordinal", "timestamp", "item_type", "item": {...}}

`item` is the app's own item JSON (userMessage, agentMessage, commandExecution, fileChange, mcpToolCall,
webSearch, ...), with bulky fields shortened by the hook.
"""
import re
from datetime import datetime, timezone

from .base import Message, Parsed, Usage

AGENT = "codex"
PROVIDER = "openai"

# Text the Codex harness adds to user turns
_INJECTED = [
    re.compile(r"<(environment_context|user_instructions|turn_aborted)>.*?</\1>", re.S),
    re.compile(r"^# AGENTS\.md instructions for .*?</INSTRUCTIONS>\s*", re.S),
]
TOOL_ITEMS = {
    "commandExecution": "shell", "fileChange": "apply_patch", "webSearch": "web_search", "imageView": "view_image",
    "imageGeneration": "image_gen",
}
WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")
THREAD_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def _ts_ms(ms) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc) if ms else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _clean(text: str) -> str:
    for p in _INJECTED:
        text = p.sub("", text)
    return text.strip()


def _user_text(item: dict) -> str:
    parts = [c.get("text", "") for c in item.get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
    return _clean("\n".join(parts))


def codex_title(th: dict) -> str:
    """The name the Codex app shows; otherwise the first meaningful line of the first prompt."""
    for key in ("app_name", "name"):
        if str(th.get(key) or "").strip():
            return str(th[key]).strip()[:300]
    text = str(th.get("title") or th.get("first_user_message") or "")
    text = re.sub(r"<codex_delegation>.*?</codex_delegation>", "", text, flags=re.S)
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if not line or line.lower().startswith(("files mentioned by the user", "files pasted by the user", "<")):
            continue
        return line[:120]
    return ""


def parse(lines: list[dict], context: dict) -> Parsed:
    out = Parsed()
    s = out.session
    model = ""
    tools_by_turn: dict[str, list[str]] = {}

    for line in lines:
        if not isinstance(line, dict):
            continue
        if line.get("type") == "thread":
            th = line.get("thread") or {}
            model = str(th.get("model") or "")
            if model:
                s.setdefault("_models", set()).add(model)
            title = codex_title(th)
            if title:
                s["agent_title"] = title
            if th.get("cwd"):
                s["cwd"] = str(th["cwd"])
            if th.get("git_branch"):
                s["git_branch"] = str(th["git_branch"])
            if th.get("cli_version"):
                s["agent_version"] = str(th["cli_version"])
            tid = str(th.get("id") or "")
            if THREAD_ID.match(tid):
                s["resume_url"] = f"codex://threads/{tid}"
            for key in ("created_at_ms", "updated_at_ms"):
                ts = _ts_ms(th.get(key))
                if ts:
                    out.first_ts = min(out.first_ts or ts, ts)
                    out.last_ts = max(out.last_ts or ts, ts)
            if th.get("tokens_used"):
                # Codex keeps one running total per thread; store it as one response
                out.usage.append(Usage(response_id="thread_total", model=model, ts=_ts_ms(th.get("updated_at_ms")),
                                       input_tokens=int(th["tokens_used"])))
            continue

        if line.get("type") != "item":
            continue
        item = line.get("item") or {}
        kind = line.get("item_type") or item.get("type")
        ts = _ts_ms(line.get("created_at_ms"))
        if ts:
            out.first_ts = min(out.first_ts or ts, ts)
            out.last_ts = max(out.last_ts or ts, ts)
        turn = str(line.get("turn_id") or "")
        item_id = str(line.get("item_id") or item.get("id") or "")
        if not item_id:
            continue
        if kind == "userMessage":
            text = _user_text(item)
            if text:
                out.messages.append(Message(external_id=item_id, role="user", ts=ts, text=text))
        elif kind == "agentMessage":
            text = str(item.get("text") or "").strip()
            if text:
                out.messages.append(Message(external_id=item_id, role="assistant", ts=ts, text=text, model=model,
                                            tool_names=tools_by_turn.pop(turn, [])))
        elif kind == "mcpToolCall":
            tools_by_turn.setdefault(turn, []).append(f"{item.get('server', '')}.{item.get('tool', '')}".strip("."))
        elif kind in TOOL_ITEMS:
            tools_by_turn.setdefault(turn, []).append(TOOL_ITEMS[kind])
    return out


def resume_command(external_id: str, cwd: str) -> str:
    cmd = f"codex resume {external_id}"
    if not cwd:
        return cmd
    return f'cd "{cwd}"; {cmd}' if WINDOWS_PATH.match(cwd) else f'cd "{cwd}" && {cmd}'
