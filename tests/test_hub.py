import json

import pytest

from viot import jt808 as j
from viot.db import connect
from viot.hub import Hub, HubError, diagnose

T0 = 1_792_456_000_000


@pytest.fixture
def hub():
    h = Hub(connect(":memory:"), T0 - 3_600_000)
    h.add_vehicle("测A1", "012605718001", 80)
    h.seen(1, T0)
    return h


def pos(sec, speed=50.0, alarm=0, lat=27.8, events=(), status=0b11):
    return j.build_location(
        j.Location(alarm, status, lat, 114.9, 60, speed, 90, T0 + sec * 1000, events=list(events))
    )


def put(hub, sec, *, at=None, late=False, **kw):
    return hub.ingest(1, pos(sec, **kw), T0 + (sec if at is None else at) * 1000, late)


def kinds(hub):
    return [(a["kind"], a["ended_at"] is None) for a in hub.alarms(True)]


def test_old_position_only_goes_to_track(hub):
    put(hub, 100, lat=27.9)
    assert put(hub, 10, at=101, lat=27.1, alarm=1) == "late"
    assert hub.vehicles(T0)[0]["latest"]["lat"] == 27.9
    assert kinds(hub) == []  # 旧的求助标志不能现在报警
    assert [p["late"] for p in hub.track(1, 0, T0 * 2)["points"]] == [1, 0]


def test_old_clear_flag_does_not_close_current_alarm(hub):
    put(hub, 100, alarm=1)
    put(hub, 50, at=101)
    assert kinds(hub) == [("sos", True)]
    put(hub, 102)
    assert kinds(hub) == [("sos", False)]


def test_blind_backfill_before_first_live_point_is_history(hub):
    """重连后先补传再实时：补传的点比库里都新，但仍不是当前状态。"""
    put(hub, 0)
    assert put(hub, 60, at=90, late=True, alarm=1) == "late"
    assert hub.vehicles(T0)[0]["latest"]["ts"] == T0
    assert kinds(hub) == []


def test_repeat_ignored_but_same_second_change_kept(hub):
    assert put(hub, 1) == "live"
    assert put(hub, 1, at=5) == "repeat"
    assert put(hub, 1, alarm=1) == "live"  # 同一秒按下求助键
    assert kinds(hub) == [("sos", True)]
    assert len(hub.track(1, 0, T0 * 2)["points"]) == 2


def test_repeated_event_counts_once(hub):
    e = [j.Event("dsm", 1, 2, 0)]
    put(hub, 1, events=e)
    put(hub, 1, events=e)
    assert hub.alarms(True)[0]["count"] == 1
    put(hub, 20, events=e)
    assert [a["count"] for a in hub.alarms(True)] == [2]
    put(hub, 200, events=e)
    assert [a["count"] for a in hub.alarms(True)] == [1, 2]


def test_event_escalation_notifies_serious_subscriber_once(hub):
    hub.db.executemany(
        "INSERT INTO hooks(name, url, secret, serious_only, active) VALUES (?, 'https://demo.invalid', 's', ?, ?)",
        [("全部", 0, 1), ("严重", 1, 1), ("停用", 1, 0)],
    )
    levels = []
    hub.listeners.append(lambda kind, data: levels.append(data["level"]) if kind == "alarm" else None)
    for t, level in enumerate([1, 2, 2, 1], start=1):
        put(hub, t, events=[j.Event("dsm", 2, level, 0)])
    (alarm,) = hub.alarms(True)
    assert (alarm["level"], alarm["count"]) == ("严重", 4)
    rows = hub.db.execute("SELECT hook_id, body FROM outbox ORDER BY id").fetchall()
    assert [(r["hook_id"], json.loads(r["body"])["level"]) for r in rows] == [(1, "一般"), (2, "严重")]
    assert {json.loads(r["body"])["id"] for r in rows} == {alarm["id"]}
    assert levels == ["一般", "严重", "严重", "严重"]


def test_capture_and_end_events_are_not_alarms(hub):
    put(hub, 1, events=[j.Event("dsm", 0x10, 0, 0), j.Event("dsm", 1, 1, 2)])
    assert kinds(hub) == []


def test_backfilled_event_kept_and_marked_without_live_push(hub):
    pushed = []
    put(hub, 100)
    hub.listeners.append(lambda kind, data: pushed.append(kind))
    put(hub, 50, at=101, late=True, events=[j.Event("dsm", 1, 2, 0)])
    (a,) = hub.alarms(True)
    assert (a["title"], a["late"], a["started_at"]) == ("疲劳驾驶", 1, T0 + 50_000)
    assert "alarm" not in pushed


def test_future_clock_does_not_freeze_later_data(hub):
    put(hub, 9000, at=10, lat=27.1)
    assert put(hub, 12, lat=27.2) == "live"
    assert hub.vehicles(T0)[0]["latest"]["lat"] == 27.2


def test_invalid_time_uses_receive_time(hub):
    body = bytearray(pos(1))
    body[22:28] = b"\0" * 6
    assert hub.ingest(1, bytes(body), T0 + 5000) == "live"
    assert hub.ingest(1, bytes(body), T0 + 6000) == "live"
    assert hub.vehicles(T0)[0]["latest"]["ts"] == T0 + 6000


