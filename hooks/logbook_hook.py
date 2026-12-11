#!/usr/bin/env python3
"""Agent Logbook hook for Claude Code, Codex (--codex-install) and OpenCode (--opencode-install).

Claude Code runs this script as a `Stop` hook after every assistant turn (and
optionally as `SessionEnd`). It reads the hook input from stdin, takes the new
lines of the session transcript since the last run, strips bulky content
(images, base64 data) and sends them to the Agent Logbook server.

Design rules:
- Standard library only (runs on any machine that has Python 3.8+).
- Never blocks or breaks Claude Code: always exits 0, short network timeout.
- Idempotent: the server deduplicates by message id; the local offset is only
  advanced after the server accepted the batch, so nothing is lost when offline.

Configuration (environment variables):
  AGENT_LOGBOOK_URL      Base URL of the server, e.g. https://logbook.example.com
  AGENT_LOGBOOK_TOKEN    Upload-only token of this source
  AGENT_LOGBOOK_ACCOUNT  Optional account label, e.g. "work" (default: "default")
  AGENT_LOGBOOK_STATE    Optional state directory (default: ~/.agent-logbook)
  AGENT_LOGBOOK_MAX_BYTES Optional max bytes per upload (default: 4 MiB)
"""

from __future__ import annotations

import gzip
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "0.7.1"
TIMEOUT_SECONDS = 8
DEFAULT_MAX_BYTES = 4 * 1024 * 1024
BIG_STRING = 2000  # strings longer than this that look like base64 are dropped


def log(msg: str) -> None:
    state_dir().mkdir(parents=True, exist_ok=True)
    with open(state_dir() / "hook.log", "a", encoding="utf-8") as fh:
        fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}\n")


def state_dir() -> Path:
    return Path(os.environ.get("AGENT_LOGBOOK_STATE", Path.home() / ".agent-logbook"))


