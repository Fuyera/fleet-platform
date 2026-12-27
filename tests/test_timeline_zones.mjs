import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import { ribbon } from "../web/js/charts.js";
import { zonesView } from "../web/js/zones.js";
import { session } from "../web/js/util.js";

// Native append/replaceChildren stringify false. Keep that behavior here so a
// conditional passed directly to a DOM method cannot hide behind the test stub.
class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.attributes = {}; this.dataset = {};
    this.style = {}; this.className = ""; this.hidden = false; this.scrollTop = 0;
    this.clientWidth = 864; this.clientHeight = 100; this.offsetWidth = 100; this.offsetHeight = 40;
    this.onclick = this.oninput = this.onchange = null;
    this.capture = new Set();
    this.classList = { toggle: (name, on) => { if (on) this.className = name; } };
  }
  append(...children) {
    for (const child of children) {
      const node = child instanceof Element ? child : Object.assign(new Element("#text"), { textContent: String(child) });
      node.parentNode = this; this.children.push(node);
    }
  }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  set textContent(value) { this.children = []; this.text = String(value); }
  get textContent() { return (this.text ?? "") + this.children.map(c => c.textContent).join(""); }
  setAttribute(key, value) { this.attributes[key] = String(value); if (key === "class") this.className = value; }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  querySelectorAll(selector) {
    return this.children.flatMap(c => [...((selector.startsWith(".") ? c.className.split(" ").includes(selector.slice(1)) : c.tag === selector) ? [c] : []), ...c.querySelectorAll(selector)]);
  }
  getBoundingClientRect() { return { left: 10, width: this.clientWidth }; }
  setPointerCapture(id) { this.capture.add(id); }
  hasPointerCapture(id) { return this.capture.has(id); }
  releasePointerCapture(id) { this.capture.delete(id); }
}
function documentFor(t) {
  const nodes = Object.fromEntries(["tip", "zonelist", "zoneside"].map(id => ["#" + id, new Element("div")]));
  for (const [key, value] of Object.entries({ document: { documentElement: { lang: "zh-CN" }, createElement: tag => new Element(tag), createElementNS: (_, tag) => new Element(tag), querySelector: id => nodes[id] }, innerWidth: 1440 })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : delete globalThis[key]);
  }
  return nodes;
}
function pointer(x, extra = {}) { return { clientX: x + 10, clientY: 80, pointerId: 1, button: 0, isPrimary: true, preventDefault() {}, ...extra }; }
const hours = n => n * 3_600_000;
function timeline(box, onSeek, area = [[0, 0], [hours(6), 20], [hours(12), 40], [hours(18), 0]]) {
  return ribbon(box, { start: 0, now: hours(20), area, top: 90, unit: "km/h", marks: [], onSeek, onMark() {} });
}

test("时间轴拖动跨越实时重绘后继续定位，抬起使用最后坐标并释放指针", t => {
  documentFor(t);
  const box = new Element("div"), selected = [];
  timeline(box, ts => selected.push(ts));
  box.onpointerdown(pointer(216));
  assert.equal(box.hasPointerCapture(1), true);
  box.onpointermove(pointer(432));
  timeline(box, ts => selected.push(ts)); // Simulate an SSE-triggered render.
  assert.equal(box.hasPointerCapture(1), true);
  box.onpointermove(pointer(648));
  box.onpointerup(pointer(432)); // No preceding move for this last position.
  assert.deepEqual(selected, [hours(6), hours(12), hours(18), hours(12)]);
  assert.equal(box.hasPointerCapture(1), false);
  box.onpointermove(pointer(216));
  assert.equal(selected.length, 4);
});

test("时间轴拖出边界会定位首尾，取消拖动后悬停不会继续改播放头", t => {
  documentFor(t);
  const box = new Element("div"), selected = [];
  timeline(box, ts => selected.push(ts));
  box.onpointerdown(pointer(216));
  box.onpointermove(pointer(-100));
  box.onpointermove(pointer(1000));
  box.onpointercancel(pointer(432));
  assert.equal(box.hasPointerCapture(1), false);
  box.onpointermove(pointer(216));
  assert.deepEqual(selected, [hours(6), 0, hours(18)]);
  assert.equal(box.children[0].querySelector(".cursor").attributes.visibility, "visible");
});

test("只读围栏详情没有 false 文本，调度员仍有修改删除入口", async t => {
  const nodes = documentFor(t), zone = { id: 1, name: "仓库", shape: "circle", points: [[120, 30]], radius: 180, fleets: null, enabled: true, here: 0, seen: 0 };
  t.mock.method(globalThis, "fetch", async url => ({ ok: true, status: 200, json: async () => url.endsWith("/visits") ? [] : [zone] }));
  const city = { edit() {}, setZones() {}, fitZone() {} }, app = { view: "zones", cars: new Map() };
  for (const role of ["viewer", "dispatcher"]) {
    session.change({ role, fleets: null });
    await zonesView(app, city, { select() {}, now: () => Date.now() }, true);
    await city.onZone(1);
    assert.doesNotMatch(nodes["#zoneside"].textContent, /false|undefined|null/);
    assert.equal(!!nodes["#zoneside"].querySelector(".tasks"), role === "dispatcher");
    assert.equal(nodes["#zoneside"].querySelectorAll("button").length, role === "dispatcher" ? 3 : 1);
  }
});

const main = await readFile(new URL("../web/js/main.js", import.meta.url), "utf8");
const playbackCode = main.slice(main.indexOf("function seek(ts)"), main.indexOf("// ---------- 自动巡航"));
const liveCode = main.match(/^function returnToLive\(\) \{[\s\S]*?^}/m)[0];
test("回放暂停保留进度，继续播放和拖动使用选定时间，返回实时清除播放头", () => {
  let frame = 0, nextId = 1;
  const timers = new Map(), updates = [], selected = [];
  const app = { head: hours(6), selected: 7, track: [0, 6, 12, 18].map(h => ({ ts: hours(h), lon: h, lat: 30 })), playing: null };
  const page = vm.createContext({ app, performance: { now: () => frame }, setInterval(fn) { const id = nextId++; timers.set(id, fn); return id; }, clearInterval: id => timers.delete(id), stopTour() {}, renderRibbon() {}, renderVehicle() {}, drawTrack: () => updates.push(app.head), city: { unfollow() {}, position: p => p, select: id => selected.push(id), map: { jumpTo() {}, easeTo() {} } } });
  vm.runInContext(playbackCode + "\n" + liveCode, page);
  page.togglePlay();
  frame = 500; timers.get(app.playing)();
  assert.equal(app.head, hours(6) + 60_000);
  page.togglePlay();
  assert.equal(timers.size, 0);
  const paused = app.head;
  frame += 10_000;
  page.togglePlay();
  assert.equal(app.head, paused);
  frame += 500; timers.get(app.playing)();
  assert.equal(app.head, paused + 60_000);
  page.seek(hours(12));
  assert.equal(timers.size, 0); assert.equal(app.head, hours(12));
  page.togglePlay();
  frame += 500; timers.get(app.playing)();
  assert.equal(app.head, hours(12) + 60_000);
  page.returnToLive();
  assert.equal(timers.size, 0); assert.equal(app.head, null); assert.deepEqual(selected, [7]);
});
