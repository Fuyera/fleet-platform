import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import { EN, api, byFleet, session, stateOf, t as tr } from "../web/js/util.js";

// 用轻量 DOM 执行 main.js 中的实际函数，无需地图服务或浏览器网络。
const main = await readFile(new URL("../web/js/main.js", import.meta.url), "utf8");
const source = (name) => {
  const found = main.match(new RegExp(`^(?:async )?function ${name}\\([\\s\\S]*?^}`, "m"));
  assert.ok(found, `${name} must exist in main.js`);
  return found[0];
};
const deferred = () => {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
};
class Element {
  constructor(tag, props = {}, ...children) {
    this.tag = tag; this.children = []; this.dataset = new Proxy({}, { set: (data, key, value) => { data[key] = String(value); return true; } }); this.attributes = {};
    this.classList = { toggle() {} }; this.style = {}; this.hidden = false;
    Object.assign(this, props); this.append(...children);
  }
  append(...children) {
    for (const child of children.flat(Infinity).filter((v) => v !== null && v !== false && v !== undefined)) {
      const node = typeof child === "object" ? child : new Element("#text", { textContent: String(child) });
      node.remove(); node.parentNode = this; this.children.push(node);
    }
  }
  replaceChildren(...children) { for (const c of this.children) c.parentNode = null; this.children = []; this.append(...children); }
  remove() { if (this.parentNode) this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); this.parentNode = null; }
  get firstChild() { return this.children[0]; }
  get lastChild() { return this.children.at(-1); }
  get isConnected() { return true; }
  setAttribute(k, v) { this.attributes[k] = v; }
  matches(selector) {
    const attr = selector.match(/^\[data-id="(.+)"\]$/);
    return attr ? String(this.dataset.id) === attr[1] : selector.startsWith(".") ? this.className?.split(" ").includes(selector.slice(1)) : this.tag === selector;
  }
  querySelectorAll(selector) { return this.children.flatMap((c) => [...(c.matches(selector) ? [c] : []), ...c.querySelectorAll(selector)]); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
}
const el = (tag, props, ...children) => new Element(tag, props, ...children);
function run(names, values, setup = "") {
  const context = vm.createContext({ EN, tr, Map, Set, Object, String, console, ...values });
  vm.runInContext(`${setup}\n${names.map(source).join("\n")}`, context);
  return context;
}
const rejectedSession = (e) => e.name === "AbortError" && e.silent;

test("车牌、司机搜索条件和勾选的告警不跨会话", () => {
  session.change({ role: "admin" });
  const previous = session.filters;
  previous.events = { q: "原司机" };
  previous.trips = { vehicle_id: 2, fleet: "其他车队" };
  previous.picked = new Set([8]);
  session.change(null);
  session.change({ role: "dispatcher" });
  previous.events.q = "迟到的更新";
  assert.deepEqual(session.filters, {});
});

test("换账号会取消旧请求，忽略迟到的成功响应", async (t) => {
  const pending = deferred(); let signal;
  t.mock.method(globalThis, "fetch", async (_url, options) => { signal = options.signal; return pending.promise; });
  session.change({ role: "admin" });
  const request = api("alarms");
  const rejected = assert.rejects(request, rejectedSession);
  session.change({ role: "viewer" });
  assert.equal(signal.aborted, true);
  pending.resolve({ ok: true, status: 200, json: async () => [{ plate: "其他车队" }] });
  await rejected;
});

test("旧 401 不能退出新账号，当前 401 仍会处理", async (t) => {
  const pending = deferred(); let lost = 0;
  session.onLost = () => { lost++; };
  t.mock.method(globalThis, "fetch", async () => pending.promise);
  session.change({ role: "admin" });
  const rejected = assert.rejects(api("overview"), rejectedSession);
  session.change({ role: "viewer" });
  pending.resolve({ ok: false, status: 401, json: async () => ({ detail: "登录已失效" }) });
  await rejected;
  assert.equal(lost, 0);
  await assert.rejects(api("overview"), /登录已失效/);
  assert.equal(lost, 1);
});

test("响应正文在切换账号后解析完成也不会返回旧数据", async (t) => {
  const body = deferred(), reading = deferred();
  t.mock.method(globalThis, "fetch", async () => ({ ok: true, status: 200, json: () => { reading.resolve(); return body.promise; } }));
  session.change({ role: "admin" });
  const rejected = assert.rejects(api("ledger"), rejectedSession);
  await reading.promise;
  session.change({ role: "viewer" });
  body.resolve({ secret: "旧账号数据" });
  await rejected;
});

