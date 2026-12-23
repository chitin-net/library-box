"""Self-enroll identity, sessions, recovery codes, operator reset (P4 / I8)."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import re
import secrets
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from typing import Optional, Sequence

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerifyMismatchError

from librarybox.i18n import DEFAULT_LANGUAGE, normalize_language

_USERNAME = re.compile(r"^[a-zA-Z0-9_]{3,32}$")
SESSION_TTL_S = 30 * 24 * 3600
COOKIE = "lb_session"
OPERATOR_MODES = {"first_user", "provisioned"}
_ph = PasswordHasher()


class AuthError(ValueError):
    pass


@dataclass(frozen=True)
class User:
    id: str
    username: str
    is_operator: bool
    language: str = DEFAULT_LANGUAGE


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    recovery_hash TEXT NOT NULL,
    is_operator INTEGER NOT NULL DEFAULT 0,
    language TEXT NOT NULL DEFAULT 'en',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
"""


def _token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_recovery_code() -> str:
    raw = secrets.token_hex(8)
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def normalize_username(name: str) -> str:
    return (name or "").strip().lower()


def normalize_recovery(code: str) -> str:
    return re.sub(r"[^0-9a-fA-F]", "", code or "").lower()


class IdentityStore:
    def __init__(self, path: str, operator_mode: str = "first_user"):
        if operator_mode not in OPERATOR_MODES:
            raise ValueError(
                f"operator_mode must be one of {sorted(OPERATOR_MODES)}, got {operator_mode!r}"
            )
        self.operator_mode = operator_mode
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(users)")}
        if "language" not in cols:
            self.db.execute(
                "ALTER TABLE users ADD COLUMN language TEXT NOT NULL DEFAULT 'en'"
            )
        self.db.commit()

    def _user(self, row) -> User:
        keys = row.keys()
        lang = row["language"] if "language" in keys else DEFAULT_LANGUAGE
        return User(
            id=row["id"], username=row["username"],
            is_operator=bool(row["is_operator"]),
            language=normalize_language(lang),
        )

    def enroll(self, username: str, password: str) -> tuple[User, str]:
        uname = normalize_username(username)
        if not _USERNAME.match(uname):
            raise AuthError("username must be 3–32 letters, digits, or underscore")
        if not password or len(password) < 8:
            raise AuthError("password must be at least 8 characters")
        recovery = new_recovery_code()
        user_id = secrets.token_hex(8)
        with self._lock:
            if self.operator_mode == "provisioned":
                is_op = 0
            else:
                n = self.db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                is_op = 1 if n == 0 else 0
            try:
                self.db.execute(
                    """INSERT INTO users
                       (id,username,password_hash,recovery_hash,is_operator,language,created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (user_id, uname, _ph.hash(password),
                     _ph.hash(normalize_recovery(recovery)), is_op,
                     DEFAULT_LANGUAGE, time.time()),
                )
                self.db.commit()
            except sqlite3.IntegrityError as e:
                raise AuthError("username already taken") from e
        return User(id=user_id, username=uname, is_operator=bool(is_op),
                    language=DEFAULT_LANGUAGE), recovery

    def login(self, username: str, password: str) -> User:
        uname = normalize_username(username)
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM users WHERE username=?", (uname,)
            ).fetchone()
        if row is None:
            raise AuthError("invalid username or password")
        try:
            _ph.verify(row["password_hash"], password)
        except (VerifyMismatchError, InvalidHash) as e:
            raise AuthError("invalid username or password") from e
        return self._user(row)

    def recover(self, username: str, recovery_code: str, new_password: str) -> User:
        if not new_password or len(new_password) < 8:
            raise AuthError("password must be at least 8 characters")
        uname = normalize_username(username)
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM users WHERE username=?", (uname,)
            ).fetchone()
        if row is None:
            raise AuthError("invalid recovery")
        try:
            _ph.verify(row["recovery_hash"], normalize_recovery(recovery_code))
        except (VerifyMismatchError, InvalidHash) as e:
            raise AuthError("invalid recovery") from e
        with self._lock:
            self.db.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (_ph.hash(new_password), row["id"]),
            )
            self.db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            self.db.commit()
        return self._user(row)

    def operator_reset(self, operator: User, username: str, new_password: str) -> User:
        if not operator.is_operator:
            raise AuthError("operator only")
        if not new_password or len(new_password) < 8:
            raise AuthError("password must be at least 8 characters")
        uname = normalize_username(username)
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM users WHERE username=?", (uname,)
            ).fetchone()
            if row is None:
                raise AuthError("no such user")
            self.db.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (_ph.hash(new_password), row["id"]),
            )
            self.db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            self.db.commit()
        return self._user(row)

    def provision_operator(self, username: str, password: str) -> tuple[User, str]:
        """Deployment-time path: create an operator account directly, regardless
        of operator_mode. Used by the physical-console CLI at install time."""
        uname = normalize_username(username)
        if not _USERNAME.match(uname):
            raise AuthError("username must be 3–32 letters, digits, or underscore")
        if not password or len(password) < 8:
            raise AuthError("password must be at least 8 characters")
        recovery = new_recovery_code()
        user_id = secrets.token_hex(8)
        with self._lock:
            try:
                self.db.execute(
                    """INSERT INTO users
                       (id,username,password_hash,recovery_hash,is_operator,language,created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (user_id, uname, _ph.hash(password),
                     _ph.hash(normalize_recovery(recovery)), 1,
                     DEFAULT_LANGUAGE, time.time()),
                )
                self.db.commit()
            except sqlite3.IntegrityError as e:
                raise AuthError("username already taken") from e
        return User(id=user_id, username=uname, is_operator=True,
                    language=DEFAULT_LANGUAGE), recovery

    def console_reset_operator_password(self, username: str, new_password: str) -> User:
        """Physical-console authority: reset an existing operator's password
        without needing another operator's login. Refuses non-operators."""
        if not new_password or len(new_password) < 8:
            raise AuthError("password must be at least 8 characters")
        uname = normalize_username(username)
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM users WHERE username=?", (uname,)
            ).fetchone()
            if row is None:
                raise AuthError("no such user")
            if not bool(row["is_operator"]):
                raise AuthError("target user is not an operator")
            self.db.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (_ph.hash(new_password), row["id"]),
            )
            self.db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            self.db.commit()
        return self._user(row)

    def reissue_operator_recovery(self, username: str) -> str:
        """Generate + store a new recovery code for an existing operator, and
        invalidate their sessions. Returns the new code once."""
        uname = normalize_username(username)
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM users WHERE username=?", (uname,)
            ).fetchone()
            if row is None:
                raise AuthError("no such user")
            if not bool(row["is_operator"]):
                raise AuthError("operator only")
            recovery = new_recovery_code()
            self.db.execute(
                "UPDATE users SET recovery_hash=? WHERE id=?",
                (_ph.hash(normalize_recovery(recovery)), row["id"]),
            )
            self.db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
            self.db.commit()
        return recovery

    def set_language(self, user_id: str, language: str) -> User:
        lang = normalize_language(language)
        with self._lock:
            self.db.execute("UPDATE users SET language=? WHERE id=?", (lang, user_id))
            self.db.commit()
            row = self.db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise AuthError("no such user")
        return self._user(row)

    def create_session(self, user: User) -> str:
        raw = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self.db.execute(
                "INSERT INTO sessions (token_hash,user_id,created_at,expires_at) VALUES (?,?,?,?)",
                (_token_hash(raw), user.id, now, now + SESSION_TTL_S),
            )
            self.db.commit()
        return raw

    def user_from_session(self, raw: Optional[str]) -> Optional[User]:
        if not raw:
            return None
        now = time.time()
        with self._lock:
            row = self.db.execute(
                """SELECT u.id, u.username, u.is_operator, u.language, s.expires_at
                   FROM sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.token_hash=?""",
                (_token_hash(raw),),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] < now:
                self.db.execute(
                    "DELETE FROM sessions WHERE token_hash=?", (_token_hash(raw),)
                )
                self.db.commit()
                return None
        return self._user(row)

    def drop_session(self, raw: Optional[str]) -> None:
        if not raw:
            return
        with self._lock:
            self.db.execute(
                "DELETE FROM sessions WHERE token_hash=?", (_token_hash(raw),)
            )
            self.db.commit()

    def get(self, user_id: str) -> Optional[User]:
        with self._lock:
            row = self.db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            return None
        return self._user(row)