def load_offsets() -> dict:
    try:
        return json.loads((state_dir() / "offsets.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_offsets(offsets: dict) -> None:
    state_dir().mkdir(parents=True, exist_ok=True)
    tmp = state_dir() / "offsets.json.tmp"
    tmp.write_text(json.dumps(offsets), encoding="utf-8")
    tmp.replace(state_dir() / "offsets.json")


def looks_like_base64(s: str) -> bool:
    sample = s[:200]
    return " " not in sample and "\n" not in sample


def slim(obj):
    """Remove images and large base64 blobs, keep everything textual."""
    if isinstance(obj, dict):
        if obj.get("type") == "image":
            return {"type": "image", "omitted": True}
        if obj.get("type") == "base64" and "data" in obj:
            return {"type": "base64", "omitted": True, "media_type": obj.get("media_type")}
        return {k: slim(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [slim(v) for v in obj]
    if isinstance(obj, str) and len(obj) > BIG_STRING and looks_like_base64(obj):
        return f"[omitted {len(obj)} chars]"
    return obj


def read_new_lines(path: Path, offset: int, max_bytes: int) -> tuple[list, int]:
    """Return parsed new complete lines and the new offset."""
    size = path.stat().st_size
    if offset > size:  # file was replaced or truncated
        offset = 0
    with open(path, "rb") as fh:
        fh.seek(offset)
        chunk = fh.read(max_bytes)
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], offset
    chunk = chunk[: end + 1]
    lines = []
    for raw in chunk.splitlines():
        if not raw.strip():
            continue
        try:
            lines.append(slim(json.loads(raw)))
        except ValueError:
            continue
    return lines, offset + len(chunk)


def post(url: str, token: str, payload: dict, timeout: float = TIMEOUT_SECONDS) -> None:
    body = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    req = urllib.request.Request(
        url.rstrip("/") + "/api/ingest",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Content-Encoding": "gzip",
            "Authorization": f"Bearer {token}",
            "User-Agent": f"agent-logbook-hook/{VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 300:
            raise urllib.error.HTTPError(req.full_url, resp.status, "upload failed", resp.headers, None)


def app_dir() -> Path:
    """Data folder of the Claude desktop app."""
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Claude"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "Claude"


def app_sessions() -> dict:
    """Map transcript session id -> (app session id, app title) for sessions of the Claude desktop app.

    The app keeps one local_<id>.json per session with cliSessionId and title. Files are read again only
    when they changed (cache in the state directory).
    """
    root = app_dir() / "claude-code-sessions"
    if not root.is_dir():
        return {}
    cache_file = state_dir() / "app_sessions.json"
    try:
        cache = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    fresh, changed = {}, False
    for f in root.glob("**/local_*.json"):
        key = str(f)
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        entry = cache.get(key)
        if not entry or entry[0] != mtime:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                entry = [mtime, str(data.get("cliSessionId") or ""), str(data.get("sessionId") or ""),
                         str(data.get("title") or "")]
            except (OSError, ValueError):
                continue
            changed = True
        fresh[key] = entry
    if changed or len(fresh) != len(cache):
        state_dir().mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(fresh), encoding="utf-8")
        tmp.replace(cache_file)
    return {cli: (local, title) for _, cli, local, title in fresh.values() if cli}


def upload_transcript(url: str, token: str, account: str, session_id: str, transcript: str, offsets: dict,
                      event=None, cwd=None, timeout: float = TIMEOUT_SECONDS, app=None,
                      meta_only_if_current: bool = False) -> tuple:
    """Send the new lines of one transcript in batches. Returns (lines sent, error or None)."""
    max_bytes = int(os.environ.get("AGENT_LOGBOOK_MAX_BYTES", DEFAULT_MAX_BYTES))
    offset = int(offsets.get(transcript, 0))
    sent = 0
    if app is None:
        try:
            app = app_sessions().get(session_id)
        except Exception as exc:  # never let the app lookup stop the upload
            log(f"app lookup failed: {exc}")
            app = None
    # Send in batches until caught up (first run on a long session).
    for batch in range(500):
        lines, new_offset = read_new_lines(Path(transcript), offset, max_bytes)
        if new_offset == offset and not (batch == 0 and app and meta_only_if_current):
            break
        payload = {
            "agent": "claude_code",
            "source_version": VERSION,
            "account": account,
            "machine": socket.gethostname(),
            "remote_session_id": os.environ.get("CLAUDE_CODE_REMOTE_SESSION_ID"),
            "session_id": session_id,
            "event": event,
            "cwd": cwd,
            "transcript_path": transcript,
            "offset": offset,
            "lines": lines,
        }
        if app:
            payload["app_session_id"], payload["app_title"] = app
        try:
            post(url, token, payload, timeout)
        except Exception as exc:  # offline, server down, auth error: retry next turn
            log(f"upload failed for {session_id} at offset {offset}: {exc}")
            return sent, exc
        sent += len(lines)
        if new_offset == offset:  # metadata only (app title), nothing more to read
            break
        offset = new_offset
        offsets[transcript] = offset
        save_offsets(offsets)
    return sent, None


def main() -> int:
    url = os.environ.get("AGENT_LOGBOOK_URL")
    token = os.environ.get("AGENT_LOGBOOK_TOKEN", "")
    if not url:
        return 0
    try:
        hook = json.load(sys.stdin)
    except ValueError:
        log("invalid hook input")
        return 0

    transcript = hook.get("transcript_path")
    session_id = hook.get("session_id")
    if not transcript or not session_id or not Path(transcript).is_file():
        log(f"no transcript for session {session_id}")
        return 0

    offsets = load_offsets()
    upload_transcript(url, token, os.environ.get("AGENT_LOGBOOK_ACCOUNT", "default"), session_id, transcript,
                      offsets, event=hook.get("hook_event_name"), cwd=hook.get("cwd"))
    return 0


def import_all(argv: list) -> int:
    """Send all existing Claude Code transcripts of this machine (one-time catch-up).

    python logbook_hook.py --import [--days N] [--dry-run]
    Uses URL, token and account from ~/.claude/settings.json (set by --install). Safe to repeat:
    only lines that were not sent yet are uploaded, and the server ignores duplicates.
    """
    import argparse

    ap = argparse.ArgumentParser(prog="logbook_hook.py --import")
    ap.add_argument("--import", dest="do_import", action="store_true")
    ap.add_argument("--days", type=int, default=0, help="only transcripts changed in the last N days")
    ap.add_argument("--dry-run", action="store_true", help="only list what would be sent")
    ap.add_argument("--projects", default=str(Path.home() / ".claude" / "projects"))
    ap.add_argument("--settings", default=str(Path.home() / ".claude" / "settings.json"))
    args = ap.parse_args(argv)

    env = {}
    try:
        env = json.loads(Path(args.settings).read_text(encoding="utf-8-sig")).get("env", {})
    except (OSError, ValueError):
        pass
    url = os.environ.get("AGENT_LOGBOOK_URL") or env.get("AGENT_LOGBOOK_URL")
    token = os.environ.get("AGENT_LOGBOOK_TOKEN") or env.get("AGENT_LOGBOOK_TOKEN")
    account = os.environ.get("AGENT_LOGBOOK_ACCOUNT") or env.get("AGENT_LOGBOOK_ACCOUNT") or "default"
    if not url or not token:
        print("No server settings found. Run --install first.")
        return 1

    cutoff = time.time() - args.days * 86400 if args.days else 0
    files = sorted((f for f in Path(args.projects).glob("*/*.jsonl")
                    if not f.name.startswith("agent-") and f.stat().st_mtime >= cutoff),
                   key=lambda f: f.stat().st_mtime)
    offsets = load_offsets()
    apps = app_sessions()
    todo = [f for f in files if int(offsets.get(str(f), 0)) < f.stat().st_size or f.stem in apps]
    total_mb = sum(f.stat().st_size - int(offsets.get(str(f), 0)) for f in todo) / 1e6
    print(f"{len(files)} transcripts found, {len(todo)} to send ({total_mb:.1f} MB; "
          f"{sum(1 for f in todo if f.stem in apps)} known to the Claude app). Account: {account}")
    if args.dry_run:
        for f in todo:
            print(f"  {f.parent.name}/{f.name}  {f.stat().st_size / 1e6:.1f} MB")
        return 0

    done = failed = lines = 0
    started = time.time()
    for i, f in enumerate(todo, 1):
        n, err = upload_transcript(url, token, account, f.stem, str(f), offsets, event="import", timeout=120,
                                   app=apps.get(f.stem, ()),
                                   meta_only_if_current=True)
        lines += n
        if err:
            failed += 1
            print(f"[{i}/{len(todo)}] {f.parent.name}/{f.stem[:8]}  FAILED: {err}")
            if isinstance(err, urllib.error.HTTPError) and err.code in (401, 403):
                print("The server refused the token. Stopping.")
                return 1
        else:
            done += 1
            print(f"[{i}/{len(todo)}] {f.parent.name}/{f.stem[:8]}  {n} lines")
    print(f"Done in {time.time() - started:.0f} s: {done} transcripts, {lines} lines, {failed} failed."
          + (" Run the command again to retry the failed ones." if failed else ""))
    return 1 if failed else 0


USAGE_EVERY = 300        # send usage at most every 5 minutes unless it changed


def _bash() -> list:
    """The shell Claude Code uses for commands: Git Bash on Windows, bash elsewhere."""
    import shutil
    if sys.platform == "win32":
        for cand in (os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"),
                     r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"):
            if cand and Path(cand).is_file():
                return [cand, "-c"]
        found = shutil.which("bash")
        if found and "system32" not in found.lower():  # not the WSL launcher
            return [found, "-c"]
        return []
    return ["/bin/bash", "-c"] if Path("/bin/bash").exists() else ["/bin/sh", "-c"]


def statusline() -> int:
    """Status line command: report rate limits to Agent Logbook, then print the previous status line."""
    import subprocess

    raw = sys.stdin.buffer.read()
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        data = {}
    try:
        queue_usage(data.get("rate_limits"))
    except Exception as exc:
        log(f"usage: {exc}")

    try:
        original = json.loads((state_dir() / "statusline_original.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        original = {}
    cmd = original.get("command")
    if not cmd:
        model = (data.get("model") or {}).get("display_name") or ""
        sys.stdout.write(model)
        return 0
    shell = _bash()
    try:
        out = subprocess.run(shell + [cmd] if shell else cmd, shell=not shell, input=raw,
                             capture_output=True, timeout=10)
        sys.stdout.buffer.write(out.stdout)
    except Exception as exc:
        log(f"previous status line failed: {exc}")
    return 0


def queue_usage(rate_limits) -> None:
    """Send the rate limits in a detached process, at most every few minutes or when they changed."""
    import subprocess

    url = os.environ.get("AGENT_LOGBOOK_URL")
    if not url or not isinstance(rate_limits, dict):
        return
    windows = {k: {"used_percentage": v.get("used_percentage"), "resets_at": v.get("resets_at")}
               for k, v in rate_limits.items() if isinstance(v, dict) and v.get("used_percentage") is not None}
    if not windows:
        return
    key = json.dumps({k: [round(float(v["used_percentage"])), v["resets_at"]] for k, v in windows.items()},
                     sort_keys=True)
    last_file = state_dir() / "usage_last.json"
    try:
        last = json.loads(last_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    if last.get("key") == key and time.time() - last.get("at", 0) < USAGE_EVERY:
        return
    state_dir().mkdir(parents=True, exist_ok=True)
    payload = {"provider": "anthropic", "account": os.environ.get("AGENT_LOGBOOK_ACCOUNT", "default"),
               "source": "statusline", "windows": windows}
    (state_dir() / "usage_pending.json").write_text(json.dumps(payload), encoding="utf-8")
    last_file.write_text(json.dumps({"key": key, "at": time.time()}), encoding="utf-8")
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--send-usage"], **kwargs)


def send_usage() -> int:
    url = os.environ.get("AGENT_LOGBOOK_URL")
    token = os.environ.get("AGENT_LOGBOOK_TOKEN", "")
    try:
        payload = json.loads((state_dir() / "usage_pending.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    body = gzip.compress(json.dumps(payload).encode("utf-8"))
    req = urllib.request.Request(url.rstrip("/") + "/api/usage", data=body, method="POST", headers={
        "Content-Type": "application/json", "Content-Encoding": "gzip", "Authorization": f"Bearer {token}",
        "User-Agent": f"agent-logbook-hook/{VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS):
            pass
    except Exception as exc:
        log(f"usage upload failed: {exc}")
        (state_dir() / "usage_last.json").unlink(missing_ok=True)  # try again with the next update
    return 0


def _quote(path: str) -> str:
    path = path.replace("\\", "/")
    return f'"{path}"' if " " in path else path


def install(argv: list) -> int:
    """Copy this script to the state directory and register it in ~/.claude/settings.json.

    python logbook_hook.py --install --url https://logbook.example.com [--account work]
    Asks for the upload token. Keeps every other setting; a backup of settings.json is written first.
    """
    import argparse
    import getpass
    import shutil

    ap = argparse.ArgumentParser(prog="logbook_hook.py --install")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--url", required=True)
    ap.add_argument("--account", default="default")
    ap.add_argument("--settings", default=str(Path.home() / ".claude" / "settings.json"))
    args = ap.parse_args(argv)

    settings_path = Path(args.settings)
    current = {}
    if settings_path.is_file():
        try:
            current = json.loads(settings_path.read_text(encoding="utf-8-sig") or "{}").get("env", {})
        except ValueError:
            print(f"{settings_path} is not valid JSON. Nothing changed.")
            return 1
    known = current.get("AGENT_LOGBOOK_TOKEN", "")
    prompt = "Upload token (alb_..., Enter = keep the current one): " if known else "Upload token (alb_...): "
    token = (os.environ.get("AGENT_LOGBOOK_TOKEN") or getpass.getpass(prompt)).strip() or known
    if not token.startswith("alb_"):
        print("That does not look like an upload token (it starts with alb_). Nothing changed.")
        return 1

    target = state_dir() / "logbook_hook.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve() != target.resolve():
        shutil.copyfile(__file__, target)

    settings = {}
    if settings_path.is_file():
        raw = settings_path.read_text(encoding="utf-8-sig")
        settings = json.loads(raw) if raw.strip() else {}
        backup = settings_path.with_name(settings_path.name + ".bak-agent-logbook")
        if not backup.exists():  # keep the state from before the first install
            backup.write_text(raw, encoding="utf-8")
            print(f"Backup: {backup}")

    command = f"{_quote(sys.executable)} {_quote(str(target))}"
    hooks = settings.setdefault("hooks", {})
    stop = [g for g in hooks.get("Stop", [])
            if not any("logbook_hook.py" in h.get("command", "") for h in g.get("hooks", []))]
    stop.append({"hooks": [{"type": "command", "timeout": 15, "command": command}]})
    hooks["Stop"] = stop
    # Status line: ours reports subscription usage and then runs the previous one, unchanged.
    status = settings.get("statusLine") or {}
    if "logbook_hook.py" not in str(status.get("command", "")):
        if status.get("command"):
            (state_dir() / "statusline_original.json").write_text(json.dumps(status), encoding="utf-8")
            print(f"Previous status line kept and run after ours: {status.get('command')}")
        settings["statusLine"] = {**status, "type": "command", "command": command + " --statusline"}
    else:
        settings["statusLine"] = {**status, "command": command + " --statusline"}
    env = settings.setdefault("env", {})
    env.update({"AGENT_LOGBOOK_URL": args.url.rstrip("/"), "AGENT_LOGBOOK_TOKEN": token,
                "AGENT_LOGBOOK_ACCOUNT": args.account})

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = settings_path.with_name(settings_path.name + ".tmp")
    tmp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(settings_path)
    print(f"Hook installed: {command}")
    print(f"Settings updated: {settings_path}")

    # Reachability check (the token is checked with the first real upload).
    try:
        req = urllib.request.Request(args.url.rstrip("/") + "/healthz",
                                     headers={"User-Agent": f"agent-logbook-hook/{VERSION}"})
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            print(f"Server reachable: {resp.read().decode()}")
    except Exception as exc:
        print(f"Server NOT reachable: {exc}")
    return 0

# ---------------------------------------------------------------------------
# Codex (OpenAI): the desktop app and the CLI keep their threads in SQLite under ~/.codex.
# ---------------------------------------------------------------------------
CODEX_TEXT_MAX = 6000      # longer strings (command output, diffs) are shortened
CODEX_BATCH = 400          # items per upload
CODEX_META_V = 2           # raise to resend the thread line (title, model, ...) of every thread once


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_config(fname: str = "codex.json") -> dict:
    """URL, token and account for Codex/OpenCode uploads: ~/.agent-logbook/<fname>, falls back to Claude's settings."""
    try:
        cfg = json.loads((state_dir() / fname).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    env = {}
    try:
        env = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8-sig")).get("env", {})
    except (OSError, ValueError):
        pass
    return {"url": os.environ.get("AGENT_LOGBOOK_URL") or cfg.get("url") or env.get("AGENT_LOGBOOK_URL"),
            "token": os.environ.get("AGENT_LOGBOOK_TOKEN") or cfg.get("token") or env.get("AGENT_LOGBOOK_TOKEN"),
            "account": cfg.get("account") or env.get("AGENT_LOGBOOK_ACCOUNT") or "default",
            "web": cfg.get("web") or ""}


def _codex_db(name: str):
    import sqlite3
    path = codex_home() / name
    if not path.is_file():
        raise FileNotFoundError(str(path))
    con = sqlite3.connect("file:" + str(path).replace("\\", "/") + "?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _codex_db_name(prefix: str) -> str:
    """state_5.sqlite, thread_history_1.sqlite: the number changes with Codex versions; take the newest."""
    found = sorted(codex_home().glob(prefix + "_*.sqlite"), key=lambda f: f.stat().st_mtime, reverse=True)
    return found[0].name if found else prefix + ".sqlite"


def _short(obj, depth=0):
    if isinstance(obj, dict):
        return {k: _short(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_short(v, depth + 1) for v in obj[:200]]
    if isinstance(obj, str) and len(obj) > CODEX_TEXT_MAX:
        if looks_like_base64(obj):
            return f"[omitted {len(obj)} chars]"
        return obj[:CODEX_TEXT_MAX] + f"\n[... {len(obj) - CODEX_TEXT_MAX} more chars]"
    return obj


def _codex_item(item: dict) -> dict:
    item = dict(item)
    if item.get("type") == "imageGeneration":
        item.pop("result", None)   # the image itself (base64, megabytes)
    return _short(item)


THREAD_FIELDS = ("id", "title", "name", "cwd", "model", "reasoning_effort", "tokens_used", "git_branch", "git_origin_url",
                 "cli_version", "source", "originator", "thread_source", "archived", "created_at_ms", "updated_at_ms",
                 "first_user_message")


def codex_names() -> dict:
    """Thread names as the Codex app shows them (~/.codex/session_index.jsonl, the last entry per id wins)."""
    names = {}
    try:
        with open(codex_home() / "session_index.jsonl", encoding="utf-8") as fh:
            for raw in fh:
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                if e.get("id") and e.get("thread_name"):
                    names[str(e["id"])] = str(e["thread_name"]).strip()
    except OSError:
        pass
    return names


def codex_sync(cfg: dict, timeout: float = TIMEOUT_SECONDS, verbose: bool = False, dry_run: bool = False) -> tuple:
    """Send new items of all Codex threads. Returns (threads sent, items sent, failures)."""
    state = _codex_db(_codex_db_name("state"))
    hist = _codex_db(_codex_db_name("thread_history"))
    cols = {r[1] for r in state.execute("pragma table_info(threads)")}
    fields = [f for f in THREAD_FIELDS if f in cols]
    threads = state.execute(f"SELECT {', '.join(fields)}, source AS _src FROM threads ORDER BY updated_at_ms").fetchall()
    offsets = load_offsets()
    names = codex_names()
    sent_threads = sent_items = failed = 0
    for row in threads:
        th = {k: row[k] for k in fields}
        th["app_name"] = names.get(th["id"], "")
        if str(row["_src"] or "").startswith("{"):   # helper threads (guardian review, sub-agents)
            continue
        if th.get("first_user_message"):
            th["first_user_message"] = str(th["first_user_message"])[:300]
        cwd = str(th.get("cwd") or "")
        if cwd.startswith("\\\\?\\"):
            cwd = th["cwd"] = cwd[4:]
        key = "codex:" + th["id"]
        known = offsets.get(key) or {}
        last_ord = int(known.get("ord", -1))
        if (known.get("upd") == th.get("updated_at_ms") and known.get("ord") is not None
                and known.get("name", "") == th["app_name"] and known.get("v") == CODEX_META_V):
            continue
        if dry_run:
            n = hist.execute("SELECT count(*) FROM thread_items WHERE thread_id = ? AND rollout_ordinal > ?",
                             (th["id"], last_ord)).fetchone()[0]
            print(f"  {th['id'][:8]}  {n:5d} items  {str(th.get('title') or '')[:60]}")
            sent_threads += 1
            continue
        n_items, error = 0, None
        for _ in range(1000):
            rows = hist.execute(
                """SELECT turn_id, item_id, rollout_ordinal, created_at_ms, completed_at_ms, item_type, item_json
                   FROM thread_items WHERE thread_id = ? AND rollout_ordinal > ? ORDER BY rollout_ordinal LIMIT ?""",
                (th["id"], last_ord, CODEX_BATCH)).fetchall()
            lines = [{"type": "thread", "thread": th}]
            for r in rows:
                if r["item_type"] == "reasoning":
                    continue
                try:
                    item = json.loads(r["item_json"])
                except (TypeError, ValueError):
                    continue
                ts = r["created_at_ms"]
                lines.append({"type": "item", "thread_id": th["id"], "turn_id": r["turn_id"], "item_id": r["item_id"],
                              "ordinal": r["rollout_ordinal"], "created_at_ms": ts,
                              "completed_at_ms": r["completed_at_ms"], "item_type": r["item_type"],
                              "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts / 1000)) if ts else None,
                              "item": _codex_item(item)})
            payload = {"agent": "codex", "source_version": VERSION, "account": cfg["account"],
                       "machine": socket.gethostname(), "session_id": th["id"], "event": "codex-sync",
                       "cwd": cwd, "lines": lines}
            try:
                post(cfg["url"], cfg["token"], payload, timeout=timeout)
            except Exception as exc:
                error = exc
                break
            n_items += len(lines) - 1
            if rows:
                last_ord = rows[-1]["rollout_ordinal"]
            offsets[key] = {"ord": last_ord, "upd": th.get("updated_at_ms") if len(rows) < CODEX_BATCH else None,
                            "name": th["app_name"], "v": CODEX_META_V}
            save_offsets(offsets)
            if len(rows) < CODEX_BATCH:
                break
        if error:
            failed += 1
            log(f"codex upload failed for {th['id']}: {error}")
            if verbose:
                print(f"  {th['id'][:8]}  FAILED: {error}")
            if isinstance(error, urllib.error.HTTPError) and error.code in (401, 403):
                break
        else:
            sent_threads += 1
            sent_items += n_items
            if verbose:
                print(f"  {th['id'][:8]}  {n_items:5d} items  {str(th.get('title') or '')[:60]}")
    return sent_threads, sent_items, failed


CODEX_WINDOWS = {300: "five_hour", 10080: "seven_day"}


def codex_rate_limits(timeout: float = 20) -> dict:
    """Ask Codex itself for the subscription usage: start `codex app-server`, call account/rateLimits/read."""
    import shutil
    import subprocess
    import threading
    import queue

    exe = shutil.which("codex") or os.environ.get("CODEX_CLI_PATH")
    if not exe:
        raise FileNotFoundError("codex not found")
    kwargs = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    proc = subprocess.Popen([exe, "app-server"], **kwargs)
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [lines.put(raw) for raw in proc.stdout], daemon=True).start()

    def send(msg):
        proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        proc.stdin.flush()
    try:
        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "agent-logbook", "title": "Agent Logbook", "version": VERSION}}})
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read", "params": {"excludeResetCreditDetails": True}})
        end = time.time() + timeout
        while time.time() < end:
            try:
                raw = lines.get(timeout=1)
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if msg.get("id") == 2:
                if msg.get("error"):
                    raise RuntimeError(str(msg["error"])[:200])
                return msg.get("result") or {}
        raise TimeoutError("no answer from codex app-server")
    finally:
        try:
            proc.kill()
        except Exception:
            pass


def codex_usage(cfg: dict, force: bool = False) -> str:
    """Send Codex rate limits to /api/usage, at most every USAGE_EVERY seconds. Returns a short status."""
    last_file = state_dir() / "codex_usage_last.json"
    try:
        last = json.loads(last_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    if not force and time.time() - last.get("at", 0) < USAGE_EVERY:
        return "skipped (sent recently)"
    snap = (codex_rate_limits().get("rateLimits") or {})
    windows = {}
    for slot in ("primary", "secondary"):
        w = snap.get(slot)
        if isinstance(w, dict) and w.get("usedPercent") is not None:
            mins = int(w.get("windowDurationMins") or 0)
            windows[CODEX_WINDOWS.get(mins, f"window_{mins}m")] = {"used_percentage": w["usedPercent"],
                                                                    "resets_at": w.get("resetsAt")}
    if not windows:
        return "no usage data"
    payload = {"provider": "openai", "account": cfg["account"], "source": "codex-app-server", "windows": windows}
    body = gzip.compress(json.dumps(payload).encode("utf-8"))
    req = urllib.request.Request(cfg["url"].rstrip("/") + "/api/usage", data=body, method="POST", headers={
        "Content-Type": "application/json", "Content-Encoding": "gzip", "Authorization": f"Bearer {cfg['token']}",
        "User-Agent": f"agent-logbook-hook/{VERSION}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS):
        pass
    state_dir().mkdir(parents=True, exist_ok=True)
    last_file.write_text(json.dumps({"at": time.time()}), encoding="utf-8")
    return ", ".join(f"{k} {v['used_percentage']} %" for k, v in windows.items())


def codex_import(argv: list) -> int:
    """python logbook_hook.py --codex-import [--dry-run]: send all Codex threads (safe to repeat)."""
    cfg = codex_config()
    if not cfg["url"] or not cfg["token"]:
        print("No server settings found. Run --codex-install first.")
        return 1
    started = time.time()
    try:
        n, items, failed = codex_sync(cfg, timeout=120, verbose=True, dry_run="--dry-run" in argv)
    except FileNotFoundError as exc:
        print(f"Codex data not found: {exc}")
        return 1
    print(f"Done in {time.time() - started:.0f} s: {n} threads, {items} items, {failed} failed. Account: {cfg['account']}"
          + (" Run the command again to retry the failed ones." if failed else ""))
    if "--dry-run" not in argv:
        try:
            print(f"Codex usage: {codex_usage(cfg, force=True)}")
        except Exception as exc:
            print(f"Codex usage not available: {exc}")
    return 1 if failed else 0


def codex_stop() -> int:
    """Codex Stop hook: return at once and sync in a detached process (never slows Codex down)."""
    import subprocess
    try:
        sys.stdin.read()
    except Exception:
        pass
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--codex-sync"], **kwargs)
    return 0


def codex_sync_once() -> int:
    """Detached part of the Stop hook. A lock file keeps two syncs from running at the same time."""
    lock = state_dir() / "codex_sync.lock"
    state_dir().mkdir(parents=True, exist_ok=True)
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < 300:
            return 0
        lock.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return 0
    try:
        time.sleep(2)   # let Codex finish writing the turn
        cfg = codex_config()
        if cfg["url"] and cfg["token"]:
            codex_sync(cfg, timeout=30)
            try:
                codex_usage(cfg)
            except Exception as exc:
                log(f"codex usage: {exc}")
    finally:
        lock.unlink(missing_ok=True)
    return 0


def codex_install(argv: list) -> int:
    """Register the Stop hook in ~/.codex/hooks.json (other hooks stay) and save the server settings.

    python logbook_hook.py --codex-install --url https://logbook.example.com [--account work]
    """
    import argparse
    import getpass
    import shutil

    ap = argparse.ArgumentParser(prog="logbook_hook.py --codex-install")
    ap.add_argument("--codex-install", action="store_true")
    ap.add_argument("--url", required=True)
    ap.add_argument("--account", default="")
    args = ap.parse_args(argv)

    known = codex_config()
    prompt = "Upload token (alb_..., Enter = use the one of Claude Code): " if known["token"] else "Upload token (alb_...): "
    token = (os.environ.get("AGENT_LOGBOOK_TOKEN") or getpass.getpass(prompt)).strip() or known["token"] or ""
    if not token.startswith("alb_"):
        print("That does not look like an upload token (it starts with alb_). Nothing changed.")
        return 1
    account = args.account or known["account"]

    target = state_dir() / "logbook_hook.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve() != target.resolve():
        shutil.copyfile(__file__, target)
    cfg_file = state_dir() / "codex.json"
    cfg_file.write_text(json.dumps({"url": args.url.rstrip("/"), "token": token, "account": account,
                                     **({"web": args.web.rstrip("/")} if args.web else {})}, indent=2),
                        encoding="utf-8")
    try:
        os.chmod(cfg_file, 0o600)
    except OSError:
        pass

    hooks_path = codex_home() / "hooks.json"
    data = {}
    if hooks_path.is_file():
        raw = hooks_path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw) if raw.strip() else {}
        except ValueError:
            print(f"{hooks_path} is not valid JSON. Nothing changed.")
            return 1
        backup = hooks_path.with_name(hooks_path.name + ".bak-agent-logbook")
        if not backup.exists():
            backup.write_text(raw, encoding="utf-8")
            print(f"Backup: {backup}")
    command = f"{_quote(sys.executable)} {_quote(str(target))} --codex-stop"
    hooks = data.setdefault("hooks", {})
    stop = [g for g in hooks.get("Stop", [])
            if not any("logbook_hook.py" in str(h.get("command", "")) for h in g.get("hooks", []))]
    stop.append({"hooks": [{"type": "command", "command": command, "timeout": 10}]})
    hooks["Stop"] = stop
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = hooks_path.with_name(hooks_path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(hooks_path)
    print(f"Codex hook installed: {command}")
    print(f"Hooks updated: {hooks_path}  (account: {account})")
    try:
        state = _codex_db(_codex_db_name("state"))
        print(f"Codex threads found: {state.execute('SELECT count(*) FROM threads').fetchone()[0]}")
    except Exception as exc:
        print(f"Codex data not readable: {exc}")
    return 0


# ---------------------------------------------------------------------------
# OpenCode: sessions with open-weight models; OpenCode 2.x keeps them in SQLite (opencode.db).
# ---------------------------------------------------------------------------
OPENCODE_SKIP = {"system", "idle"}          # instructions (long, the same every time) and turn-end markers
OPENCODE_SESSION_FIELDS = ("id", "title", "directory", "project_id", "agent", "model", "cost", "tokens_input",
                           "tokens_output", "tokens_reasoning", "tokens_cache_read", "tokens_cache_write", "version",
                           "time_created", "time_updated", "time_archived")
OPENCODE_META_V = 2   # 2: sends web_url
OPENCODE_WEB = "http://127.0.0.1:28894"   # the web UI of the OpenCode desktop app's background service


def opencode_db_path() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "opencode" / "opencode.db"


def opencode_config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "opencode"


def _opencode_db():
    import sqlite3
    path = opencode_db_path()
    if not path.is_file():
        raise FileNotFoundError(str(path))
    con = sqlite3.connect("file:" + str(path).replace("\\", "/") + "?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _opencode_data(kind: str, data: dict) -> dict:
    if kind == "assistant":
        data = dict(data)
        content = []
        for part in data.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "reasoning":
                continue   # the model's thinking: long and not needed for search
            content.append(part)
        data["content"] = content
    return _short(data)


def opencode_sync(cfg: dict, timeout: float = TIMEOUT_SECONDS, verbose: bool = False, dry_run: bool = False) -> tuple:
    """Send new messages of all OpenCode sessions. Returns (sessions sent, messages sent, failures)."""
    db = _opencode_db()
    cols = {r[1] for r in db.execute("pragma table_info(session_v2)")}
    fields = [f for f in OPENCODE_SESSION_FIELDS if f in cols]
    sub = "WHERE parent_id IS NULL" if "parent_id" in cols else ""   # sub-agent sessions belong to their parent
    sessions = db.execute(f"SELECT {', '.join(fields)} FROM session_v2 {sub} ORDER BY time_updated").fetchall()
    offsets = load_offsets()
    sent_s = sent_m = failed = 0
    for row in sessions:
        se = {k: row[k] for k in fields}
        try:
            se["model"] = json.loads(se["model"]) if se.get("model") else None
        except (TypeError, ValueError):
            pass
        se["web_url"] = cfg.get("web") or OPENCODE_WEB
        key = "opencode:" + se["id"]
        known = offsets.get(key) or {}
        last_seq, last_upd = int(known.get("seq", -1)), int(known.get("mu", 0))
        if known.get("upd") == se.get("time_updated") and known.get("v") == OPENCODE_META_V:
            continue
        cond = "session_id = ? AND (seq > ? OR time_updated > ?)"
        if dry_run:
            n = db.execute(f"SELECT count(*) FROM session_message WHERE {cond}", (se["id"], last_seq, last_upd)).fetchone()[0]
            print(f"  {se['id'][4:12]}  {n:5d} messages  {str(se.get('title') or '')[:60]}")
            sent_s += 1
            continue
        rows = db.execute(f"SELECT id, type, seq, time_created, time_updated, data FROM session_message WHERE {cond} "
                          "ORDER BY seq", (se["id"], last_seq, last_upd)).fetchall()
        n_msgs, error = 0, None
        for start in range(0, max(len(rows), 1), CODEX_BATCH):
            chunk = rows[start:start + CODEX_BATCH]
            lines = [{"type": "session", "session": se}]
            for r in chunk:
                if r["type"] in OPENCODE_SKIP:
                    continue
                try:
                    data = json.loads(r["data"]) if r["data"] else {}
                except (TypeError, ValueError):
                    continue
                ts = r["time_created"]
                lines.append({"type": "message", "id": r["id"], "seq": r["seq"], "kind": r["type"],
                              "time_created": ts, "time_updated": r["time_updated"],
                              "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts / 1000)) if ts else None,
                              "data": _opencode_data(r["type"], data)})
            payload = {"agent": "opencode", "source_version": VERSION, "account": cfg["account"],
                       "machine": socket.gethostname(), "session_id": se["id"], "event": "opencode-sync",
                       "cwd": se.get("directory") or "", "lines": lines}
            try:
                post(cfg["url"], cfg["token"], payload, timeout=timeout)
            except Exception as exc:
                error = exc
                break
            n_msgs += len(lines) - 1
            if chunk:
                last_seq = max(last_seq, max(r["seq"] for r in chunk))
                last_upd = max(last_upd, max(int(r["time_updated"] or 0) for r in chunk))
            done = start + CODEX_BATCH >= len(rows)
            offsets[key] = {"seq": last_seq, "mu": last_upd, "upd": se.get("time_updated") if done else None,
                            "v": OPENCODE_META_V}
            save_offsets(offsets)
        if error:
            failed += 1
            log(f"opencode upload failed for {se['id']}: {error}")
            if verbose:
                print(f"  {se['id'][4:12]}  FAILED: {error}")
            if isinstance(error, urllib.error.HTTPError) and error.code in (401, 403):
                break
        else:
            sent_s += 1
            sent_m += n_msgs
            if verbose:
                print(f"  {se['id'][4:12]}  {n_msgs:5d} messages  {str(se.get('title') or '')[:60]}")
    return sent_s, sent_m, failed


def opencode_import(argv: list) -> int:
    """python logbook_hook.py --opencode-import [--dry-run]: send all OpenCode sessions (safe to repeat)."""
    cfg = codex_config("opencode_logbook.json")
    if not cfg["url"] or not cfg["token"]:
        print("No server settings found. Run --opencode-install first.")
        return 1
    started = time.time()
    try:
        n, msgs, failed = opencode_sync(cfg, timeout=120, verbose=True, dry_run="--dry-run" in argv)
    except FileNotFoundError as exc:
        print(f"OpenCode data not found: {exc}")
        return 1
    print(f"Done in {time.time() - started:.0f} s: {n} sessions, {msgs} messages, {failed} failed. Account: {cfg['account']}"
          + (" Run the command again to retry the failed ones." if failed else ""))
    return 1 if failed else 0


def opencode_sync_once() -> int:
    """Started by the OpenCode plugin after an answer. A lock file keeps two syncs from running at once."""
    lock = state_dir() / "opencode_sync.lock"
    state_dir().mkdir(parents=True, exist_ok=True)
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < 300:
            return 0
        lock.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return 0
    try:
        time.sleep(2)   # let OpenCode finish writing the turn
        cfg = codex_config("opencode_logbook.json")
        if cfg["url"] and cfg["token"]:
            n, msgs, failed = opencode_sync(cfg, timeout=30)
            if n or failed:
                log(f"opencode sync: {n} sessions, {msgs} messages, {failed} failed")
    finally:
        lock.unlink(missing_ok=True)
    return 0


OPENCODE_PLUGIN = """// Agent Logbook: after each OpenCode answer, send the new messages to the logbook.
// Written by logbook_hook.py --opencode-install; remove this file to switch it off.
import { spawn } from "node:child_process";

const PYTHON = %(python)s;
const HOOK = %(hook)s;
let timer = null;

function sync() {
  try {
    spawn(PYTHON, [HOOK, "--opencode-sync"], { detached: true, stdio: "ignore", windowsHide: true }).unref();
  } catch (e) {}
}

export const AgentLogbook = async () => ({
  event: async ({ event }) => {
    const type = String((event && event.type) || "");
    if (!/idle/i.test(type)) return;
    clearTimeout(timer);
    timer = setTimeout(sync, 1500);
  },
});
"""


def opencode_install(argv: list) -> int:
    """Put a small plugin into ~/.config/opencode/plugins (other plugins stay) and save the server settings.

    python logbook_hook.py --opencode-install --url https://logbook.example.com [--account work]
    """
    import argparse
    import getpass
    import shutil

    ap = argparse.ArgumentParser(prog="logbook_hook.py --opencode-install")
    ap.add_argument("--opencode-install", action="store_true")
    ap.add_argument("--url", required=True)
    ap.add_argument("--account", default="")
    ap.add_argument("--web", default="", help="address of OpenCode's web UI, default " + OPENCODE_WEB)
    args = ap.parse_args(argv)

    known = codex_config("opencode_logbook.json")
    prompt = "Upload token (alb_..., Enter = use the saved one): " if known["token"] else "Upload token (alb_...): "
    token = (os.environ.get("AGENT_LOGBOOK_TOKEN") or getpass.getpass(prompt)).strip() or known["token"] or ""
    if not token.startswith("alb_"):
        print("That does not look like an upload token (it starts with alb_). Nothing changed.")
        return 1
    account = args.account or known["account"]

    target = state_dir() / "logbook_hook.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve() != target.resolve():
        shutil.copyfile(__file__, target)
    cfg_file = state_dir() / "opencode_logbook.json"
    cfg_file.write_text(json.dumps({"url": args.url.rstrip("/"), "token": token, "account": account}, indent=2),
                        encoding="utf-8")
    try:
        os.chmod(cfg_file, 0o600)
    except OSError:
        pass

    plugin_dir = opencode_config_dir() / "plugins"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    python = sys.executable.replace("\\", "/")
    if python.lower().endswith("python.exe") and Path(python[:-10] + "pythonw.exe").is_file():
        python = python[:-10] + "pythonw.exe"   # no console window flashing up on Windows
    plugin = plugin_dir / "agent-logbook.js"
    plugin.write_text(OPENCODE_PLUGIN % {"python": json.dumps(python), "hook": json.dumps(str(target).replace("\\", "/"))},
                      encoding="utf-8")
    print(f"OpenCode plugin written: {plugin}")
    print(f"Settings saved: {cfg_file}  (account: {account})")
    try:
        db = _opencode_db()
        print(f"OpenCode sessions found: {db.execute('SELECT count(*) FROM session_v2').fetchone()[0]}")
    except Exception as exc:
        print(f"OpenCode data not readable: {exc}")
    print("Restart OpenCode so it loads the plugin.")
    return 0


if __name__ == "__main__":
    if "--opencode-install" in sys.argv[1:]:
        sys.exit(opencode_install(sys.argv[1:]))
    if "--opencode-import" in sys.argv[1:]:
        sys.exit(opencode_import(sys.argv[1:]))
    if "--opencode-sync" in sys.argv[1:]:
        try:
            sys.exit(opencode_sync_once())
        except Exception as exc:  # never break OpenCode
            log(f"opencode error: {exc}")
            sys.exit(0)
    if "--codex-install" in sys.argv[1:]:
        sys.exit(codex_install(sys.argv[1:]))
    if "--codex-import" in sys.argv[1:]:
        sys.exit(codex_import(sys.argv[1:]))
    if "--codex-stop" in sys.argv[1:] or "--codex-sync" in sys.argv[1:]:
        try:
            sys.exit(codex_stop() if "--codex-stop" in sys.argv[1:] else codex_sync_once())
        except Exception as exc:  # never break Codex
            log(f"codex error: {exc}")
            sys.exit(0)
    if "--install" in sys.argv[1:]:
        sys.exit(install(sys.argv[1:]))
    if "--import" in sys.argv[1:]:
        sys.exit(import_all(sys.argv[1:]))
    if "--statusline" in sys.argv[1:] or "--send-usage" in sys.argv[1:]:
        try:
            sys.exit(statusline() if "--statusline" in sys.argv[1:] else send_usage())
        except Exception as exc:  # never break the status line
            log(f"status line error: {exc}")
            sys.exit(0)
    try:
        sys.exit(main())
    except Exception as exc:  # never break Claude Code
        try:
            log(f"unexpected error: {exc}")
        except Exception:
            pass
        sys.exit(0)
