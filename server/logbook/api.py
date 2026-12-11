"""JSON API for the web UI (requires login)."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .auth import require_user
from .db import conn

router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])

SESSION_FIELDS = """
    s.id, s.agent, s.external_id, s.origin, s.machine, s.cwd, s.git_branch, s.title, s.agent_title, s.title_locked,
    s.summary, s.models, s.started_at, s.last_activity_at, s.status, s.input_tokens, s.output_tokens,
    s.cache_read_tokens, s.cache_creation_tokens, s.context_tokens, s.context_window, s.cost_usd,
    s.message_count, s.folder_id, s.resume_url, s.resume_command, s.remote_id, s.app_session_id, s.deleted_at,
    a.provider AS account_provider, a.label AS account_label
"""


# ---------- Folders ----------
class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    parent_id: int | None = None
    position: int = 0


class FolderPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    parent_id: int | None = None
    move_to_root: bool = False
    position: int | None = None


@router.get("/folders")
def list_folders():
    with conn() as c:
        rows = c.execute(
            """SELECT f.id, f.parent_id, f.name, f.position,
                      (SELECT count(*) FROM sessions s WHERE s.folder_id = f.id AND s.deleted_at IS NULL) AS session_count
               FROM folders f ORDER BY f.position, lower(f.name)"""
        ).fetchall()
        inbox = c.execute("SELECT count(*) AS n FROM sessions WHERE folder_id IS NULL AND deleted_at IS NULL").fetchone()["n"]
        trash = c.execute("SELECT count(*) AS n FROM sessions WHERE deleted_at IS NOT NULL AND NOT purged").fetchone()["n"]
    return {"folders": rows, "inbox_count": inbox, "trash_count": trash}


def _check_parent(c, folder_id: int | None, parent_id: int | None) -> None:
    if parent_id is None:
        return
    if not c.execute("SELECT 1 FROM folders WHERE id = %s", (parent_id,)).fetchone():
        raise HTTPException(404, "Parent folder not found.")
    if folder_id is not None:
        # no cycles: the new parent must not be the folder itself or one of its descendants
        cycle = c.execute(
            """WITH RECURSIVE sub AS (SELECT id FROM folders WHERE id = %s
                 UNION ALL SELECT f.id FROM folders f JOIN sub ON f.parent_id = sub.id)
               SELECT 1 FROM sub WHERE id = %s""",
            (folder_id, parent_id),
        ).fetchone()
        if cycle:
            raise HTTPException(422, "A folder cannot be moved into itself.")


@router.post("/folders", status_code=201)
def create_folder(body: FolderIn):
    with conn() as c:
        _check_parent(c, None, body.parent_id)
        return c.execute(
            "INSERT INTO folders (name, parent_id, position) VALUES (%s, %s, %s) RETURNING id, name, parent_id, position",
            (body.name.strip(), body.parent_id, body.position),
        ).fetchone()


@router.patch("/folders/{folder_id}")
def update_folder(folder_id: int, body: FolderPatch):
    with conn() as c:
        if not c.execute("SELECT 1 FROM folders WHERE id = %s", (folder_id,)).fetchone():
            raise HTTPException(404, "Folder not found.")
        if body.name is not None:
            c.execute("UPDATE folders SET name = %s WHERE id = %s", (body.name.strip(), folder_id))
        if body.move_to_root:
            c.execute("UPDATE folders SET parent_id = NULL WHERE id = %s", (folder_id,))
        elif body.parent_id is not None:
            _check_parent(c, folder_id, body.parent_id)
            c.execute("UPDATE folders SET parent_id = %s WHERE id = %s", (body.parent_id, folder_id))
        if body.position is not None:
            c.execute("UPDATE folders SET position = %s WHERE id = %s", (body.position, folder_id))
        return c.execute("SELECT id, name, parent_id, position FROM folders WHERE id = %s", (folder_id,)).fetchone()


@router.delete("/folders/{folder_id}", status_code=204)
def delete_folder(folder_id: int):
    """Deletes the folder and its sub-folders. Their sessions go back to the inbox."""
    with conn() as c:
        if not c.execute("DELETE FROM folders WHERE id = %s RETURNING id", (folder_id,)).fetchone():
            raise HTTPException(404, "Folder not found.")


# ---------- Sessions ----------
class SessionPatch(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    unlock_title: bool = False
    folder_id: int | None = None
    to_inbox: bool = False


class MoveIn(BaseModel):
    session_ids: list[int] = Field(min_length=1, max_length=1000)
    folder_id: int | None = None   # None = inbox


@router.get("/sessions")
def list_sessions(
    folder: str = Query("all", description="all | inbox | trash | <folder id>"),
    recursive: bool = True,
    agent: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    where, params = [], []
    if folder == "trash":
        where.append("s.deleted_at IS NOT NULL AND NOT s.purged")
    else:
        where.append("s.deleted_at IS NULL")
    if folder == "inbox":
        where.append("s.folder_id IS NULL")
    elif folder not in ("all", "trash"):
        if not folder.isdigit():
            raise HTTPException(422, "folder must be all, inbox or a folder id.")
        if recursive:
            where.append(
                """s.folder_id IN (WITH RECURSIVE sub AS (SELECT id FROM folders WHERE id = %s
                     UNION ALL SELECT f.id FROM folders f JOIN sub ON f.parent_id = sub.id) SELECT id FROM sub)"""
            )
        else:
            where.append("s.folder_id = %s")
        params.append(int(folder))
    if agent:
        where.append("s.agent = %s")
        params.append(agent)
    sql = f"""SELECT {SESSION_FIELDS} FROM sessions s LEFT JOIN accounts a ON a.id = s.account_id
              {'WHERE ' + ' AND '.join(where) if where else ''}
              ORDER BY s.last_activity_at DESC NULLS LAST, s.id DESC LIMIT %s OFFSET %s"""
    with conn() as c:
        return {"sessions": c.execute(sql, (*params, limit, offset)).fetchall()}


@router.get("/sessions/{session_id}")
def get_session(session_id: int):
    with conn() as c:
        s = c.execute(
            f"""SELECT {SESSION_FIELDS} FROM sessions s LEFT JOIN accounts a ON a.id = s.account_id
                WHERE s.id = %s AND NOT s.purged""",
            (session_id,),
        ).fetchone()
        if not s:
            raise HTTPException(404, "Session not found.")
        s["titles"] = c.execute(
            "SELECT title, reason, created_at FROM titles WHERE session_id = %s ORDER BY id DESC LIMIT 20", (session_id,)
        ).fetchall()
        s["segments"] = c.execute(
            "SELECT id, from_message_id, to_message_id, title, folder_id FROM segments WHERE session_id = %s ORDER BY id",
            (session_id,),
        ).fetchall()
    return s


@router.get("/sessions/{session_id}/messages")
def get_messages(
    session_id: int,
    around: int | None = Query(None, description="message id to center on (search hit)"),
    after: int | None = None,
    before: int | None = None,
    limit: int = Query(100, ge=1, le=500),
):
    with conn() as c:
        if not c.execute("SELECT 1 FROM sessions WHERE id = %s AND NOT purged", (session_id,)).fetchone():
            raise HTTPException(404, "Session not found.")
        cols = "id, external_id, role, ts, model, text, tool_names, sidechain"
        if around is not None:
            half = limit // 2
            before = c.execute(
                f"""SELECT {cols} FROM messages WHERE session_id = %s
                      AND (ts, id) < (SELECT ts, id FROM messages WHERE id = %s)
                    ORDER BY ts DESC, id DESC LIMIT %s""",
                (session_id, around, half),
            ).fetchall()
            rest = c.execute(
                f"""SELECT {cols} FROM messages WHERE session_id = %s
                      AND (ts, id) >= (SELECT ts, id FROM messages WHERE id = %s)
                    ORDER BY ts, id LIMIT %s""",
                (session_id, around, limit - half),
            ).fetchall()
            return {"messages": list(reversed(before)) + rest}
        if before is not None:
            rows = c.execute(
                f"""SELECT {cols} FROM messages WHERE session_id = %s
                      AND (ts, id) < (SELECT ts, id FROM messages WHERE id = %s)
                    ORDER BY ts DESC, id DESC LIMIT %s""",
                (session_id, before, limit),
            ).fetchall()
            return {"messages": list(reversed(rows))}
        if after is not None:
            rows = c.execute(
                f"""SELECT {cols} FROM messages WHERE session_id = %s
                      AND (ts, id) > (SELECT ts, id FROM messages WHERE id = %s)
                    ORDER BY ts, id LIMIT %s""",
                (session_id, after, limit),
            ).fetchall()
        else:
            rows = c.execute(
                f"SELECT {cols} FROM messages WHERE session_id = %s ORDER BY ts, id LIMIT %s", (session_id, limit)
            ).fetchall()
    return {"messages": rows}


@router.patch("/sessions/{session_id}")
def update_session(session_id: int, body: SessionPatch):
    with conn() as c:
        s = c.execute("SELECT id, title FROM sessions WHERE id = %s", (session_id,)).fetchone()
        if not s:
            raise HTTPException(404, "Session not found.")
        if body.title is not None and body.title.strip() and body.title.strip() != s["title"]:
            c.execute("UPDATE sessions SET title = %s, title_locked = true WHERE id = %s", (body.title.strip(), session_id))
            c.execute("INSERT INTO titles (session_id, title, reason) VALUES (%s, %s, 'manual')",
                      (session_id, body.title.strip()))
        if body.unlock_title:
            c.execute("UPDATE sessions SET title_locked = false WHERE id = %s", (session_id,))
        if body.to_inbox:
            c.execute("UPDATE sessions SET folder_id = NULL WHERE id = %s", (session_id,))
        elif body.folder_id is not None:
            if not c.execute("SELECT 1 FROM folders WHERE id = %s", (body.folder_id,)).fetchone():
                raise HTTPException(404, "Folder not found.")
            c.execute("UPDATE sessions SET folder_id = %s WHERE id = %s", (body.folder_id, session_id))
    return get_session(session_id)


@router.post("/sessions/move")
def move_sessions(body: MoveIn):
    with conn() as c:
        if body.folder_id is not None and not c.execute(
            "SELECT 1 FROM folders WHERE id = %s", (body.folder_id,)
        ).fetchone():
            raise HTTPException(404, "Folder not found.")
        n = c.execute(
            # moving a session out of the trash restores it
            "UPDATE sessions SET folder_id = %s, deleted_at = NULL WHERE id = ANY(%s) AND NOT purged",
            (body.folder_id, body.session_ids),
        ).rowcount
    return {"moved": n}


class IdsIn(BaseModel):
    session_ids: list[int] = Field(min_length=1, max_length=1000)


@router.post("/sessions/trash")
def trash_sessions(body: IdsIn):
    with conn() as c:
        n = c.execute("UPDATE sessions SET deleted_at = now() WHERE id = ANY(%s) AND deleted_at IS NULL",
                      (body.session_ids,)).rowcount
    return {"trashed": n}


@router.post("/sessions/restore")
def restore_sessions(body: IdsIn):
    with conn() as c:
        n = c.execute("UPDATE sessions SET deleted_at = NULL WHERE id = ANY(%s) AND NOT purged",
                      (body.session_ids,)).rowcount
    return {"restored": n}


class PurgeIn(BaseModel):
    session_ids: list[int] | None = Field(default=None, max_length=1000)   # None = empty the whole trash


@router.post("/sessions/purge")
def purge_sessions(body: PurgeIn):
    """Delete the content of sessions in the trash for good. A stub (agent + id) stays, so that the hook
    does not upload the session again when its transcript grows."""
    with conn() as c:
        if body.session_ids is None:
            ids = [r["id"] for r in c.execute(
                "SELECT id FROM sessions WHERE deleted_at IS NOT NULL AND NOT purged").fetchall()]
        else:
            ids = [r["id"] for r in c.execute(
                "SELECT id FROM sessions WHERE id = ANY(%s) AND deleted_at IS NOT NULL AND NOT purged",
                (body.session_ids,)).fetchall()]
        if ids:
            for table in ("messages", "events", "responses", "segments", "titles"):
                c.execute(f"DELETE FROM {table} WHERE session_id = ANY(%s)", (ids,))
            c.execute(
                """UPDATE sessions SET purged = true, title = '', agent_title = '', summary = '', cwd = '',
                     git_branch = '', models = '{}', message_count = 0, input_tokens = 0, output_tokens = 0,
                     cache_read_tokens = 0, cache_creation_tokens = 0, context_tokens = 0, resume_command = '',
                     resume_url = '', folder_id = NULL
                   WHERE id = ANY(%s)""",
                (ids,),
            )
    return {"purged": len(ids)}


# ---------- Search ----------
TSQUERY = ("websearch_to_tsquery('simple', %(q)s) || websearch_to_tsquery('german', %(q)s)"
           " || websearch_to_tsquery('english', %(q)s)")


@router.get("/search")
def search(
    q: str = Query(min_length=1, max_length=300),
    folder: int | None = None,
    agent: str | None = None,
    limit: int = Query(50, ge=1, le=200),
):
    """Full-text search over messages; adds fuzzy (trigram) hits for spelling variants.

    Snippets are plain text; matches are wrapped in U+E000 … U+E001 (the UI escapes and highlights them).
    """
    filters, params = " AND s.deleted_at IS NULL", {"q": q.strip(), "limit": limit, "folder": folder, "agent": agent}
    if folder is not None:
        filters += """ AND s.folder_id IN (WITH RECURSIVE sub AS (SELECT id FROM folders WHERE id = %(folder)s
                         UNION ALL SELECT f.id FROM folders f JOIN sub ON f.parent_id = sub.id) SELECT id FROM sub)"""
    if agent:
        filters += " AND s.agent = %(agent)s"
    hit_cols = """m.id AS message_id, m.role, m.ts, s.id AS session_id, s.title, s.agent, s.folder_id,
                  a.label AS account_label"""
    with conn() as c:
        hits = c.execute(
            f"""WITH query AS (SELECT {TSQUERY} AS tq)
                SELECT {hit_cols}, 'fulltext' AS match,
                       ts_rank(m.tsv, query.tq) AS score,
                       ts_headline('simple', m.text, query.tq,
                         'StartSel="\ue000", StopSel="\ue001", MaxWords=40, MinWords=15, MaxFragments=2, FragmentDelimiter=" … "') AS snippet
                FROM messages m CROSS JOIN query
                JOIN sessions s ON s.id = m.session_id LEFT JOIN accounts a ON a.id = s.account_id
                WHERE m.tsv @@ query.tq {filters}
                ORDER BY score DESC, m.ts DESC LIMIT %(limit)s""",
            params,
        ).fetchall()
        # fuzzy only for a single word (spelling variants, speech-to-text errors)
        if len(hits) < limit and len(q.strip()) >= 4 and len(q.split()) == 1:
            seen = [h["message_id"] for h in hits] or [0]
            params["seen"] = seen
            params["limit"] = limit - len(hits)
            # strict = compare with whole words, so "Eimer" does not match "geheimer"
            c.execute("SET LOCAL pg_trgm.strict_word_similarity_threshold = 0.45")
            fuzzy = c.execute(
                f"""SELECT {hit_cols}, 'similar' AS match, strict_word_similarity(%(q)s, m.text) AS score,
                           left(m.text, 300) AS snippet
                    FROM messages m JOIN sessions s ON s.id = m.session_id LEFT JOIN accounts a ON a.id = s.account_id
                    WHERE %(q)s <<%% m.text AND m.id <> ALL(%(seen)s) {filters}
                    ORDER BY score DESC, m.ts DESC LIMIT %(limit)s""",
                params,
            ).fetchall()
            hits += fuzzy
    return {"query": q, "hits": hits}


# ---------- Usage ----------
@router.get("/usage")
def usage():
    with conn() as c:
        rows = c.execute(
            """SELECT DISTINCT ON (u.account_id, u.window_name)
                      a.provider, a.label, u.window_name, u.utilization, u.amount, u.resets_at, u.status,
                      u.observed_at, u.source
               FROM usage_snapshots u JOIN accounts a ON a.id = u.account_id
               ORDER BY u.account_id, u.window_name, u.observed_at DESC"""
        ).fetchall()
        # Agents that report a price per session (OpenCode): sums over the last day, week and month
        costs = c.execute(
            """SELECT a.provider, a.label, s.agent,
                      COALESCE(sum(s.cost_usd) FILTER (WHERE s.last_activity_at > now() - interval '1 day'), 0) AS day,
                      COALESCE(sum(s.cost_usd) FILTER (WHERE s.last_activity_at > now() - interval '7 days'), 0) AS week,
                      COALESCE(sum(s.cost_usd) FILTER (WHERE s.last_activity_at > now() - interval '30 days'), 0) AS month,
                      count(*) FILTER (WHERE s.last_activity_at > now() - interval '30 days') AS sessions
               FROM sessions s JOIN accounts a ON a.id = s.account_id
               WHERE s.agent = 'opencode' AND s.cost_usd > 0 AND NOT s.purged
               GROUP BY a.provider, a.label, s.agent ORDER BY a.label"""
        ).fetchall()
    return {"usage": rows, "costs": costs}


@router.get("/accounts")
def accounts():
    with conn() as c:
        return {"accounts": c.execute("SELECT id, provider, label, plan FROM accounts ORDER BY provider, label").fetchall()}
