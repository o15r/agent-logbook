"""Admin commands.

  python -m logbook.cli create-user <username>        (asks for the password)
  python -m logbook.cli reset-totp <username>
  python -m logbook.cli add-source <name> --kind hook [--account anthropic:work]
  python -m logbook.cli list-sources
  python -m logbook.cli revoke-source <id>
"""
import argparse
import getpass
import sys

from . import auth, config, db, sources


def _account(c, spec: str | None) -> int | None:
    if not spec:
        return None
    provider, _, label = spec.partition(":")
    if not provider or not label:
        sys.exit("--account must look like provider:label, e.g. anthropic:work")
    return c.execute(
        """INSERT INTO accounts (provider, label) VALUES (%s, %s)
           ON CONFLICT (provider, label) DO UPDATE SET label = EXCLUDED.label RETURNING id""",
        (provider, label),
    ).fetchone()["id"]


def main() -> None:
    ap = argparse.ArgumentParser(prog="logbook")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("create-user")
    p.add_argument("username")
    p = sub.add_parser("reset-totp")
    p.add_argument("username")
    p = sub.add_parser("add-source")
    p.add_argument("name")
    p.add_argument("--kind", default="hook", choices=["hook", "collector", "poller", "upload"])
    p.add_argument("--account", help="fixed account as provider:label (default: label sent by the source)")
    sub.add_parser("list-sources")
    p = sub.add_parser("revoke-source")
    p.add_argument("id", type=int)
    args = ap.parse_args()

    config.check()
    db.migrate()

    if args.cmd == "create-user":
        pw = getpass.getpass("Password: ")
        if pw != getpass.getpass("Repeat: "):
            sys.exit("Passwords differ.")
        try:
            pw_hash = auth.hash_password(pw)
        except ValueError as e:
            sys.exit(str(e))
        with db.conn() as c:
            c.execute(
                """INSERT INTO users (username, password_hash) VALUES (%s, %s)
                   ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash,
                     failed_logins = 0, locked_until = NULL""",
                (args.username.strip().lower(), pw_hash),
            )
        print("User saved. Log in in the browser to set up TOTP.")
    elif args.cmd == "reset-totp":
        with db.conn() as c:
            n = c.execute(
                """UPDATE users SET totp_secret = NULL, totp_confirmed = false, totp_last_counter = 0
                   WHERE username = %s""",
                (args.username.strip().lower(),),
            ).rowcount
            c.execute("DELETE FROM recovery_codes WHERE user_id IN (SELECT id FROM users WHERE username = %s)",
                      (args.username.strip().lower(),))
            c.execute("DELETE FROM web_sessions WHERE user_id IN (SELECT id FROM users WHERE username = %s)",
                      (args.username.strip().lower(),))
        print("TOTP reset; set it up again at the next login." if n else "No such user.")
    elif args.cmd == "add-source":
        with db.conn() as c:
            account_id = _account(c, args.account)
        sid, token = sources.create(args.name, args.kind, account_id)
        print(f"Source {sid} created. Upload token (shown only once):\n{token}")
    elif args.cmd == "list-sources":
        with db.conn() as c:
            rows = c.execute(
                """SELECT s.id, s.name, s.kind, a.provider || ':' || a.label AS account, s.last_seen_at,
                          s.last_machine, s.revoked_at FROM sources s LEFT JOIN accounts a ON a.id = s.account_id
                   ORDER BY s.id"""
            ).fetchall()
        for r in rows:
            state = "revoked" if r["revoked_at"] else "active"
            print(f"{r['id']:>3}  {r['name']:<30} {r['kind']:<9} {r['account'] or '-':<25} {state:<8} "
                  f"last seen {r['last_seen_at'] or '-'} {r['last_machine'] or ''}")
    elif args.cmd == "revoke-source":
        print("Revoked." if sources.revoke(args.id) else "No active source with this id.")


if __name__ == "__main__":
    try:
        main()
    finally:
        db.close_pool()