def test_overspeed_needs_duration_and_hysteresis(hub):
    put(hub, 0, speed=90)
    put(hub, 2, speed=79)
    put(hub, 4, speed=90)
    put(hub, 8, speed=90)
    assert kinds(hub) == []  # 中间降下来过，重新计时
    put(hub, 10, speed=90)
    assert kinds(hub) == [("overspeed", True)]
    assert hub.alarms(True)[0]["started_at"] == T0 + 4000
    for i in range(10):
        put(hub, 11 + i, speed=79 + i % 2 * 2)  # 在限速上下抖动
    assert kinds(hub) == [("overspeed", True)]
    put(hub, 30, speed=75)
    assert kinds(hub) == [("overspeed", False)]


def test_overspeed_not_bridged_across_gap(hub):
    put(hub, 0, speed=90)
    put(hub, 100, speed=90)
    assert kinds(hub) == []


def test_offline_starts_from_last_seen_and_closes(hub):
    hub.sweep(T0 + 29_000)
    assert kinds(hub) == []
    hub.sweep(T0 + 31_000)
    hub.sweep(T0 + 32_000)
    assert kinds(hub) == [("offline", True)]
    assert hub.alarms(True)[0]["started_at"] == T0
    hub.seen(1, T0 + 40_000)
    assert kinds(hub) == [("offline", False)]


def test_platform_restart_is_not_vehicle_offline(hub):
    later = T0 + 600_000
    again = Hub(hub.db, later)
    again.sweep(later + 1000)
    assert kinds(again) == [] and again.vehicles(later + 1000)[0]["status"] == "pending"
    again.sweep(later + 31_000)
    assert kinds(again) == [("offline", True)]


def test_no_fix_keeps_last_good_position(hub):
    put(hub, 1, lat=27.9)
    put(hub, 2, lat=0, status=0b01, speed=200)
    latest = hub.vehicles(T0)[0]["latest"]
    assert (latest["lat"], latest["fixed"]) == (27.9, False)
    assert len(hub.track(1, 0, T0 * 2)["points"]) == 1


def test_handling_alarm_once_and_independent_of_ending(hub):
    put(hub, 1, alarm=1)
    aid = hub.alarms(True)[0]["id"]
    hub.handle_alarm(aid, "属实", "已联系", T0)
    assert hub.alarms(True) == [] and hub.alarms(False)[0]["ended_at"] is None
    with pytest.raises(HubError):
        hub.handle_alarm(aid, "误报", "", T0)
    put(hub, 3, alarm=1)
    assert len(hub.alarms(False)) == 1  # 同一次求助不重复开


def test_command_timeout_and_late_answer(hub):
    cid = hub.new_command(1, "text", "x", T0)
    hub.sweep(T0 + 16_000)
    assert hub.commands(1)[0]["status"] == "unknown"
    hub.finish_command(cid, "done", T0 + 20_000)
    assert hub.commands(1)[0]["status"] == "done"
    hub.finish_command(cid, "unknown", T0 + 21_000)
    assert hub.commands(1)[0]["status"] == "done"


def test_register_requires_enrolment_and_matching_plate(hub):
    info = {"maker": "", "model": "", "terminal_id": "", "plate": "测A1"}
    assert hub.register("13999999999", info, T0)[0] == 4
    assert hub.register("12605718001", info | {"plate": "测B2"}, T0)[0] == 2
    code, token = hub.register("12605718001", info, T0)
    assert code == 0 and hub.authenticate("12605718001", token, T0) == 1
    assert hub.authenticate("12605718001", "错的", T0) is None
    assert [r["phone"] for r in hub.rejects()] == ["13999999999"]  # 已登记的车看诊断，这里只列陌生终端


def test_diagnosis_rules(hub):
    put(hub, 0)
    ok = diagnose(hub.facts(1, T0 + 1000))
    assert [d["title"] for d in ok] == ["未发现异常"]
    put(hub, 900, at=1, late=False)
    for _ in range(4):
        hub.link("12605718001", "online", "", T0)
    hub.link("12605718001", "bad", "位置包体过短", T0 + 5000)
    titles = [d["title"] for d in diagnose(hub.facts(1, T0 + 120_000))]
    assert titles == ["接入被拒收", "终端离线", "反复掉线", "终端时间有偏差"]


def test_online_before_first_report_is_not_a_clean_diagnosis(hub):
    assert diagnose(hub.facts(1, T0))[0]["title"] == "等待位置上报"


def test_unfixed_report_does_not_invent_a_road_or_event_location(hub):
    hub.road = lambda lat, lon: f"路-{lat}"
    put(hub, 1, lat=0, status=1, alarm=1)
    latest = hub.vehicles(T0)[0]["latest"]
    assert (latest["lat"], latest["lon"], latest["road"]) == (None, None, "")
    alarm = hub.alarms(True)[0]
    assert alarm["lat"] is alarm["lon"] is alarm["road"] is alarm["speed"] is None
    put(hub, 2, lat=27.9)
    put(hub, 3, lat=0, status=1)
    latest = hub.vehicles(T0)[0]["latest"]
    assert (latest["lat"], latest["lon"], latest["road"]) == (27.9, 114.9, "路-27.9")