test("已返回但等待汇合的旧告警请求不会回填新会话", async () => {
  const todo = deferred(), done = deferred();
  session.change({ role: "admin" });
  const app = { alarms: [], done: [] };
  const page = run(["loadAlarms"], { app, session, api: (path) => path === "alarms" ? todo.promise : done.promise,
    renderEvents() { assert.fail("旧数据不应渲染"); }, renderFleet() { assert.fail("旧数据不应渲染"); } });
  const rejected = assert.rejects(page.loadAlarms(), rejectedSession);
  todo.resolve([{ plate: "其他车队" }]);
  session.change({ role: "viewer" });
  done.resolve([]);
  await rejected;
  assert.deepEqual(app.alarms, []);
});

test("旧 SSE 消息和断线事件不能写入或退出新会话", () => {
  const sources = []; let lost = 0, updated = 0, refreshed = 0;
  class EventSource {
    constructor() { this.handlers = {}; sources.push(this); }
    addEventListener(name, callback) { this.handlers[name] = callback; }
  }
  const app = { cars: new Map(), selected: null, view: "monitor" };
  session.change({ role: "admin" }); session.onLost = () => { lost++; };
  const page = run(["listen"], { session, app, EventSource, city: { update() { updated++; } },
    setTimeout: () => 1, renderFleet() {}, refresh: async () => { refreshed++; }, fail: assert.fail,
    $: () => ({ hidden: true }), loadSide: async () => {}, scheduleTrack() {}, drawing: () => false,
  }, "let stream = null, connected = false, alarmTimer = null, fleetTimer = null, zoneTimer = null;");
  page.listen();
  session.change({ role: "viewer" });
  page.listen();
  const old = sources[0];
  old.onopen(); old.onerror();
  for (const name of ["bye", "vehicle", "alarm", "track", "command", "zone"]) old.handlers[name]({ data: JSON.stringify({ id: 99, plate: "其他车队" }) });
  assert.equal(lost, 0); assert.equal(updated, 0); assert.equal(refreshed, 0); assert.equal(app.cars.size, 0);
  sources[1].handlers.vehicle({ data: JSON.stringify({ id: 1, plate: "可见车辆", status: "online" }) });
  assert.equal(app.cars.get(1).plate, "可见车辆");
  assert.equal(updated, 1);
  sources[1].handlers.bye();
  assert.equal(lost, 1);
});

test("车辆调队后移除旧行和空分组，同时保留其他分组开合状态", () => {
  const nodes = Object.fromEntries(["moving", "summary", "find", "cars"].map((id) => [`#${id}`, el("div")]));
  nodes["#find"].value = "";
  const first = { id: 1, fleet: "甲队", plate: "测A1", status: "never" };
  const second = { id: 2, fleet: "乙队", plate: "测A2", status: "never" };
  const app = { cars: new Map([[1, first], [2, second]]), alarms: [] };
  const page = run(["renderFleet"], { app, byFleet, stateOf, el, $: (s) => nodes[s], pending: () => [], isSafety: () => false, now: () => 0, glyph: () => el("svg"), select() {} });
  page.renderFleet();
  const kept = nodes["#cars"].children.find((g) => g.dataset.name === "乙队");
  kept.open = false;
  first.fleet = "乙队";
  page.renderFleet();
  assert.deepEqual(nodes["#cars"].children.map((g) => g.dataset.name), ["乙队"]);
  assert.equal(nodes["#cars"].querySelectorAll('[data-id="1"]').length, 1);
  assert.equal(kept.open, false);
  first.fleet = "丙队";
  page.renderFleet();
  assert.equal(kept.querySelectorAll('[data-id="1"]').length, 0);
  assert.equal(nodes["#cars"].querySelectorAll('[data-id="1"]').length, 1);
});

function historyPage(role = "dispatcher") {
  session.change({ role });
  const box = el("aside"), calls = [], active = { id: 2, plate: "测B2", speed_limit: 80 };
  const car = { id: 1, plate: "测A1", active: false, fleet: "甲队", speed_limit: 80 };
  const event = { id: 9, vehicle_id: 1, kind: "tired", title: "疲劳驾驶", driver: "历史司机", level: "严重", started_at: 3000, speed: 50, lat: 30, lon: 120 };
  const app = { cars: new Map([[2, active]]), view: "events", track: [], today: { start: 0 } };
  const city = { select() {}, goto(lon, lat) { this.location = [lon, lat]; }, setTrack() {}, home() {} };
  const page = run(["select", "renderArchivedEvent", "eventCard", "command", "loadTrack", "returnToLive", "deselect"], {
    app, session, el, city, clock: () => "10:00", source: () => "平台判断", byDriving: () => false,
    api: async (path, body) => { calls.push({ path, body }); if (path === "vehicles/1") return car; return { ok: true }; },
    $: (selector) => selector === "#right" ? box : null, can: () => role !== "viewer",
    narrow: () => false, stopTour() {}, stopPlay() {}, renderFleet() {}, renderRibbon() {}, renderEvents() {},
    renderVehicle() {}, loadAlarms: async () => {}, fail: (e) => { throw e; }, go: (view) => { app.view = view; },
  }, "let selectionRequest = 0, trackRequest = 0;");
  return { page, app, event, car, calls, box, city };
}