def generate_password() -> str:
    """A generated password for --gen-password: readable but strong enough."""
    return secrets.token_urlsafe(12)


# --- Offline console CLI ---------------------------------------------------
#
# Physical access to this box is root on this box; the physical-console
# recovery path (`reset-operator`) is the deliberate recovery-of-last-resort
# for a clinic operator who has lost both their password and recovery code.
# It requires shell access on the box itself, which is the intended
# physical-security boundary — see docs/operator-recovery.md.

def _cmd_provision_operator(args: argparse.Namespace) -> int:
    store = IdentityStore(args.db)
    generated = None
    password = args.password
    if args.gen_password:
        password = generate_password()
        generated = password
    elif not password:
        password = getpass.getpass("New operator password: ")
    try:
        user, recovery = store.provision_operator(args.username, password)
    except AuthError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"username: {user.username}")
    print(f"recovery_code (shown once): {recovery}")
    if generated:
        print(f"password (generated): {generated}")
    return 0


def _cmd_reset_operator(args: argparse.Namespace) -> int:
    store = IdentityStore(args.db)
    generated = None
    password = args.new_password
    if args.gen_password:
        password = generate_password()
        generated = password
    elif not password:
        password = getpass.getpass("New operator password: ")
    try:
        user = store.console_reset_operator_password(args.username, password)
        recovery = store.reissue_operator_recovery(user.username)
    except AuthError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"username: {user.username}")
    print(f"recovery_code (shown once): {recovery}")
    if generated:
        print(f"password (generated): {generated}")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m librarybox.identity",
        description="Offline console identity administration (physical access only).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p1 = sub.add_parser("provision-operator", help="Create an operator account directly.")
    p1.add_argument("--db", required=True, help="Path to the jobs/identity sqlite db.")
    p1.add_argument("--username", required=True)
    p1.add_argument("--password", default=None)
    p1.add_argument("--gen-password", action="store_true",
                     help="Generate a password instead of prompting/using --password.")
    p1.set_defaults(func=_cmd_provision_operator)

    p2 = sub.add_parser("reset-operator", help="Reset an existing operator's password.")
    p2.add_argument("--db", required=True, help="Path to the jobs/identity sqlite db.")
    p2.add_argument("--username", required=True)
    p2.add_argument("--new-password", default=None)
    p2.add_argument("--gen-password", action="store_true",
                     help="Generate a password instead of prompting/using --new-password.")
    p2.set_defaults(func=_cmd_reset_operator)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
