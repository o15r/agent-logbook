"""Upload tokens for hooks, collectors, pollers and uploads."""
import secrets

from fastapi import HTTPException, Request

from .auth import sha256
from .db import conn

TOKEN_PREFIX = "alb_"


def create(name: str, kind: str, account_id: int | None = None) -> tuple[int, str]:
    """Create a source and return (id, token). The token is shown once and stored only as hash."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    with conn() as c:
        row = c.execute(
            "INSERT INTO sources (name, kind, account_id, token_hash) VALUES (%s, %s, %s, %s) RETURNING id",
            (name, kind, account_id, sha256(token)),
        ).fetchone()
    return row["id"], token


def revoke(source_id: int) -> bool:
    with conn() as c:
        row = c.execute(
            "UPDATE sources SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL RETURNING id", (source_id,)
        ).fetchone()
    return row is not None


def require_source(request: Request) -> dict:
    """FastAPI dependency: a valid, not revoked upload token."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Missing upload token.")
    with conn() as c:
        src = c.execute(
            "SELECT * FROM sources WHERE token_hash = %s AND revoked_at IS NULL", (sha256(auth[7:].strip()),)
        ).fetchone()
    if not src:
        raise HTTPException(401, "Invalid upload token.")
    return src
