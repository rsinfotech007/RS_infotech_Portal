"""Lock-out recovery, run over SSH inside the app's virtualenv:

    python scripts/reset_admin_password.py USERNAME [--disable-two-step]

Prints a one-time temporary password; the person must choose a new one at the next login.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def reset(username, disable_two_step=False):
    from sqlalchemy import select

    from portal import db, load_env, security, services
    from portal.models import User
    load_env()
    if not db.engine:
        db.init_db(os.environ["DATABASE_URL"])
    u = db.Session.scalar(select(User).where(User.username == username.strip().lower()))
    if not u:
        return None
    pw = security.temp_password()
    u.password_hash = security.hash_password(pw)
    u.must_change_password = True
    u.disabled = False
    u.session_version += 1
    u.failed_count = 0
    if disable_two_step:
        u.totp_secret, u.totp_confirmed = None, False
    services.clear_failures(u.username)
    db.Session.commit()
    services.audit("recovery_script", "temporary password made" + (", two-step code switched off" if disable_two_step else ""), actor=u.username)
    return pw


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 1:
        sys.exit(__doc__)
    pw = reset(args[0], "--disable-two-step" in sys.argv)
    if pw is None:
        sys.exit("No such user.")
    print(f"Temporary password for {args[0]}: {pw}\nIt works once to log in; a new password must be chosen right away.")
