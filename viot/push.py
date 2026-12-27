"""把告警推给客户自己的系统。先落库再发送，对方暂时收不到也不会丢。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from .jt808 import CST
from .locale import t as tr

log = logging.getLogger("viot.push")
WAITS = (10, 60, 300, 1800, 7200)  # 每次失败后隔多少秒再试，用完就放弃


def queue(db: sqlite3.Connection, aid: int, now: int, *, escalated: bool = False) -> None:
    """与告警同一事务入队。首次升级时只补发给之前因级别未收到的订阅。"""
    a = db.execute(
        "SELECT a.*, v.plate, v.fleet FROM alarms a JOIN vehicles v ON v.id=a.vehicle_id WHERE a.id=?", (aid,)
    ).fetchone()
    for h in db.execute("SELECT id, serious_only FROM hooks WHERE active=1").fetchall():
        if (h["serious_only"] and a["level"] != tr("严重", "Critical")) or (
            escalated and not h["serious_only"]
        ):
            continue
        body = {
            "id": a["id"], "title": a["title"], "level": a["level"], "detail": a["detail"],
            "plate": a["plate"], "fleet": a["fleet"], "driver": a["driver"],
            "time": datetime.fromtimestamp(a["started_at"] / 1000, CST).isoformat(timespec="seconds"),
            "road": a["road"], "lat": a["lat"], "lon": a["lon"], "speed": a["speed"], "late": bool(a["late"]),
        }  # fmt: skip
        put(db, h["id"], tr(f"{a['title']}，{a['plate']}", f"{a['title']}, {a['plate']}"), body, now)


def put(db: sqlite3.Connection, hook: int, title: str, body: dict, now: int) -> None:
    db.execute(
        "INSERT INTO outbox (hook_id, title, body, next_at, created_at) VALUES (?,?,?,?,?)",
        (hook, title, json.dumps(body, ensure_ascii=False), now, now),
    )


def sign(secret: str, stamp: str, body: bytes) -> str:
    return hmac.new(secret.encode(), stamp.encode() + b"\n" + body, hashlib.sha256).hexdigest()


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # 不跟随跳转，数据只发到登记的地址


_opener = urllib.request.build_opener(_Stay, urllib.request.ProxyHandler({}))


def send(url: str, secret: str, body: bytes, timeout: float = 5) -> tuple[bool, str]:
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        for found in socket.getaddrinfo(host, None):
            if ipaddress.ip_address(found[4][0].split("%")[0]).is_link_local:
                return False, tr("地址不允许", "Address not allowed")  # 云主机的元数据接口在这个网段
        stamp = str(int(time.time()))
        request = urllib.request.Request(url, body, {
            "Content-Type": "application/json; charset=utf-8",
            "X-Viot-Time": stamp, "X-Viot-Sign": sign(secret, stamp, body),
        })  # fmt: skip
        with _opener.open(request, timeout=timeout) as r:
            return 200 <= r.status < 300, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except (OSError, ValueError) as e:
        return False, tr("连接超时", "Connection timed out") if isinstance(e, TimeoutError) else tr(
            "连接失败", "Connection failed"
        )


async def work(db: sqlite3.Connection, clock) -> None:
    while True:
        await asyncio.sleep(1)
        try:
            due = db.execute(
                "SELECT o.*, h.url, h.secret FROM outbox o JOIN hooks h ON h.id=o.hook_id "
                "WHERE o.status='wait' AND o.next_at<=? AND h.active=1 ORDER BY o.next_at LIMIT 8",
                (clock(),),
            ).fetchall()
            answers = await asyncio.gather(
                *(asyncio.to_thread(send, r["url"], r["secret"], r["body"].encode()) for r in due)
            )
            with db:
                for r, (good, answer) in zip(due, answers, strict=True):
                    tries = r["tries"] + 1
                    status = "done" if good else "wait" if tries <= len(WAITS) else "failed"
                    wait = 0 if status != "wait" else WAITS[tries - 1] * 1000
                    db.execute(
                        "UPDATE outbox SET status=?, tries=?, next_at=?, answer=? WHERE id=?",
                        (status, tries, clock() + wait, answer, r["id"]),
                    )
        except Exception:
            log.exception(tr("推送出错", "Webhook delivery failed"))
