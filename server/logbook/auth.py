"""Login: username + password, then TOTP (or a one-time recovery code). Session cookie."""
import base64
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone

import pyotp
import segno
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request, Response

from . import config
from .db import conn

COOKIE = "logbook_session"
BAD_LOGIN = "Wrong username or password."
_ph = PasswordHasher()
_DUMMY_HASH = _ph.hash(secrets.token_urlsafe(16))


def now() -> datetime:
    return datetime.now(timezone.utc)


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(config.SECRET_KEY.encode()).digest()))


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# ---------- Password ----------
def hash_password(pw: str) -> str:
    if len(pw) < config.MIN_PASSWORD:
        raise ValueError(f"The password needs at least {config.MIN_PASSWORD} characters.")
    if len(pw) > 200:
        raise ValueError("The password is too long.")
    return _ph.hash(pw)


def verify_password(pw_hash: str, pw: str) -> bool:
    try:
        return _ph.verify(pw_hash, pw)
    except (Argon2Error, InvalidHashError):
        return False


# ---------- TOTP ----------
def encrypt(s: str) -> str:
    return _fernet().encrypt(s.encode()).decode()


def decrypt(s: str) -> str:
    try:
        return _fernet().decrypt(s.encode()).decode()
    except InvalidToken:
        raise HTTPException(500, "TOTP secret unreadable (LOGBOOK_SECRET_KEY changed?).")


def totp_counter(secret: str, code: str, last_counter: int) -> int | None:
    """Check a code with one time step of tolerance. Each code is valid only once."""
    code = code.replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return None
    totp = pyotp.TOTP(secret)
    current = int(time.time()) // 30
    for counter in (current, current - 1, current + 1):
        if counter > last_counter and hmac.compare_digest(totp.generate_otp(counter), code):
            return counter
    return None


def enrollment(username: str, secret: str) -> dict:
    uri = pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=config.ISSUER)
    qr = segno.make(uri, error="m").svg_data_uri(scale=5, border=2)
    return {"secret": secret, "uri": uri, "qr": qr}


# ---------- Recovery codes ----------
def _normalize_code(code: str) -> str:
    return code.replace("-", "").replace(" ", "").lower()


def new_recovery_codes(c, user_id: int) -> list[str]:
    codes = [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(config.RECOVERY_CODES)]
    c.execute("DELETE FROM recovery_codes WHERE user_id = %s", (user_id,))
    for code in codes:
        c.execute(
            "INSERT INTO recovery_codes (user_id, code_hash) VALUES (%s, %s)", (user_id, sha256(_normalize_code(code)))
        )
    return codes


def use_recovery_code(c, user_id: int, code: str) -> bool:
    row = c.execute(
        "UPDATE recovery_codes SET used_at = now() WHERE user_id = %s AND code_hash = %s AND used_at IS NULL RETURNING id",
        (user_id, sha256(_normalize_code(code))),
    ).fetchone()
    return row is not None


# ---------- Web sessions ----------
def create_session(c, response: Response, user_id: int, kind: str) -> None:
    life = timedelta(hours=config.SESSION_HOURS) if kind == "full" else timedelta(minutes=config.PENDING_MINUTES)
    token = secrets.token_urlsafe(32)
    c.execute("DELETE FROM web_sessions WHERE expires_at < now()")
    c.execute(
        "INSERT INTO web_sessions (token_hash, user_id, kind, expires_at) VALUES (%s, %s, %s, %s)",
        (sha256(token), user_id, kind, now() + life),
    )
    response.set_cookie(
        COOKIE, token, max_age=int(life.total_seconds()), path="/",
        httponly=True, secure=config.COOKIE_SECURE, samesite="strict",
    )


def session_user(c, request: Request, kind: str):
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    return c.execute(
        """SELECT u.*, s.token_hash FROM web_sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = %s AND s.kind = %s AND s.expires_at > now()""",
        (sha256(token), kind),
    ).fetchone()


