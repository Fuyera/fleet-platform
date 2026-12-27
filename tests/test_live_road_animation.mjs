import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import { stateOf } from "../web/js/util.js";

const source = await readFile(new URL("../web/js/map.js", import.meta.url), "utf8");
const methods = ["update", "setTrack", "prepareLoop"].map(name => {
  const match = source.match(new RegExp(`^  (?:async )?${name}\\([^\\n]*\\) \\{[\\s\\S]*?^  }`, "m"));
  assert.ok(match, name); return match[0];
});
methods.push(source.match(/^  frame = \(now\) => \{[\s\S]*?^  };/m)[0]);
const KX = 111320 * Math.cos(30.25 * Math.PI / 180), KY = 111320;
const xy = ([x, y]) => [120 + x / KX, 30 + y / KY];
const metres = (a, b) => Math.hypot((a[0] - b[0]) * KX, (a[1] - b[1]) * KY);
const local = at => [(at[0] - 120) * KX, (at[1] - 30) * KY];
const near = (a, b) => assert.ok(metres(a, b) < 0.001, `${a} != ${b}`);

// Independent square road fixture. The raw simulated position only carries progress.
const loop = {
  sample(progress) {
    progress = (progress % 4000 + 4000) % 4000;
    const index = Math.floor(progress / 1000), d = progress % 1000;
    return { xy: xy([[d, 0], [1000, d], [1000 - d, 1000], [0, 1000 - d]][index]), progress, index, lo: 0, heading: [90, 0, 270, 180][index] };
  },
  locate: p => loop.sample(p[0]),
  delta: (from, to) => ((to - from + 6000) % 4000) - 2000,
  segment(from, to) {
    const delta = loop.delta(from.progress, to.progress), end = from.progress + delta;
    const corners = [];
    if (delta >= 0) for (let k = Math.floor(from.progress / 1000) * 1000 + 1000; k < end; k += 1000) corners.push(loop.sample(k).xy);
    else for (let k = Math.ceil(from.progress / 1000) * 1000 - 1000; k > end; k -= 1000) corners.push(loop.sample(k).xy);
    return [from.xy, ...corners, to.xy];
  },
  trace(points) { return points.map(p => loop.locate(p).xy); },
};
function makeCity(online = true, overrides = {}) {
  let clock = 100;
  const data = new Map();
  const context = vm.createContext({ KX, stateOf, metres, PAINT: { day: {} }, calm: false, LOGIN: { bearing: 0 },
    document: { hidden: false, documentElement: { dataset: { view: "monitor" } } }, requestAnimationFrame() {},
    performance: { now: () => clock }, point: (at, properties) => ({ at, properties }), line: (coordinates, properties) => ({ coordinates, properties }), ...overrides });
  vm.runInContext(`class City { ${methods.join("\n")} }; globalThis.city = new City();`, context);
  const city = context.city;
  Object.assign(city, { loop: online ? loop : null, unavailable: false, shown: new Map(), alerts: new Map(), theme: "day", selected: null,
    position(p) { return this.loop ? this.loop.locate(p).xy : p; },
    map: { getZoom: () => 13, getSource: () => ({}), setPaintProperty() {} }, put: (id, features) => data.set(id, features) });
  const car = progress => ({ id: 1, plate: "测试车", latest: { lon: progress, lat: 0, heading: 90, speed: 36, fixed: true, ts: clock }, status: "online" });
  return { city, data, car, tick: at => { clock = at; city.frame(at); }, setClock: at => { clock = at; } };
}
function assertOnRoad(at) {
  const [x, y] = local(at);
  assert.ok(Math.min(Math.abs(x), Math.abs(y), Math.abs(x - 1000), Math.abs(y - 1000)) < 0.001, `cut a road corner at ${x}, ${y}`);
}

test("杭州实时插值和尾迹沿道路过直角，车辆朝向采用所在路段", () => {
  const { city, data, car, tick } = makeCity();
  city.update(car(980)); city.update(car(1020));
  for (const fraction of [0.25, 0.5, 0.75, 1]) {
    tick(100 + 2150 * fraction);
    near(city.shown.get(1).at, loop.sample(980 + 40 * fraction).xy);
    assertOnRoad(city.shown.get(1).at);
  }
  assert.equal(city.shown.get(1).h, 0);
  const tail = data.get("tails")[0].coordinates;
  tail.forEach(assertOnRoad);
  assert.ok(tail.some(p => metres(p, loop.sample(1000).xy) < 0.001));
});

test("实时跟踪连接线包含道路拐点，采样帧较少也不切角", () => {
  const { city, data, car, tick } = makeCity();
  city.update(car(980)); city.update(car(1020)); city.selected = 1;
  const recent = [{ lon: 980, lat: 0, late: 0 }, { lon: 1020, lat: 0, late: 0 }];
  city.setTrack(recent, recent);
  tick(1712.5);
  const lead = data.get("lead")[0].coordinates;
  near(lead[0], loop.sample(980).xy);
  near(lead.at(-1), loop.sample(1010).xy);
  assert.ok(lead.some(p => metres(p, loop.sample(1000).xy) < 0.001));
  lead.forEach(assertOnRoad);
});

test("环线首尾衔接使用短进度，新的上报从当前画面位置继续", () => {
  const { city, car, tick, setClock } = makeCity();
  city.update(car(3990)); city.update(car(10));
  tick(1175); near(city.shown.get(1).at, loop.sample(0).xy);
  setClock(1175); city.update(car(30));
  tick(2250); near(city.shown.get(1).at, loop.sample(15).xy);
  assert.equal(city.shown.get(1).routeStep, 30);
});

test("大进度跳跃清空尾迹并落在新道路位置，不画横贯环线的跟踪线", () => {
  const { city, data, car, tick } = makeCity();
  city.update(car(100)); city.update(car(1800));
  city.selected = 1; city.tipPosition = loop.sample(100); city.tip = city.tipPosition.xy;
  tick(200);
  near(city.shown.get(1).at, loop.sample(1800).xy);
  assert.equal(city.shown.get(1).routeTail.length, 1);
  assert.equal(data.get("tails").length, 0);
  assert.equal(data.has("lead"), false);
});

test("新加坡离线模式保留原经纬度插值和航向平滑", () => {
  const { city, data, tick } = makeCity(false);
  const car = p => ({ id: 1, plate: "SG-1", status: "online", latest: { lon: p[0], lat: p[1], speed: 36, heading: 90, fixed: true } });
  const from = [103.85, 1.30], to = [103.8501, 1.3001];
  city.update(car(from)); city.update(car(to)); tick(1175);
  near(city.shown.get(1).at, [(from[0] + to[0]) / 2, (from[1] + to[1]) / 2]);
  assert.equal(city.shown.get(1).h, 90);
  assert.equal(city.shown.get(1).routeAt, undefined);
  assert.equal(data.get("tails").length, 1);
});

test("杭州道路准备将当前围栏传给路线规划校验", async () => {
  const zones = [{ id: 7, radius: 180 }], calls = [], notice = { remove() { this.removed = true; } };
  const { city } = makeCity(true, { driveLoop: async (...args) => { calls.push(args); return loop; }, el: () => notice });
  city.online = true; city.config = { loop: { nodes: [] } }; city.loop = null; city.unavailable = true;
  city.map.getContainer = () => ({ append() {} });
  await city.prepareLoop(zones);
  assert.equal(calls[0][0], city.config); assert.equal(calls[0][1], undefined); assert.equal(calls[0][2], zones);
  assert.equal(city.unavailable, false); assert.equal(notice.removed, true);
});
