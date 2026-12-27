"""SQLite 表结构。只有平台进程写库；统计另开只读连接。"""

import sqlite3
from pathlib import Path

from .locale import t as tr

# SQLite 文件头中的应用标识。只有模拟器生成的库才允许在下次启动时重建。
DEMO_ID = int.from_bytes(b"VIOD", "big")

SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicles (
  id INTEGER PRIMARY KEY,
  plate TEXT NOT NULL UNIQUE,
  phone TEXT NOT NULL UNIQUE,
  speed_limit REAL NOT NULL,
  fleet TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  driver TEXT NOT NULL DEFAULT '',
  token TEXT,
  terminal TEXT,
  last_seen INTEGER,
  logged_out INTEGER NOT NULL DEFAULT 0,
  latest_ts INTEGER,
  latest TEXT
);
CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY,
  vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
  ts INTEGER NOT NULL,
  received_at INTEGER NOT NULL,
  lat REAL NOT NULL, lon REAL NOT NULL,
  speed REAL NOT NULL, heading INTEGER NOT NULL,
  fixed INTEGER NOT NULL,
  mileage REAL, temp INTEGER,
  late INTEGER NOT NULL,
  digest BLOB NOT NULL,
  UNIQUE (vehicle_id, digest)
);
CREATE INDEX IF NOT EXISTS positions_track ON positions (vehicle_id, ts);
CREATE INDEX IF NOT EXISTS positions_ts ON positions (ts);
CREATE TABLE IF NOT EXISTS daily (
  vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
  day TEXT NOT NULL,
  km REAL NOT NULL, hours REAL NOT NULL,
  PRIMARY KEY (vehicle_id, day)
);
CREATE TABLE IF NOT EXISTS alarms (
  id INTEGER PRIMARY KEY,
  vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  level TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  started_at INTEGER NOT NULL,
  last_at INTEGER NOT NULL,
  ended_at INTEGER,
  count INTEGER NOT NULL DEFAULT 1,
  late INTEGER NOT NULL DEFAULT 0,
  lat REAL, lon REAL, speed REAL, road TEXT,
  result TEXT, note TEXT, handled_at INTEGER
);
CREATE INDEX IF NOT EXISTS alarms_time ON alarms (started_at);
CREATE UNIQUE INDEX IF NOT EXISTS alarms_open ON alarms (vehicle_id, kind) WHERE ended_at IS NULL;
CREATE TABLE IF NOT EXISTS commands (
  id INTEGER PRIMARY KEY,
  vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
  kind TEXT NOT NULL,
  text TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  finished_at INTEGER
);
CREATE TABLE IF NOT EXISTS link_events (
  id INTEGER PRIMARY KEY,
  phone TEXT NOT NULL,
  kind TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS link_events_phone ON link_events (phone, at);

-- 台账。司机按姓名对应车辆，所以姓名不能重复，同名的加后缀区分
CREATE TABLE IF NOT EXISTS drivers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  phone TEXT NOT NULL DEFAULT '',
  licence TEXT NOT NULL DEFAULT '',
  licence_due TEXT,
  fleet TEXT NOT NULL DEFAULT ''
);

-- 行程按北京时间的自然日切开。path 是简化后的路线，原始轨迹清理后仍能看
CREATE TABLE IF NOT EXISTS trips (
  id INTEGER PRIMARY KEY,
  vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
  day TEXT NOT NULL,
  start_ts INTEGER NOT NULL, end_ts INTEGER NOT NULL,
  start_road TEXT NOT NULL, end_road TEXT NOT NULL,
  km REAL NOT NULL, top_speed REAL NOT NULL,
  driver TEXT NOT NULL,
  path TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trips_day ON trips (day, vehicle_id);
CREATE TABLE IF NOT EXISTS redo (
  vehicle_id INTEGER NOT NULL, day TEXT NOT NULL, PRIMARY KEY (vehicle_id, day)
);

CREATE TABLE IF NOT EXISTS rules (
  kind TEXT PRIMARY KEY,
  enabled INTEGER NOT NULL,
  level TEXT NOT NULL,
  params TEXT NOT NULL,
  fleets TEXT
);
CREATE TABLE IF NOT EXISTS zones (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  shape TEXT NOT NULL,
  points TEXT NOT NULL,
  radius REAL,
  fleets TEXT,
  on_enter INTEGER NOT NULL, on_leave INTEGER NOT NULL,
  speed REAL,
  level TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS visits (
  id INTEGER PRIMARY KEY,
  zone_id INTEGER NOT NULL REFERENCES zones(id) ON DELETE CASCADE,
  vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
  entered_at INTEGER NOT NULL,
  left_at INTEGER
);
CREATE INDEX IF NOT EXISTS visits_zone ON visits (zone_id, entered_at);
CREATE UNIQUE INDEX IF NOT EXISTS visits_open ON visits (vehicle_id, zone_id) WHERE left_at IS NULL;

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  display TEXT NOT NULL,
  secret TEXT NOT NULL,
  role TEXT NOT NULL,
  fleets TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  last_login INTEGER
);
CREATE TABLE IF NOT EXISTS logins (
  hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS keys (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  hash TEXT NOT NULL UNIQUE,
  hint TEXT NOT NULL,
  fleets TEXT,
  created_at INTEGER NOT NULL,
  last_used INTEGER
);
CREATE TABLE IF NOT EXISTS hooks (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  url TEXT NOT NULL,
  secret TEXT NOT NULL,
  serious_only INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY,
  hook_id INTEGER NOT NULL REFERENCES hooks(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'wait',
  tries INTEGER NOT NULL DEFAULT 0,
  next_at INTEGER NOT NULL,
  answer TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox (next_at) WHERE status = 'wait';
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY,
  at INTEGER NOT NULL,
  who TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# 第一版已经建过的表，后来加的列在这里补
LATER = {
    "vehicles": {
        "active": "INTEGER NOT NULL DEFAULT 1",
        "inspect_due": "TEXT",
        "insure_due": "TEXT",
        "service_every": "INTEGER",
        "service_at": "REAL",
    },
    "alarms": {"driver": "TEXT NOT NULL DEFAULT ''", "handler": "TEXT"},
    "commands": {"sender": "TEXT NOT NULL DEFAULT ''"},
}


def connect(path: str | Path, *, demo: bool = False) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False)
    if not demo and db.execute("PRAGMA application_id").fetchone()[0] == DEMO_ID:
        db.close()
        raise ValueError(
            tr(
                "不能将演示库用于独立运行，请检查 VIOT_DB",
                "A demo database cannot be used in standalone mode. Check VIOT_DB.",
            )
        )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    with db:
        for table, columns in LATER.items():
            have = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in have:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                    if (table, name) == ("alarms", "driver"):  # 旧记录没存司机，按现在的车主补上
                        db.execute(
                            "UPDATE alarms SET driver=(SELECT driver FROM vehicles WHERE id=vehicle_id)"
                        )
        db.execute(
            "INSERT OR IGNORE INTO drivers (name, fleet) SELECT driver, MIN(fleet) FROM vehicles "
            "WHERE driver<>'' GROUP BY driver"
        )
    return db


def setting(db: sqlite3.Connection, key: str, default: str = "") -> str:
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def put_setting(db: sqlite3.Connection, key: str, value) -> None:
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, str(value)))


# 数据范围：参数是车队名的 JSON 数组，NULL 表示全部。每处用到都要传两遍
CARS_IN = "(SELECT id FROM vehicles WHERE ? IS NULL OR fleet IN (SELECT value FROM json_each(?)))"
