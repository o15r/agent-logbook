import gzip
import json

from logbook.db import conn

from fixtures import first_batch, payload, second_batch


def post(client, token, body, gz=True):
    data = json.dumps(body).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if gz:
        data = gzip.compress(data)
        headers["Content-Encoding"] = "gzip"
    return client.post("/api/ingest", content=data, headers=headers)


def test_ingest_requires_token(client):
    assert client.post("/api/ingest", json=payload([])).status_code == 401
    assert post(client, "alb_wrong", payload([])).status_code == 401


def test_ingest_creates_session(client, token):
    r = post(client, token, payload(first_batch()))
    assert r.status_code == 202, r.text
    with conn() as c:
        s = c.execute("SELECT * FROM sessions").fetchone()
        msgs = c.execute("SELECT role, text, model FROM messages ORDER BY ts").fetchall()
    assert s["title"] == "Subscription energy model"
    assert s["origin"] == "cloud"
    assert s["resume_url"] == "https://claude.ai/code/session_TESTREMOTE01"
    assert s["resume_command"] == 'cd "/home/dev/demo-shop" && claude --resume 11111111-2222-3333-4444-555555555555'
    assert s["models"] == ["claude-test-1"]
    assert float(s["cost_usd"]) == 0.42
    # u1, a2 (text), u3 – no meta, no thinking-only, no tool call or tool result
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert "system-reminder" not in msgs[0]["text"] and "internal note" not in msgs[0]["text"]
    # msg_1 counted once with the larger numbers, msg_2 once
    assert s["output_tokens"] == 80 + 50
    assert s["cache_read_tokens"] == 2000
    assert s["message_count"] == 3


def test_secrets_are_redacted(client, token):
    post(client, token, payload(first_batch()))
    with conn() as c:
        text = c.execute("SELECT text FROM messages WHERE external_id = 'u3'").fetchone()["text"]
        raw = c.execute("SELECT data::text AS d FROM events").fetchall()
    assert "sk-ant-" not in text and "hunter2" not in text
    assert "[redacted]" in text
    assert not any("hunter2" in r["d"] or "sk-ant-api03" in r["d"] for r in raw)


def test_ingest_is_idempotent_and_incremental(client, token):
    post(client, token, payload(first_batch()))
    again = post(client, token, payload(first_batch())).json()
    assert again["new_events"] == 0
    r = post(client, token, payload(second_batch())).json()
    assert r["messages"] == 5
    with conn() as c:
        s = c.execute("SELECT * FROM sessions").fetchone()
        assert c.execute("SELECT count(*) AS n FROM sessions").fetchone()["n"] == 1
    assert s["context_tokens"] == 5 + 20 + 3000 + 100
    assert s["context_window"] == 200_000
    assert s["last_activity_at"].isoformat().startswith("2026-01-10T10:00:05")


def test_unknown_agent(client, token):
    body = payload([])
    body["agent"] = "nope"
    assert post(client, token, body).status_code == 422


def test_resume_command_windows_uses_semicolon():
    from logbook.adapters.claude_code import resume_command
    assert resume_command("abc", "C:\\Users\\dev\\shop") == 'cd "C:\\Users\\dev\\shop"; claude --resume abc'
    assert resume_command("abc", "/home/dev/shop") == 'cd "/home/dev/shop" && claude --resume abc'


def test_desktop_app_title_and_id(client, token):
    body = payload(first_batch())
    body.update(app_session_id="local_de59db5f-2ab3-4eea-a48b-53a99151a039", app_title="Title from the app")
    assert post(client, token, body).status_code == 202
    # a later batch without lines only updates the metadata; a bad id is ignored
    body = payload([])
    body.update(app_session_id="local_../../evil", app_title="Renamed in the app")
    assert post(client, token, body).status_code == 202
    with conn() as c:
        s = c.execute("SELECT title, app_session_id FROM sessions").fetchone()
    assert s["title"] == "Renamed in the app"
    assert s["app_session_id"] == "local_de59db5f-2ab3-4eea-a48b-53a99151a039"


