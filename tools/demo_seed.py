"""Fill an EMPTY database with invented demo sessions (for screenshots and trying the UI).

  LOGBOOK_DATABASE_URL=postgresql://.../logbook_demo LOGBOOK_SECRET_KEY=... \
    PYTHONPATH=server python tools/demo_seed.py

Everything here is made up. It refuses to run if the database already has sessions.
"""
import random
import uuid
from datetime import datetime, timedelta, timezone

from logbook import db
from logbook.ingest import ingest

random.seed(7)
NOW = datetime.now(timezone.utc)

FOLDERS = {"Webshop": ["Checkout", "Search"], "Infrastructure": ["Backups"], "Research": []}

# (title, folder, agent model, account, machine or None for cloud, hours ago, turns)
SESSIONS = [
    ("Fix rounding in VAT calculation", "Checkout", "claude-opus-5-5", "work", "laptop", 2, [
        ("The invoice total is off by one cent for some baskets. Can you find out why?",
         "The VAT is rounded per line and again on the total. I changed `calc_vat()` to round once, at the end, "
         "and added a test with the basket from the bug report:\n\n```python\nassert total(basket) == Decimal(\"119.00\")\n```"),
        ("Does that also cover discounts?", "Yes – discounts are applied before VAT now, as the tax office expects."),
    ]),
    ("Payment provider webhook retries", "Checkout", "claude-fable-5-2", "work", None, 26, [
        ("Webhooks from the payment provider arrive twice sometimes. Make the handler idempotent.",
         "I store the event id in a unique column and skip events I have already seen. Retries are safe now."),
    ]),
    ("Typo-tolerant product search", "Search", "claude-opus-5-5", "work", "workstation", 5, [
        ("Customers search for 'bluetoth speaker' and get nothing.",
         "I added a trigram index and a fallback query with `similarity()`. 'bluetoth' now finds 'Bluetooth speaker'."),
        ("And German umlauts? 'Kuehlschrank' should find 'Kühlschrank'.",
         "Done: the search folds ü→ue, ö→oe, ä→ae and ß→ss on both sides."),
    ]),
    ("Nightly database backup to object storage", "Backups", "claude-fable-5-2", "private", "homeserver", 50, [
        ("Set up a nightly pg_dump with 14 days retention.",
         "A systemd timer runs `pg_dump -Fc` at 02:30, uploads to the bucket and deletes dumps older than 14 days. "
         "A restore test runs every Sunday."),
    ]),
    ("Compare open-weight models for code review", "Research", "claude-opus-5-5", "private", None, 74, [
        ("Which open-weight models are good enough for automated code review?",
         "For review comments, larger instruction-tuned models did clearly better than small ones; "
         "the leaking bucket analogy fits: small models drop context once the diff grows."),
    ]),
    ("Rate limits explained like a leaking bucket", None, "claude-fable-5-2", "private", "laptop", 1, [
        ("Explain token bucket vs. leaking bucket rate limiting.",
         "A leaking bucket drains at a fixed rate; requests that do not fit overflow and are rejected. "
         "A token bucket allows short bursts as long as tokens are left."),
    ]),
    ("Dark mode for the admin panel", None, "claude-haiku-5-5", "work", "laptop", 9, [
        ("Add a dark mode that follows the system setting.",
         "I moved all colours to CSS variables and added a `prefers-color-scheme: dark` block plus a toggle."),
    ]),
    ("Migrate cron jobs to systemd timers", "Infrastructure", "claude-fable-5-2", "private", "homeserver", 120, [
        ("Move the three cron jobs to systemd timers.", "Done. Each job has a .service and a .timer; logs go to the journal."),
    ]),
]


# Codex threads: (title, folder, model, account, hours ago, [(question, tools, answer)])
CODEX = [
    ("Price calculator: add shipping zones", "Webshop", "gpt-6.2-sol", "work", 4, [
        ("Shipping should depend on the zone (DE, EU, world). Add it to the price calculator.",
         ["shell", "apply_patch"], "Added a `zones.json` and a lookup in `shipping_cost()`. All 42 tests pass."),
    ]),
    ("Clean up the mail rules", None, "gpt-6.2-sol", "private", 30, [
        ("Sort newsletters into one folder and archive everything older than 90 days.",
         ["shell"], "Done: 3 rules created, 1,284 mails archived."),
    ]),
]