def require_user(request: Request) -> dict:
    """FastAPI dependency: fully logged-in user (password + second factor)."""
    with conn() as c:
        u = session_user(c, request, "full")
    if not u:
        raise HTTPException(401, "Not logged in.")
    return u


def public_user(u: dict) -> dict:
    return {"id": u["id"], "username": u["username"]}


# ---------- Failed attempts ----------
def register_failure(c, user_id: int) -> None:
    c.execute(
        """UPDATE users SET
             locked_until = CASE WHEN failed_logins + 1 >= %s THEN now() + make_interval(mins => %s) ELSE locked_until END,
             failed_logins = CASE WHEN failed_logins + 1 >= %s THEN 0 ELSE failed_logins + 1 END
           WHERE id = %s""",
        (config.MAX_FAILED, config.LOCK_MINUTES, config.MAX_FAILED, user_id),
    )


def check_lock(u: dict) -> None:
    if u["locked_until"] and u["locked_until"] > now():
        raise HTTPException(429, f"Too many failed attempts. Locked for {config.LOCK_MINUTES} minutes.")


# ---------- Flow ----------
def login_password(response: Response, username: str, password: str) -> dict:
    with conn() as c:
        u = c.execute("SELECT * FROM users WHERE username = %s", (username.strip().lower(),)).fetchone()
        if not u:
            verify_password(_DUMMY_HASH, password)  # same timing as for a known user
            raise HTTPException(401, BAD_LOGIN)
        check_lock(u)
        if not verify_password(u["password_hash"], password):
            register_failure(c, u["id"])
            c.commit()
            raise HTTPException(401, BAD_LOGIN)
        c.execute("DELETE FROM web_sessions WHERE user_id = %s AND kind = 'pending'", (u["id"],))
        create_session(c, response, u["id"], "pending")
        if u["totp_confirmed"]:
            return {"step": "totp"}
        secret = pyotp.random_base32()
        c.execute("UPDATE users SET totp_secret = %s WHERE id = %s", (encrypt(secret), u["id"]))
        return {"step": "enroll", **enrollment(u["username"], secret)}


def login_second_factor(request: Request, response: Response, code: str) -> dict:
    """Accept a TOTP code, or a recovery code once TOTP is set up."""
    with conn() as c:
        u = session_user(c, request, "pending")
        if not u or not u["totp_secret"]:
            raise HTTPException(401, "Login expired. Please start again.")
        check_lock(u)
        counter = totp_counter(decrypt(u["totp_secret"]), code, u["totp_last_counter"])
        used_recovery = False
        if counter is None and u["totp_confirmed"] and use_recovery_code(c, u["id"], code):
            used_recovery = True
        elif counter is None:
            register_failure(c, u["id"])
            c.commit()
            raise HTTPException(401, "Wrong code.")
        first_setup = not u["totp_confirmed"]
        c.execute(
            """UPDATE users SET totp_confirmed = true, totp_last_counter = GREATEST(totp_last_counter, %s),
                 failed_logins = 0, locked_until = NULL, last_login_at = now() WHERE id = %s""",
            (counter or 0, u["id"]),
        )
        c.execute("DELETE FROM web_sessions WHERE token_hash = %s", (u["token_hash"],))
        create_session(c, response, u["id"], "full")
        result = {"user": public_user(u), "hours": config.SESSION_HOURS}
        if first_setup:
            result["recovery_codes"] = new_recovery_codes(c, u["id"])
        if used_recovery:
            left = c.execute(
                "SELECT count(*) AS n FROM recovery_codes WHERE user_id = %s AND used_at IS NULL", (u["id"],)
            ).fetchone()["n"]
            result["recovery_codes_left"] = left
        return result


def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE)
    if token:
        with conn() as c:
            c.execute("DELETE FROM web_sessions WHERE token_hash = %s", (sha256(token),))
    response.delete_cookie(COOKIE, path="/", httponly=True, secure=config.COOKIE_SECURE, samesite="strict")
