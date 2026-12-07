"""Checks EXTRA_USERS bootstrap: creation, skip-on-short-password, and idempotence.

    python tests/extra_users_test.py
"""
from __future__ import annotations

import io
import logging
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = tempfile.mkdtemp(prefix="dos-extra-users-")
os.environ.update(
    DATA_DIR=DATA,
    ADMIN_USERNAME="demoadmin",
    ADMIN_PASSWORD="demo-pass-1234",
    EXTRA_USERS="safety, tiny, bad name, nopw, site.user",
    USER_PASSWORD_SAFETY="safety-pass-1234",
    USER_PASSWORD_TINY="1234567",  # 7 chars, below MIN_PASSWORD
    USER_PASSWORD_SITE_USER="site-user-pass",
    # USER_PASSWORD_NOPW intentionally unset
    # USER_PASSWORD_BAD_NAME not used: the name is invalid
)

import auth  # noqa: E402
import config  # noqa: E402

PASSWORDS = ("safety-pass-1234", "1234567", "demo-pass-1234", "site-user-pass")


def check(cond: bool, label: str) -> None:
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        raise SystemExit(1)


def names() -> set[str]:
    return {u["name"] for u in auth.list_users()}


def rec(name: str) -> dict:
    return auth._load()[name]


def main() -> int:
    check(config.extra_user_password_var("safety") == "USER_PASSWORD_SAFETY", "env var name for safety")
    check(config.extra_user_password_var("site.user") == "USER_PASSWORD_SITE_USER", "'.' in name becomes '_'")
    check(config.extra_user_password_var("foo-bar") == "USER_PASSWORD_FOO_BAR", "'-' in name becomes '_'")
    check(config.EXTRA_USERS == ["safety", "tiny", "bad name", "nopw", "site.user"], "EXTRA_USERS parsed and lowercased")

    log_buf = io.StringIO()
    handler = logging.StreamHandler(log_buf)
    handler.setLevel(logging.DEBUG)
    log = logging.getLogger("auth")
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)

    auth.bootstrap_admin()
    auth.bootstrap_extra_users()

    users = names()
    check("demoadmin" in users, "admin was created first")
    check(auth._load()["demoadmin"]["role"] == "admin", "admin role is admin")
    check("safety" in users, "safety was created")
    safety = rec("safety")
    check(safety["role"] == "user", "safety role is user")
    check(safety["must_change"] is False, "safety must_change is False")
    check(auth._check_password(safety, "safety-pass-1234"), "safety password works")
    check("site.user" in users, "site.user was created from USER_PASSWORD_SITE_USER")
    check("tiny" not in users, "short password is skipped")
    check("nopw" not in users, "missing password is skipped")
    check("bad name" not in users, "invalid username is skipped")

    logs = log_buf.getvalue()
    check("USER_PASSWORD_NOPW" in logs and "missing" in logs, "missing password is logged by env var name")
    check("tiny" in logs and "shorter" in logs, "short password is logged as an error")
    check("invalid username" in logs, "invalid username is logged as an error")
    check(all(pw not in logs for pw in PASSWORDS), "passwords are never logged")

    hash_before = rec("safety")["hash"]
    created_before = rec("safety")["created"]
    epoch_before = rec("safety")["epoch"]
    auth.bootstrap_extra_users()
    auth.bootstrap_admin()
    check(names() == users, "idempotent: user set is unchanged")
    check(rec("safety")["hash"] == hash_before, "idempotent: existing password hash is left alone")
    check(rec("safety")["created"] == created_before, "idempotent: created timestamp is left alone")
    check(rec("safety")["epoch"] == epoch_before, "idempotent: session epoch is left alone")

    # Admin must still be created even when extra users already exist (old code returned early).
    with auth._lock:
        users_copy = auth._copy()
        del users_copy["demoadmin"]
        auth._save(users_copy)
    check("demoadmin" not in names(), "admin removed for the exist-already test")
    check("safety" in names(), "safety is still present")
    auth.bootstrap_admin()
    check("demoadmin" in names(), "admin is created even when other users already exist")
    check(auth._load()["demoadmin"]["role"] == "admin", "recreated admin still has admin role")
    check("safety" in names() and rec("safety")["hash"] == hash_before, "existing extra user is left alone while admin is created")

    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