test("停用车的历史告警可打开现场和单条处理，不能播报", async () => {
  const { page, app, event, car, calls, box, city } = historyPage();
  await page.select(1, { event });
  assert.equal(app.archived, car);
  assert.equal(app.selected, 1);
  assert.equal(app.cars.has(1), false);
  assert.deepEqual(city.location, [120, 30]);
  assert.equal(box.dataset.mode, "history");
  assert.equal(box.querySelector(".say"), null);
  assert.equal(await page.command({ kind: "text", text: "禁止发送" }), false);
  await box.querySelector(".choices").firstChild.onclick();
  assert.equal(calls.at(-1).path, "alarms/9/handle");
  assert.equal(calls.at(-1).body.result, "属实");
  assert.equal(calls.some((c) => c.path.endsWith("/commands")), false);
  assert.equal(app.selected, null);
});

test("只读账号可以看停用车历史详情，不显示处理按钮", async () => {
  const { page, event, box } = historyPage("viewer");
  await page.select(1, { event });
  assert.equal(box.dataset.mode, "history");
  assert.equal(box.querySelector(".handle"), null);
});

test("无权读取车辆时不打开历史详情，也不加入实时集合", async () => {
  const { page, app, event, box } = historyPage();
  page.api = async () => { throw new Error("没有这辆车"); };
  await assert.rejects(page.select(1, { event }), /没有这辆车/);
  assert.equal(app.selected, undefined);
  assert.equal(app.cars.has(1), false);
  assert.equal(box.children.length, 0);
});

test("历史详情请求迟到时不能覆盖后来选中的实时车辆", async () => {
  const { page, app, event, car, box } = historyPage();
  const pending = deferred();
  page.api = (path) => path === "vehicles/1" ? pending.promise : Promise.resolve({ points: [], truncated: false });
  page.loadTrack = async () => {};
  const old = page.select(1, { event });
  await page.select(2);
  pending.resolve(car);
  await old;
  assert.equal(app.selected, 2);
  assert.equal(app.archived, null);
  assert.notEqual(box.dataset.mode, "history");
});

test("停用车事件仍绘制历史路线和前后车速，采用归档车辆限速", async () => {
  const a = { vehicle_id: 1, started_at: 200000 }, points = [{ ts: 100000 }, { ts: 200000 }, { ts: 250000 }];
  const box = el("section", {}, el("div", { className: "chart" }));
  let path, limit;
  const page = run(["renderEventBody"], {
    app: { event: a, archived: { speed_limit: 60 }, cars: new Map() }, el,
    api: async (url) => { assert.equal(url, "vehicles/1/track?start=50000&end=290000"); return { points }; },
    city: { setTrack(full) { path = full; } }, speedLine: (_points, options) => { limit = options.limit; return el("svg"); },
  });
  await page.renderEventBody(a, box);
  assert.equal(path, points);
  assert.equal(limit, 60);
  assert.equal(box.querySelector(".chart").firstChild.tag, "svg");
});

test("English labels and reporting dates use Singapore time", async () => {
  globalThis.document = { documentElement: { lang: "en" } };
  try {
    const ui = await import("../web/js/util.js?language=en");
    const at = Date.UTC(2026, 11, 25, 16, 5);
    assert.equal(ui.dateOf(at), "2026-12-26");
    assert.equal(ui.stamp(at), "26 Dec 00:05");
    assert.equal(ui.lasting(3_660_000), "1 h 1 min");
    assert.equal(ui.ago(at, at + 60_000), "1 min ago");
    assert.equal(ui.stateOf({ status: "offline" }).text, "Offline");
    assert.equal(ui.stateOf({ latest: { fixed: true, speed: 42 } }).text, "Moving");
    assert.ok(ui.byFleet([{}]).has("Unassigned"));
  } finally {
    delete globalThis.document;
  }
});
