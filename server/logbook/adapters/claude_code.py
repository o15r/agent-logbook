"""Claude Code transcripts (~/.claude/projects/<project>/<session>.jsonl).

Each line is a JSON object with a `type`:
- `user`: a human prompt (string or text blocks) or tool results (skipped for search)
- `assistant`: model output; one line per content block (text, thinking, tool_use), all sharing message.id
- `ai-title` / `summary` / `custom-title`: titles
- `cost-state`: totals per model and the API-price equivalent
- others (attachment, system, mode, ...) are kept as events only
"""
import re
from datetime import datetime

from .base import Message, Parsed, Usage

AGENT = "claude_code"
PROVIDER = "anthropic"

# Text that Claude Code injects into user turns and that is not what the person typed.
_INJECTED = [
    re.compile(r"<system-reminder>.*?</system-reminder>", re.S),
    re.compile(r"<(?:local-command-stdout|local-command-stderr|command-name|command-message|command-args)>.*?"
               r"</(?:local-command-stdout|local-command-stderr|command-name|command-message|command-args)>", re.S),
    re.compile(r"\[Image: source: [^\]]*\]"),
]

# Context window sizes offered by Claude models (tokens). The exact size per model is not in the
# transcript, so we take the smallest size that fits the largest context seen in the session.
_WINDOW_SIZES = (200_000, 1_000_000)


def parse_ts(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def clean_user_text(text: str) -> str:
    for p in _INJECTED:
        text = p.sub("", text)
    return text.strip()


def context_window(model: str, peak_tokens: int = 0) -> int:
    if "[1m]" in model:
        return 1_000_000
    for size in _WINDOW_SIZES:
        if peak_tokens <= size:
            return size
    return _WINDOW_SIZES[-1]


def _user_text(content) -> str:
    if isinstance(content, str):
        return clean_user_text(content)
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return clean_user_text("\n".join(parts))


def parse(lines: list[dict], context: dict) -> Parsed:
    """`context` carries hook metadata: remote_session_id, cwd, machine."""
    out = Parsed()
    s = out.session

    for line in lines:
        if not isinstance(line, dict):
            continue
        t = line.get("type")
        ts = parse_ts(line.get("timestamp"))
        if ts:
            out.first_ts = min(out.first_ts or ts, ts)
            out.last_ts = max(out.last_ts or ts, ts)
        for src, dst in (("cwd", "cwd"), ("gitBranch", "git_branch"), ("version", "agent_version")):
            if line.get(src):
                s[dst] = line[src]

        if t == "user":
            if line.get("isMeta"):
                continue
            msg = line.get("message") or {}
            text = _user_text(msg.get("content"))
            if text and line.get("uuid"):
                out.messages.append(Message(
                    external_id=line["uuid"], role="user", ts=ts, text=text,
                    sidechain=bool(line.get("isSidechain")),
                ))

        elif t == "assistant":
            msg = line.get("message") or {}
            model = msg.get("model", "")
            if model and model != "<synthetic>":
                s.setdefault("_models", set()).add(model)
            texts, tools = [], []
            for block in msg.get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text", "").strip():
                    texts.append(block["text"])
                elif block.get("type") == "tool_use":
                    tools.append(block.get("name", ""))
            if (texts or tools) and line.get("uuid"):
                out.messages.append(Message(
                    external_id=line["uuid"], role="assistant", ts=ts, text="\n".join(texts).strip(),
                    model=model, tool_names=tools, sidechain=bool(line.get("isSidechain")),
                ))
            usage = msg.get("usage") or {}
            if usage and msg.get("id") and model != "<synthetic>":
                out.usage.append(Usage(
                    response_id=msg["id"], model=model, ts=ts,
                    input_tokens=int(usage.get("input_tokens") or 0),
                    output_tokens=int(usage.get("output_tokens") or 0),
                    cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
                    cache_creation_tokens=int(usage.get("cache_creation_input_tokens") or 0),
                ))

        elif t == "ai-title" and line.get("aiTitle"):
            s["agent_title"] = line["aiTitle"]
        elif t == "custom-title" and line.get("customTitle"):
            s["agent_title"] = line["customTitle"]
        elif t == "summary" and line.get("summary"):
            s["agent_title"] = line["summary"]
        elif t == "cost-state":
            if line.get("totalCostUSD") is not None:
                s["cost_usd"] = float(line["totalCostUSD"])
            for model in (line.get("modelUsage") or {}):
                s.setdefault("_models", set()).add(model)

    # Only text messages are searchable; drop assistant lines that only called tools.
    out.messages = [m for m in out.messages if m.text]

    remote = context.get("remote_session_id") or ""
    if remote:
        # cse_XXXX (container) maps to session_XXXX in the web app
        suffix = remote.split("_", 1)[1] if "_" in remote else remote
        s["remote_id"] = remote
        s["origin"] = "cloud"
        s["resume_url"] = f"https://claude.ai/code/session_{suffix}"
    return out


WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")


def resume_command(external_id: str, cwd: str) -> str:
    cmd = f"claude --resume {external_id}"
    if not cwd:
        return cmd
    # Windows paths: PowerShell 5.1 has no "&&", so join with ";" there.
    return f'cd "{cwd}"; {cmd}' if WINDOWS_PATH.match(cwd) else f'cd "{cwd}" && {cmd}'
