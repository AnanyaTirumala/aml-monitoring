"""Logins. The name and role on every decision come from here, never from typing.

Users are kept in their own file (config.USERS_DB), not in the case database,
so copying a case database to another machine does not copy the logins.

  add_user  -> password stored only as a salted scrypt hash
  login     -> a random session token; only its hash is stored
  require   -> the user behind a token, if the session is valid and the role fits

workflow.py and watchlist.py call `require` themselves, so the role check and
the four-eyes rule hold even when the review page is bypassed. Anyone who can
edit the files on this computer can still change them: that needs the bank's
own sign-in system and server permissions.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass

from . import config

ROLES = ("investigator", "compliance")
MIN_PASSWORD = 12
MAX_FAILED, LOCK_SECONDS = 5, 15 * 60
IDLE_SECONDS, SESSION_SECONDS = 30 * 60, 12 * 3600

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, salt BLOB NOT NULL, password BLOB NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, failed INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, started REAL NOT NULL, last_seen REAL NOT NULL);
"""


class AuthError(ValueError):
    pass


@dataclass(frozen=True)
class User:
    username: str
    name: str
    role: str


def _connect() -> sqlite3.Connection:
    config.USERS_DB.parent.mkdir(parents=True, exist_ok=True)
    if not config.USERS_DB.exists():
        os.close(os.open(config.USERS_DB, os.O_CREAT | os.O_WRONLY, 0o600))     # readable by its owner only
    c = sqlite3.connect(config.USERS_DB, timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _password_fields(password: str) -> tuple[bytes, bytes]:
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"Use a password of at least {MIN_PASSWORD} characters.")
    salt = secrets.token_bytes(16)
    return salt, _hash(password, salt)


def add_user(username: str, name: str, role: str, password: str) -> None:
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9._-]{1,30}", username):
        raise AuthError("A username is 2 to 31 letters, digits, dots, dashes or underscores, starting with a letter.")
    if role not in ROLES:
        raise AuthError(f"Role must be one of: {', '.join(ROLES)}.")
    if not name.strip():
        raise AuthError("Enter the person's name.")
    salt, pw = _password_fields(password)
    c = _connect()
    try:
        c.execute("INSERT INTO users(username, name, role, salt, password) VALUES (?,?,?,?,?)",
                  (username, name.strip(), role, salt, pw))
    except sqlite3.IntegrityError:
        raise AuthError(f"User '{username}' already exists.") from None
    finally:
        c.close()


def _end_sessions(c, username: str) -> None:
    c.execute("DELETE FROM sessions WHERE username=?", (username,))


def set_password(username: str, password: str) -> None:
    salt, pw = _password_fields(password)
    c = _connect()
    if not c.execute("UPDATE users SET salt=?, password=?, failed=0, locked_until=0 WHERE username=?",
                     (salt, pw, username.lower())).rowcount:
        raise AuthError(f"No user '{username}'.")
    _end_sessions(c, username.lower())
    c.close()


def disable(username: str) -> None:
    c = _connect()
    if not c.execute("UPDATE users SET active=0 WHERE username=?", (username.lower(),)).rowcount:
        raise AuthError(f"No user '{username}'.")
    _end_sessions(c, username.lower())
    c.close()


def users() -> list[sqlite3.Row]:
    c = _connect()
    rows = c.execute("SELECT username, name, role, active FROM users ORDER BY username").fetchall()
    c.close()
    return rows


def login(username: str, password: str) -> str:
    """Return a session token. The same message is given for every failure."""
    wrong = AuthError("Wrong username or password, or the account is locked. After 5 wrong tries, wait 15 minutes.")
    username, now = username.strip().lower(), time.time()
    c = _connect()
    try:
        u = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        given = _hash(password, u["salt"] if u else b"no such user....")       # same work either way
        if u is None or not u["active"] or u["locked_until"] > now:
            raise wrong
        if not hmac.compare_digest(given, u["password"]):
            failed = u["failed"] + 1
            locked = failed >= MAX_FAILED
            c.execute("UPDATE users SET failed=?, locked_until=? WHERE username=?",
                      (0 if locked else failed, now + LOCK_SECONDS if locked else 0, username))
            raise wrong
        c.execute("UPDATE users SET failed=0, locked_until=0 WHERE username=?", (username,))
        c.execute("DELETE FROM sessions WHERE last_seen<? OR started<?", (now - IDLE_SECONDS, now - SESSION_SECONDS))
        token = secrets.token_urlsafe(32)
        c.execute("INSERT INTO sessions VALUES (?,?,?,?)", (_token_hash(token), username, now, now))
        return token
    finally:
        c.close()


def require(token: str | None, role: str | None = None) -> User:
    """The signed-in user, or AuthError. Checked again on every decision."""
    now = time.time()
    c = _connect()
    try:
        s = c.execute("SELECT s.started, s.last_seen, u.* FROM sessions s JOIN users u USING(username) "
                      "WHERE s.token_hash=?", (_token_hash(token or ""),)).fetchone()
        if (s is None or not s["active"] or now - s["last_seen"] > IDLE_SECONDS
                or now - s["started"] > SESSION_SECONDS):
            raise AuthError("Sign in first. Sessions end after 30 minutes without activity.")
        if role and s["role"] != role:
            raise AuthError(f"This needs the role '{role}'. You are signed in as '{s['role']}'.")
        c.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now, _token_hash(token)))
        return User(s["username"], s["name"], s["role"])
    finally:
        c.close()


def logout(token: str) -> None:
    c = _connect()
    c.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))
    c.close()