# OpenCode sessions with open-weight models: (title, folder, provider/model, cost USD, hours ago, turns)
OPENCODE = [
    ("Write a README for the backup scripts", "Backups", ("zai", "glm-5.3"), 0.0184, 7, [
        ("Write a short README for the scripts in ./backup.",
         "README.md now explains the timer, the retention and how to restore a dump."),
    ]),
    ("Translate error messages to German", "Checkout", ("zai", "glm-5.3-flash"), 0.0412, 28, [
        ("Translate the checkout error messages to German.", "All 23 messages are in `de.json`; the placeholders stay as they were."),
    ]),
]


def ms(dt):
    return int(dt.timestamp() * 1000)


def codex_lines(tid, title, model, turns, start):
    out = [{"type": "thread", "thread": {"id": tid, "name": title, "cwd": "/home/dev/project", "model": model,
                                          "tokens_used": random.randint(20_000, 90_000), "created_at_ms": ms(start)}}]
    ts = start
    for n, (question, tools, answer) in enumerate(turns):
        turn = f"t{n}"
        out.append({"type": "item", "turn_id": turn, "item_id": f"{turn}u", "created_at_ms": ms(ts), "item_type": "userMessage",
                    "item": {"type": "userMessage", "content": [{"type": "text", "text": question}]}})
        for k, tool in enumerate(tools):
            ts += timedelta(minutes=1)
            kind = {"shell": "commandExecution", "apply_patch": "fileChange"}[tool]
            out.append({"type": "item", "turn_id": turn, "item_id": f"{turn}c{k}", "created_at_ms": ms(ts), "item_type": kind,
                        "item": {"type": kind, "command": "pytest -q"}})
        ts += timedelta(minutes=2)
        out.append({"type": "item", "turn_id": turn, "item_id": f"{turn}a", "created_at_ms": ms(ts), "item_type": "agentMessage",
                    "item": {"type": "agentMessage", "text": answer}})
    return out


def opencode_lines(sid, title, model, cost, turns, start):
    m = {"id": model[1], "providerID": model[0]}
    out = [{"type": "session", "session": {"id": sid, "title": title, "directory": "/home/dev/project", "version": "1.0.0",
                                           "cost": cost, "model": m, "time_created": ms(start), "time_updated": ms(start)}}]
    ts, seq = start, 0
    for question, answer in turns:
        seq += 1
        out.append({"type": "message", "id": f"msg_{seq}", "seq": seq, "kind": "user", "time_created": ms(ts),
                    "data": {"time": {"created": ms(ts)}, "text": question}})
        ts += timedelta(minutes=3)
        seq += 1
        out.append({"type": "message", "id": f"msg_{seq}", "seq": seq, "kind": "assistant", "time_created": ms(ts),
                    "data": {"time": {"created": ms(ts)}, "model": m, "content": [{"type": "text", "text": answer}],
                             "cost": cost / len(turns),
                             "tokens": {"input": random.randint(4000, 30000), "output": random.randint(300, 2000),
                                        "reasoning": 0, "cache": {"read": 0, "write": 0}}}})
    return out


def lines_for(title, model, turns, start, remote):
    out, ts = [], start
    parent = None
    for i, (question, answer) in enumerate(turns):
        uid = str(uuid.uuid4())
        out.append({"type": "user", "uuid": uid, "parentUuid": parent, "timestamp": ts.isoformat(),
                    "cwd": "/home/dev/project", "gitBranch": "main", "version": "2.0.0",
                    "message": {"role": "user", "content": question}})
        ts += timedelta(minutes=random.randint(1, 6))
        ctx = random.randint(20_000, 160_000) + i * 15_000
        aid = str(uuid.uuid4())
        out.append({"type": "assistant", "uuid": aid, "parentUuid": uid, "timestamp": ts.isoformat(),
                    "message": {"id": f"msg_{uuid.uuid4().hex[:12]}", "role": "assistant", "model": model,
                                "content": [{"type": "text", "text": answer}],
                                "usage": {"input_tokens": random.randint(5, 400), "output_tokens": random.randint(800, 9000),
                                          "cache_read_input_tokens": ctx, "cache_creation_input_tokens": random.randint(500, 4000)}}})
        parent = aid
        ts += timedelta(minutes=random.randint(2, 30))
    out.append({"type": "ai-title", "aiTitle": title})
    return out


