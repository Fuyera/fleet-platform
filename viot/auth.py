"""账号、登录状态和接口密钥。"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from dataclasses import dataclass

from .hub import HubError
from .locale import t as tr

RANK = {"viewer": 0, "dispatcher": 1, "admin": 2}
KEEP = 12 * 3_600_000  # 12 小时不用就要重新登录
TRIES, LOCK = 5, 5 * 60_000


@dataclass
class User:
    id: int | None
    name: str
    display: str
    role: str
    fleets: list[str] | None  # None 表示全部车队
    login: str = ""

    @property
    def scope(self) -> str | None:
        return None if self.fleets is None else json.dumps(self.fleets, ensure_ascii=False)

    def sees(self, fleet: str) -> bool:
        return self.fleets is None or fleet in self.fleets

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "display": self.display,
            "role": self.role,
            "fleets": self.fleets,
        }


def lock(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()}"


def unlock(password: str, stored: str) -> bool:
    salt, want = stored.split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(got.hex(), want)


NOBODY = lock(secrets.token_hex(16))


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.misses: dict[str, list[int]] = {}  # 账号 -> [连续输错次数, 锁到何时]

    def empty(self) -> bool:
        return not self.db.execute("SELECT 1 FROM users LIMIT 1").fetchone()

    def add(self, name: str, display: str, secret: str, role: str, fleets: list[str] | None) -> int:
        try:
            with self.db:
                return self.db.execute(
                    "INSERT INTO users (name, display, secret, role, fleets) VALUES (?,?,?,?,?)",
                    (
                        name,
                        display,
                        secret,
                        role,
                        None if fleets is None else json.dumps(fleets, ensure_ascii=False),
                    ),
                ).lastrowid
        except sqlite3.IntegrityError:
            raise HubError(409, tr("这个账号名已经有人用了", "This username is already in use")) from None

    def _user(self, r: sqlite3.Row, login: str = "") -> User:
        return User(
            r["id"],
            r["name"],
            r["display"],
            r["role"],
            json.loads(r["fleets"]) if r["fleets"] else None,
            login,
        )

    def find(self, name: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM users WHERE name=? AND active=1", (name,)).fetchone()

    def guard(self, name: str, now: int) -> None:
        if self.misses.get(name, [0, 0])[1] > now:
            raise HubError(
                429, tr("输错次数太多，请 5 分钟后再试", "Too many failed attempts. Try again in 5 minutes.")
            )

    def missed(self, name: str, now: int) -> None:
        if len(self.misses) > 5000:
            self.misses.clear()
        m = self.misses.setdefault(name, [0, 0])
        m[0] += 1
        if m[0] >= TRIES:
            m[:] = [0, now + LOCK]

    def open(self, uid: int, now: int) -> str:
        token = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("INSERT INTO logins VALUES (?,?,?)", (digest(token), uid, now + KEEP))
            self.db.execute("UPDATE users SET last_login=? WHERE id=?", (now, uid))
        return token

    def by_cookie(self, token: str | None, now: int) -> User | None:
        if not token:
            return None
        r = self.db.execute(
            "SELECT u.*, l.hash, l.expires_at FROM logins l JOIN users u ON u.id=l.user_id "
            "WHERE l.hash=? AND l.expires_at>? AND u.active=1",
            (digest(token), now),
        ).fetchone()
        if not r:
            return None
        if r["expires_at"] - now < KEEP - 600_000:  # 十分钟续一次，不必每个请求都写库
            with self.db:
                self.db.execute("UPDATE logins SET expires_at=? WHERE hash=?", (now + KEEP, r["hash"]))
        return self._user(r, r["hash"])

    def by_key(self, key: str, now: int) -> User | None:
        r = self.db.execute("SELECT * FROM keys WHERE hash=?", (digest(key),)).fetchone()
        if not r:
            return None
        if now - (r["last_used"] or 0) > 60_000:
            with self.db:
                self.db.execute("UPDATE keys SET last_used=? WHERE id=?", (now, r["id"]))
        return User(
            None,
            r["name"],
            tr(f"接口：{r['name']}", f"API {r['name']}"),
            "viewer",
            json.loads(r["fleets"]) if r["fleets"] else None,
        )

    def close(self, login: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM logins WHERE hash=?", (login,))