def test_usage_endpoint(client, token):
    body = {"provider": "anthropic", "account": "work", "source": "statusline",
            "windows": {"five_hour": {"used_percentage": 42.5, "resets_at": 1796700000},
                        "bad name!": {"used_percentage": 1}, "seven_day": {"used_percentage": "x"}}}
    r = client.post("/api/usage", json=body, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 202, r.text
    assert r.json() == {"stored": 1}
    with conn() as c:
        u = c.execute("SELECT window_name, utilization FROM usage_snapshots").fetchone()
    assert u["window_name"] == "five_hour" and float(u["utilization"]) == 0.425
    assert client.post("/api/usage", json=body).status_code == 401


def test_nul_characters_are_dropped(client, token):
    lines = first_batch()
    lines[0]["message"]["content"] = "MT4-Builds.\n��\r\x00Ende"
    r = post(client, token, payload(lines))
    assert r.status_code == 202, r.text
    with conn() as c:
        texts = [m["text"] for m in c.execute("SELECT text FROM messages").fetchall()]
    assert any("MT4-Builds" in t and "Ende" in t and "\x00" not in t for t in texts)


def test_codex_thread(client, token):
    tid = "019aaaaa-1111-7000-8000-000000000001"
    lines = [
        {"type": "thread", "thread": {"id": tid, "title": "Preiskalkulator", "cwd": "D:\\Projekt", "model": "gpt-x",
                                      "tokens_used": 5000, "created_at_ms": 1796000000000, "updated_at_ms": 1796000060000}},
        {"type": "item", "turn_id": "t1", "item_id": "u1", "created_at_ms": 1796000000000, "item_type": "userMessage",
         "item": {"type": "userMessage", "content": [{"type": "text", "text": "<environment_context>x</environment_context>Rechne MwSt"}]}},
        {"type": "item", "turn_id": "t1", "item_id": "c1", "created_at_ms": 1796000001000, "item_type": "commandExecution",
         "item": {"type": "commandExecution", "command": "ls"}},
        {"type": "item", "turn_id": "t1", "item_id": "a1", "created_at_ms": 1796000002000, "item_type": "agentMessage",
         "item": {"type": "agentMessage", "text": "19 % MwSt sind drin."}},
    ]
    body = {"agent": "codex", "session_id": tid, "account": "work", "cwd": "D:\\Projekt", "lines": lines}
    assert post(client, token, body).status_code == 202
    assert post(client, token, body).status_code == 202   # repeat: no duplicates
    with conn() as c:
        s = c.execute("SELECT * FROM sessions WHERE agent = 'codex'").fetchone()
        msgs = c.execute("SELECT role, text, tool_names FROM messages WHERE session_id = %s ORDER BY ts", (s["id"],)).fetchall()
        acc = c.execute("SELECT provider FROM accounts WHERE id = %s", (s["account_id"],)).fetchone()
    assert s["title"] == "Preiskalkulator"
    assert s["resume_url"] == f"codex://threads/{tid}"
    assert s["resume_command"] == f'cd "D:\\Projekt"; codex resume {tid}'
    assert s["input_tokens"] == 5000 and s["folder_id"] is None
    assert acc["provider"] == "openai"
    assert [(m["role"], m["text"]) for m in msgs] == [("user", "Rechne MwSt"), ("assistant", "19 % MwSt sind drin.")]
    assert msgs[1]["tool_names"] == ["shell"]


def test_codex_title_fallbacks():
    from logbook.adapters.codex import codex_title
    assert codex_title({"app_name": "Mail-Agent aufräumen", "title": "Automation: x\nAutomation ID: y"}) == "Mail-Agent aufräumen"
    assert codex_title({"title": "Automation: Mail-Agent\nAutomation ID: ma"}) == "Automation: Mail-Agent"
    assert codex_title({"title": "# Files mentioned by the user:\n\n## a.png\nBitte prüfe das Logo"}) == "a.png"
    assert codex_title({"title": "<codex_delegation>\n<source_thread_id>1</source_thread_id>\n</codex_delegation>\nBaue Teil 2"}) == "Baue Teil 2"


def test_opencode_session(client, token):
    sid = "ses_d9fb0de66ffeYSNcvHCcjtQYrR"
    model = {"id": "glm-5.3", "providerID": "acme"}
    lines = [
        {"type": "session", "session": {"id": sid, "title": "Bucket", "directory": "D:\\Projekt", "version": "2.2.5",
                                        "cost": 0.0231, "model": model, "web_url": "http://127.0.0.1:28894", "time_created": 1796000000000,
                                        "time_updated": 1796000060000}},
        {"type": "message", "id": "msg_1", "seq": 1, "kind": "user", "time_created": 1796000000000,
         "data": {"time": {"created": 1796000000000}, "text": "Wie geht der Eimer?"}},
        {"type": "message", "id": "msg_2", "seq": 2, "kind": "assistant", "time_created": 1796000001000,
         "data": {"model": model, "content": [{"type": "tool", "tool": "bash"}],
                  "tokens": {"input": 100, "output": 10, "reasoning": 5, "cache": {"read": 7, "write": 0}}}},
        {"type": "message", "id": "msg_3", "seq": 3, "kind": "assistant", "time_created": 1796000002000,
         "data": {"model": model, "content": [{"type": "text", "text": "Er läuft über."}],
                  "tokens": {"input": 200, "output": 20, "cache": {}}}},
    ]
    body = {"agent": "opencode", "session_id": sid, "account": "work", "cwd": "D:\\Projekt", "lines": lines}
    assert post(client, token, body).status_code == 202
    assert post(client, token, body).status_code == 202   # repeat: no duplicates
    with conn() as c:
        s = c.execute("SELECT * FROM sessions WHERE agent = 'opencode'").fetchone()
        msgs = c.execute("SELECT role, text, tool_names FROM messages WHERE session_id = %s ORDER BY ts", (s["id"],)).fetchall()
        acc = c.execute("SELECT provider FROM accounts WHERE id = %s", (s["account_id"],)).fetchone()
    assert s["title"] == "Bucket" and s["models"] == ["acme/glm-5.3"]
    assert s["resume_url"] == f"http://127.0.0.1:28894/server/aHR0cDovLzEyNy4wLjAuMToyODg5NA/session/{sid}"
    assert s["resume_command"] == f'cd "D:\\Projekt"; opencode --session {sid}'
    assert s["input_tokens"] == 300 and s["output_tokens"] == 35 and float(s["cost_usd"]) == 0.0231
    assert acc["provider"] == "opencode"
    assert [(m["role"], m["text"]) for m in msgs] == [("user", "Wie geht der Eimer?"), ("assistant", "Er läuft über.")]
    assert msgs[1]["tool_names"] == ["bash"]
    usage = client.get("/api/usage")
    if usage.status_code == 200:
        assert any(c["agent"] == "opencode" for c in usage.json()["costs"])