def main():
    db.migrate()
    with db.conn() as c:
        if c.execute("SELECT count(*) AS n FROM sessions").fetchone()["n"]:
            raise SystemExit("This database already has sessions; the demo only fills an empty one.")
        ids = {}
        for top, subs in FOLDERS.items():
            ids[top] = c.execute("INSERT INTO folders (name) VALUES (%s) RETURNING id", (top,)).fetchone()["id"]
            for sub in subs:
                ids[sub] = c.execute("INSERT INTO folders (name, parent_id) VALUES (%s, %s) RETURNING id",
                                     (sub, ids[top])).fetchone()["id"]
        src = c.execute("INSERT INTO sources (name, kind, token_hash, revoked_at) VALUES ('demo', 'upload', 'demo', now()) RETURNING *").fetchone()
        src = dict(src, kind="hook")
    for title, folder, model, account, machine, hours, turns in SESSIONS:
        sid = str(uuid.uuid4())
        remote = None if machine else f"cse_DEMO{uuid.uuid4().hex[:16].upper()}"
        res = ingest(src, {"agent": "claude_code", "session_id": sid, "account": account, "machine": machine or "",
                           "remote_session_id": remote, "cwd": "/home/dev/project",
                           "lines": lines_for(title, model, turns, NOW - timedelta(hours=hours), remote)})
        if folder:
            with db.conn() as c:
                c.execute("UPDATE sessions SET folder_id = %s WHERE id = %s", (ids[folder], res["session"]))
    def place(res, folder):
        if folder:
            with db.conn() as c:
                c.execute("UPDATE sessions SET folder_id = %s WHERE id = %s", (ids[folder], res["session"]))

    for title, folder, model, account, hours, turns in CODEX:
        tid = str(uuid.uuid4())
        place(ingest(src, {"agent": "codex", "session_id": tid, "account": account, "machine": "laptop",
                           "cwd": "/home/dev/project",
                           "lines": codex_lines(tid, title, model, turns, NOW - timedelta(hours=hours))}), folder)
    for title, folder, model, cost, hours, turns in OPENCODE:
        sid = "ses_demo" + uuid.uuid4().hex[:20]
        place(ingest(src, {"agent": "opencode", "session_id": sid, "account": "private", "machine": "workstation",
                           "cwd": "/home/dev/project",
                           "lines": opencode_lines(sid, title, model, cost, turns, NOW - timedelta(hours=hours))}), folder)
    with db.conn() as c:
        c.execute("UPDATE sessions SET deleted_at = now() WHERE title = %s", ("Clean up the mail rules",))
        acc = {(r["provider"], r["label"]): r["id"] for r in c.execute("SELECT id, provider, label FROM accounts").fetchall()}
        for key, five, week in ((("anthropic", "work"), 0.42, 0.67), (("anthropic", "private"), 0.08, 0.21),
                                (("openai", "work"), 0.12, 0.35)):
            for window, util, hrs in (("five_hour", five, 3), ("seven_day", week, 70)):
                c.execute("""INSERT INTO usage_snapshots (account_id, window_name, utilization, resets_at, source, observed_at)
                             VALUES (%s, %s, %s, %s, 'demo', now())""", (acc[key], window, util, NOW + timedelta(hours=hrs)))
    print(f"{len(SESSIONS) + len(CODEX) + len(OPENCODE)} demo sessions created.")


if __name__ == "__main__":
    try:
        main()
    finally:
        db.close_pool()
