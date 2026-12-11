"""Invented Claude Code transcript lines (never real data)."""

SESSION = "11111111-2222-3333-4444-555555555555"


def _base(uuid: str, ts: str, **extra) -> dict:
    return {
        "uuid": uuid, "timestamp": ts, "sessionId": SESSION, "cwd": "/home/dev/demo-shop",
        "gitBranch": "main", "version": "2.1.0", "isSidechain": False, **extra,
    }


def user(uuid: str, ts: str, text, **extra) -> dict:
    return {"type": "user", "message": {"role": "user", "content": text}, **_base(uuid, ts, **extra)}


def assistant(uuid: str, ts: str, msg_id: str, blocks: list, usage: dict | None = None,
              model: str = "claude-test-1") -> dict:
    return {
        "type": "assistant",
        "message": {"id": msg_id, "role": "assistant", "model": model, "content": blocks,
                    "usage": usage or {"input_tokens": 10, "output_tokens": 50,
                                       "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200}},
        **_base(uuid, ts),
    }


def first_batch() -> list:
    return [
        user("u1", "2026-01-10T09:00:00Z",
             "How does the subscription work? <system-reminder>internal note</system-reminder>"),
        user("meta", "2026-01-10T09:00:01Z", "Caveat: injected", isMeta=True),
        assistant("a1", "2026-01-10T09:00:05Z", "msg_1", [{"type": "thinking", "thinking": "secret thoughts"}]),
        assistant("a2", "2026-01-10T09:00:06Z", "msg_1",
                  [{"type": "text", "text": "Think of a tap filling a bucket (Eimer): it refills every day, "
                                            "and when it is full the rest overflows."}],
                  usage={"input_tokens": 10, "output_tokens": 80,
                         "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200}),
        assistant("a3", "2026-01-10T09:00:07Z", "msg_2",
                  [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
        user("u2", "2026-01-10T09:00:08Z",
             [{"type": "tool_result", "tool_use_id": "t1", "content": "README.md"}]),
        user("u3", "2026-01-10T09:01:00Z",
             "My key is sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 and password=hunter2hunter2. "
             "Also compare with Contoso pricing, the geheimer plan."),
        {"type": "ai-title", "aiTitle": "Subscription energy model", "sessionId": SESSION},
        {"type": "cost-state", "sessionId": SESSION, "totalCostUSD": 0.42,
         "modelUsage": {"claude-test-1": {"inputTokens": 30}}},
    ]


def second_batch() -> list:
    return [
        user("u4", "2026-01-10T10:00:00Z", "Thanks, now plan the deployment."),
        assistant("a4", "2026-01-10T10:00:05Z", "msg_3", [{"type": "text", "text": "Deployment plan: step one."}],
                  usage={"input_tokens": 5, "output_tokens": 20,
                         "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 100}),
    ]


def payload(lines: list, remote: str | None = "cse_TESTREMOTE01") -> dict:
    return {
        "agent": "claude_code", "account": "work", "machine": "devbox", "session_id": SESSION,
        "remote_session_id": remote, "event": "Stop", "cwd": "/home/dev/demo-shop", "lines": lines,
    }
