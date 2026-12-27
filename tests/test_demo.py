"""失败的启动不能破坏上次演示或正在运行的实例。"""

import socket
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from demo import run as demo
from viot.db import connect


@pytest.fixture
def previous(tmp_path, monkeypatch):
    path = tmp_path / "demo.db"
    monkeypatch.setattr(demo, "DB", path)
    path.write_bytes(b"previous demo")
    return path


@pytest.mark.parametrize("setting", ["VIOT_HTTP_PORT", "VIOT_TCP_PORT"])
def test_busy_port_preserves_previous_demo(previous, monkeypatch, setting):
    with socket.create_server(("127.0.0.1", 0)) as other:
        monkeypatch.setenv("VIOT_HTTP_PORT", "0")
        monkeypatch.setenv("VIOT_TCP_PORT", "0")
        monkeypatch.setenv(setting, str(other.getsockname()[1]))
        with pytest.raises(SystemExit, match="未重建"):
            demo.main()
    assert previous.read_bytes() == b"previous demo"


def test_bridge_http_never_exposes_terminal_port(previous):
    with demo.reserve_demo(0, 0, "0.0.0.0") as (http, tcp):
        assert http.getsockname()[0] == "0.0.0.0"
        assert tcp.getsockname()[0] == "127.0.0.1"


def test_bridge_requires_hosted_demo(previous, monkeypatch):
    monkeypatch.delenv("VIOT_DEMO_HOST", raising=False)
    monkeypatch.setenv("VIOT_DEMO_GATEWAY", "172.30.98.1")
    with pytest.raises(SystemExit, match="只读演示域名"):
        demo.main()
    assert previous.read_bytes() == b"previous demo"


def test_same_database_cannot_be_rebuilt_on_alternate_ports(previous):
    with demo.reserve_demo(0, 0), pytest.raises(SystemExit, match="正在使用"), demo.reserve_demo(0, 0):
        pytest.fail("同一演示库重复启动")
    with demo.reserve_demo(0, 0):  # 退出后可以再次启动
        assert previous.read_bytes() == b"previous demo"


def test_generation_failure_preserves_previous_demo(previous, monkeypatch):
    def fail(*args):
        raise RuntimeError("生成失败")

    monkeypatch.setattr(demo, "past_days", fail)
    with pytest.raises(RuntimeError, match="生成失败"):
        demo.seed(SimpleNamespace(cars=[]), SimpleNamespace(name=None))
    assert previous.read_bytes() == b"previous demo"


@pytest.fixture
def rebuild(tmp_path, monkeypatch):
    """只省略耗时的车队数据生成，走真实的演示库写入路径。"""
    monkeypatch.setattr(demo, "DB", tmp_path / "show.db")
    monkeypatch.setattr(demo, "past_days", lambda *args: None)
    monkeypatch.setattr(demo, "ledger", lambda *args: None)
    monkeypatch.setattr(demo, "forward", lambda *args: None)
    return lambda: demo.seed(SimpleNamespace(cars=[], seed=1), SimpleNamespace(name=None))


def test_rebuild_preserves_unmarked_database(rebuild):
    with closing(connect(demo.DB)) as db, db:
        db.execute("INSERT INTO settings VALUES ('brand', '原平台')")
    with pytest.raises(SystemExit, match="未重建"):
        rebuild()
    with closing(sqlite3.connect(demo.DB)) as db:
        assert db.execute("SELECT value FROM settings WHERE key='brand'").fetchone() == ("原平台",)


@pytest.mark.parametrize("alias", ["same", "symlink", "hardlink"])
def test_rebuild_rejects_platform_path_and_aliases(rebuild, tmp_path, monkeypatch, alias):
    path = tmp_path / "standalone.db"
    monkeypatch.setenv("VIOT_DB", str(path))
    path.touch()
    if alias == "same":
        monkeypatch.setattr(demo, "DB", path)
    elif alias == "symlink":
        demo.DB.symlink_to(path)
    else:
        demo.DB.hardlink_to(path)
    with pytest.raises(SystemExit, match="未重建"):
        rebuild()
    assert path.read_bytes() == b""


def test_only_marked_demo_can_be_rebuilt(rebuild):
    rebuild()
    with closing(sqlite3.connect(demo.DB)) as db, db:
        db.execute("INSERT INTO settings VALUES ('brand', '上次演示')")
    rebuild()
    with closing(sqlite3.connect(demo.DB)) as db:
        assert db.execute("SELECT 1 FROM settings WHERE key='brand'").fetchone() is None
    with pytest.raises(ValueError, match="演示库"):
        connect(demo.DB)
