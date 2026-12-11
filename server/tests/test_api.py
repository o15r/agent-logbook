import pyotp

from logbook import auth
from logbook.db import conn

from fixtures import first_batch, payload
from test_ingest import post

PASSWORD = "correct horse battery"


def login(client) -> dict:
    with conn() as c:
        c.execute("INSERT INTO users (username, password_hash) VALUES ('me', %s)", (auth.hash_password(PASSWORD),))
    r = client.post("/api/login", json={"username": "me", "password": PASSWORD})
    assert r.status_code == 200 and r.json()["step"] == "enroll"
    secret = r.json()["secret"]
    r = client.post("/api/login/code", json={"code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200, r.text
    return {"secret": secret, "recovery": r.json()["recovery_codes"]}


def test_api_requires_login(client):
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/api/search", params={"q": "x"}).status_code == 401


def test_login_flow(client):
    info = login(client)
    assert len(info["recovery"]) == 10
    assert client.get("/api/me").json()["username"] == "me"
    client.post("/api/logout")
    assert client.get("/api/me").status_code == 401
    # wrong password
    assert client.post("/api/login", json={"username": "me", "password": "nope nope nope"}).status_code == 401
    # second login: TOTP step, wrong code, then a recovery code works once
    assert client.post("/api/login", json={"username": "me", "password": PASSWORD}).json()["step"] == "totp"
    assert client.post("/api/login/code", json={"code": "000000"}).status_code == 401
    r = client.post("/api/login/code", json={"code": info["recovery"][0]})
    assert r.status_code == 200 and r.json()["recovery_codes_left"] == 9
    client.post("/api/logout")
    client.post("/api/login", json={"username": "me", "password": PASSWORD})
    assert client.post("/api/login/code", json={"code": info["recovery"][0]}).status_code == 401


def test_lockout(client):
    login(client)
    client.post("/api/logout")
    for _ in range(5):
        client.post("/api/login", json={"username": "me", "password": "wrong wrong wrong"})
    assert client.post("/api/login", json={"username": "me", "password": PASSWORD}).status_code == 429


def test_folders_and_moving(client, token):
    login(client)
    post(client, token, payload(first_batch()))
    sid = client.get("/api/sessions").json()["sessions"][0]["id"]
    top = client.post("/api/folders", json={"name": "Customers"}).json()
    sub = client.post("/api/folders", json={"name": "Acme", "parent_id": top["id"]}).json()
    assert client.get("/api/folders").json()["inbox_count"] == 1

    assert client.post("/api/sessions/move", json={"session_ids": [sid], "folder_id": sub["id"]}).json()["moved"] == 1
    assert len(client.get("/api/sessions", params={"folder": top["id"]}).json()["sessions"]) == 1
    assert len(client.get("/api/sessions", params={"folder": top["id"], "recursive": False}).json()["sessions"]) == 0
    assert len(client.get("/api/sessions", params={"folder": "inbox"}).json()["sessions"]) == 0

    # no cycles
    assert client.patch(f"/api/folders/{top['id']}", json={"parent_id": sub["id"]}).status_code == 422
    # deleting the parent removes the sub-folder; the session returns to the inbox
    assert client.delete(f"/api/folders/{top['id']}").status_code == 204
    assert len(client.get("/api/sessions", params={"folder": "inbox"}).json()["sessions"]) == 1


def test_manual_title_is_locked(client, token):
    login(client)
    post(client, token, payload(first_batch()))
    sid = client.get("/api/sessions").json()["sessions"][0]["id"]
    s = client.patch(f"/api/sessions/{sid}", json={"title": "Customers · Acme · Energy model"}).json()
    assert s["title_locked"] and s["titles"][0]["reason"] == "manual"
    # a new agent title does not overwrite it
    lines = [{"type": "ai-title", "aiTitle": "Something else", "sessionId": "x"}]
    post(client, token, payload(lines))
    assert client.get(f"/api/sessions/{sid}").json()["title"] == "Customers · Acme · Energy model"


def test_search(client, token):
    login(client)
    post(client, token, payload(first_batch()))
    hits = client.get("/api/search", params={"q": "Eimer"}).json()["hits"]
    assert len(hits) == 1 and hits[0]["role"] == "assistant" and "\ue000" in hits[0]["snippet"] and "<" not in hits[0]["snippet"]
    # whole words: "eimer" must not match "geheimer"
    assert all("geheimer" not in h["snippet"] for h in hits)
    # spelling variant via trigram similarity
    fuzzy = client.get("/api/search", params={"q": "Contosso"}).json()["hits"]
    assert any(h["match"] == "similar" for h in fuzzy)
    # jump to the hit
    sid, mid = hits[0]["session_id"], hits[0]["message_id"]
    msgs = client.get(f"/api/sessions/{sid}/messages", params={"around": mid, "limit": 2}).json()["messages"]
    assert mid in [m["id"] for m in msgs]


def test_messages_paging_and_ui(client, token):
    login(client)
    post(client, token, payload(first_batch()))
    sid = client.get("/api/sessions").json()["sessions"][0]["id"]
    msgs = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
    last = msgs[-1]["id"]
    before = client.get(f"/api/sessions/{sid}/messages", params={"before": last}).json()["messages"]
    assert [m["id"] for m in before] == [m["id"] for m in msgs[:-1]]
    r = client.get("/")
    assert r.status_code == 200 and "Agent" in r.text and "{{v}}" not in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert client.get("/static/app.js").status_code == 200


def test_trash_restore_and_purge(client, token):
    login(client)
    sid = post(client, token, payload(first_batch())).json()["session"]
    assert client.post("/api/sessions/trash", json={"session_ids": [sid]}).json() == {"trashed": 1}
    assert client.get("/api/sessions").json()["sessions"] == []
    assert [s["id"] for s in client.get("/api/sessions", params={"folder": "trash"}).json()["sessions"]] == [sid]
    assert client.get("/api/folders").json()["trash_count"] == 1
    assert client.get("/api/search", params={"q": "energy"}).json()["hits"] == []
    assert client.post("/api/sessions/restore", json={"session_ids": [sid]}).json() == {"restored": 1}
    assert len(client.get("/api/sessions").json()["sessions"]) == 1
    # purge only works from the trash, then the hook cannot bring the session back
    assert client.post("/api/sessions/purge", json={"session_ids": [sid]}).json() == {"purged": 0}
    client.post("/api/sessions/trash", json={"session_ids": [sid]})
    assert client.post("/api/sessions/purge", json={}).json() == {"purged": 1}
    assert client.get(f"/api/sessions/{sid}").status_code == 404
    assert post(client, token, payload(first_batch())).json()["ignored"] is True
    with conn() as c:
        assert c.execute("SELECT count(*) AS n FROM messages").fetchone()["n"] == 0
    assert client.get("/api/folders").json()["trash_count"] == 0
