import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const main = await readFile(new URL("../web/js/main.js", import.meta.url), "utf8");
const functionCode = name => {
  const match = main.match(new RegExp(`^(?:async )?function ${name}\\([^\\n]*\\) \\{[\\s\\S]*?^}`, "m"));
  assert.ok(match, name); return match[0];
};
const playback = main.slice(main.indexOf("function seek(ts)"), main.indexOf("// ---------- 自动巡航"));
function pageWithTrack(points) {
  let frame = 0, currentTimer = null;
  const app = { track: points, head: null, playing: null }, positions = [], tracks = [];
  const page = vm.createContext({ app, now: () => frame, performance: { now: () => frame },
    setInterval(fn) { currentTimer = fn; return 1; }, clearInterval() { currentTimer = null; }, stopTour() {}, renderRibbon() {},
    city: { unfollow() {}, position: p => p, setTrack: (...args) => tracks.push(args), map: { jumpTo: p => positions.push(p), easeTo: p => positions.push(p) } } });
  vm.runInContext(playback + "\n" + functionCode("drawTrack"), page);
  return { page, app, tracks, positions, tick: ms => { frame += ms; currentTimer?.(); } };
}
const point = (ts, lon = ts) => ({ ts, lon, lat: 30, speed: 30 });

test("点击和拖动时间轴限制在可用历史范围，无轨迹和非数值输入不移动播放头", () => {
  const { page, app, positions } = pageWithTrack([point(100), point(500)]);
  page.seek(0); assert.equal(app.head, 100); assert.equal(positions.at(-1).center[0], 100);
  page.seek(900); assert.equal(app.head, 500); assert.equal(positions.at(-1).center[0], 500);
  page.seek(NaN); assert.equal(app.head, 500);
  app.track = []; page.seek(200); assert.equal(app.head, 500);
});

test("末点前两秒继续播放不回跳一小时，到达末点才重新开始", () => {
  const end = 7_200_000, { page, app, tick } = pageWithTrack([point(0), point(end - 2000), point(end)]);
  page.seek(end - 2000); page.togglePlay();
  assert.equal(app.head, end - 2000);
  tick(10); assert.equal(app.head, end - 800);
  tick(10); assert.equal(app.head, end); assert.equal(app.playing, null);
  page.togglePlay(); assert.equal(app.head, end - 3_600_000);
});

test("首个历史点与零时刻都可播放，轨迹窗口前移后不会进入无点范围", () => {
  const { page, app, tick } = pageWithTrack([point(0), point(10_000)]);
  page.seek(0); page.togglePlay(); assert.equal(app.head, 0);
  tick(10); assert.equal(app.head, 1200);
  app.track = [point(5000), point(10_000)];
  tick(10); assert.equal(app.head, 5000);
});

test("回放处于超过二十分钟的数据空档时仍显示最后已知历史点", () => {
  const first = point(1000), { page, app, tracks } = pageWithTrack([first, point(7_200_000)]);
  app.head = 3_600_000; page.drawTrack();
  assert.equal(tracks.at(-1)[1].length, 0);
  assert.equal(tracks.at(-1)[2], first);
  app.head = null; page.drawTrack(); assert.equal(tracks.at(-1)[2], null);
});

test("中文进入页面先加载启用围栏再校验路线，英文进入流程保持原状", async () => {
  const enabled = { id: 1, enabled: true }, disabled = { id: 2, enabled: false };
  for (const chinese of [true, false]) {
    const calls = [], app = { view: "login" }, user = { display: "访客", role: "viewer", fleets: null };
    const page = vm.createContext({ app, basemap: chinese ? { loop: {} } : { provider: "local" },
      session: { version: 0, change() {}, check() {} }, $: () => ({ replaceChildren() {} }),
      document: { querySelectorAll: () => [] }, can: () => false, tr: (zh, en) => chinese ? zh : en,
      api: async path => { calls.push(path); return [enabled, disabled]; },
      city: { idle() {}, prepareLoop: async zones => { calls.push("prepare"); assert.deepEqual(Array.from(zones), [enabled]); } },
      go: async view => calls.push(view), fail: assert.fail, listen: () => calls.push("listen"), setInterval: () => 1,
    });
    vm.runInContext(main.match(/^const loadZones = .*$/m)[0] + "\nlet polling = null;\n" + functionCode("enter"), page);
    await page.enter(user);
    assert.deepEqual(calls, chinese ? ["zones", "prepare", "monitor", "listen"] : ["monitor", "listen"]);
  }
});
