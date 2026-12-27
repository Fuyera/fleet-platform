import { mapSettings } from "./basemap.js";
import { ribbon, speedLine } from "./charts.js";
import { City } from "./map.js";
import { eventsPage } from "./events.js";
import { ask, broadcast, tell } from "./forms.js";
import { fleetPage } from "./ledger.js";
import { showLogin } from "./login.js";
import { safetyPage } from "./safety.js";
import { settingsPage } from "./settings.js";
import { routeCard, tripsPage } from "./trips.js";
import { $, EN, t as tr, ago, api, byFleet, can, clock, comma, el, session, stateOf, svg } from "./util.js";
import { drawing, stop as stopDrawing, zonesView } from "./zones.js";

// Browser validation messages otherwise use the device language.
if (EN) {
  document.addEventListener("invalid", ({ target: field }) => {
    if (!(field instanceof HTMLInputElement)) return;
    const v = field.validity;
    const message = v.valueMissing ? (field.type === "file" ? "Choose a CSV file." : "Complete this field.")
      : v.tooShort ? `Use at least ${field.minLength} characters.`
      : v.rangeUnderflow ? `Enter a value of at least ${field.min}.`
      : v.rangeOverflow ? `Enter a value of at most ${field.max}.`
      : field.type === "url" ? "Enter a valid URL starting with http:// or https://."
      : field.title || "Check the format of this value.";
    field.setCustomValidity(message);
  }, true);
  document.addEventListener("input", ({ target }) => target.setCustomValidity?.(""));
}

const app = {
  cars: new Map(), alarms: [], today: null, safety: null, offset: 0,
  selected: null, archived: null, event: null, track: [], head: null, playing: null, tour: null, view: "login",
};
const now = () => Date.now() + app.offset;
const narrow = () => innerWidth <= 900;
let theme = "day";
try { if (localStorage.getItem("viot-theme") === "night") theme = "night"; } catch { /* 读不到就用日间 */ }
const basemap = await mapSettings(location.hostname, api, EN);
const city = new City("map", theme, (id) => select(id), () => stopTour(), basemap);
window.viot = { app, city }; // 便于现场排查

const fail = (e) => {
  if (!session.user || e.silent) return;
  console.error(e);
  $("#broken").hidden = false;
};
const isSafety = (a) => /^(dsm|adas|overspeed)/.test(a.kind);
const pending = () => app.alarms.filter((a) => !a.handled_at);
const loadZones = async () => { const version = session.version, zones = await api("zones"); session.check(version); app.zones = zones.filter((z) => z.enabled); if (app.view === "monitor") city.setZones(app.zones); };

function padding() {
  const none = narrow() || app.view === "login", side = app.view !== "route";
  city.setPadding(none ? { left: 0, right: 0, top: 0, bottom: 0 } : { left: side ? 316 : 380, right: side ? 356 : 40, top: 60, bottom: app.view === "monitor" ? 150 : 30 });
}

// ---------- 左侧：车队 ----------
const glyph = (key, heading, hot) => svg("svg", { viewBox: "-10 -10 20 20", class: `glyph ${key}${hot ? " hot" : ""}` }, key === "go"
  ? svg("path", { d: "M0-8L6 7Q0 3-6 7Z", transform: `rotate(${heading})` })
  : svg(key === "off" ? "circle" : "rect", key === "off" ? { r: 4.5 } : { x: -4.5, y: -4.5, width: 9, height: 9, rx: 2 }));

function renderFleet() {
  const cars = [...app.cars.values()], states = cars.map((c) => stateOf(c).key);
  const count = (k) => states.filter((s) => s === k).length;
  $("#moving").textContent = count("go");
  $("#summary").textContent = EN
    ? [`${cars.length} total`, count("stop") && `${count("stop")} idling`, count("park") && `${count("park")} parked`,
      count("waiting") && `${count("waiting")} pending`, count("off") && `${count("off")} offline`].filter(Boolean).join(" · ")
    : [`在册 ${cars.length} 辆`, count("stop") && `停车等候 ${count("stop")}`, count("park") && `停靠 ${count("park")}`, count("waiting") && `待定位 ${count("waiting")}`, count("off") && `未在线 ${count("off")}`].filter(Boolean).join("，");
  const word = $("#find").value.trim().toLowerCase(), box = $("#cars"), groups = byFleet(cars);
  const hot = new Set(pending().filter((a) => isSafety(a) && a.last_at > now() - 600_000).map((a) => a.vehicle_id));
  for (const group of [...box.children]) {
    const list = groups.get(group.dataset.name);
    if (!list) { group.remove(); continue; }
    const ids = new Set(list.map((c) => String(c.id)));
    for (const row of [...group.lastChild.children]) if (!ids.has(row.dataset.id)) row.remove();
  }
  for (const [name, list] of groups) {
    let g = [...box.children].find((n) => n.dataset.name === name);
    if (!g) {
      g = el("details", { open: true }, el("summary", {}, el("span", { textContent: name }), el("b")), el("ul"));
      g.dataset.name = name;
      box.append(g);
    }
    let seen = 0;
    for (const c of list) {
      let li = g.lastChild.querySelector(`[data-id="${c.id}"]`);
      if (!li) {
        li = el("li", {}, el("button", { type: "button", onclick: () => select(c.id) }, el("i"), el("strong"), el("span", { className: "num" }), el("small")));
        li.dataset.id = c.id;
        g.lastChild.append(li);
      }
      const s = stateOf(c), [icon, plate, speed, small] = li.firstChild.children;
      icon.replaceChildren(glyph(s.key, c.latest?.heading ?? 0, hot.has(c.id)));
      plate.textContent = c.plate;
      speed.textContent = s.key === "go" ? Math.round(c.latest.speed) : s.text;
      speed.classList.toggle("text", s.key !== "go");
      small.textContent = [c.driver, c.latest?.road].filter(Boolean).join(tr("，", " · ")) || c.phone;
      li.firstChild.setAttribute("aria-current", c.id === app.selected);
      li.hidden = word && ![c.plate, c.driver, c.latest?.road, c.phone].some((t) => t?.toLowerCase().includes(word));
      seen += !li.hidden;
    }
    g.hidden = !seen;
    g.querySelector("b").textContent = `${list.filter((c) => stateOf(c).key === "go").length} / ${list.length}`;
  }
}
function renderFacts() {
  if (!app.today) return;
  const all = Object.values(app.today.cars), sum = (k) => all.reduce((a, c) => a + c[k], 0);
  $("#facts").replaceChildren(...[[tr("今日里程", "Distance today"), comma(sum("km")), tr("公里", "km")], [tr("行驶时长", "Drive time"), comma(sum("hours")), tr("小时", "h")], [tr("安全事件", "Safety events"), app.today.marks.length, tr("起", "")]]
    .map(([k, v, u]) => el("div", {}, el("dt", { textContent: k }), el("dd", {}, el("b", { textContent: v }), ` ${u}`))));
}

// ---------- 右侧 ----------
const source = (kind) => (/^dsm/.test(kind) ? tr("驾驶员监测", "Driver monitoring") : /^adas/.test(kind) ? tr("前向辅助", "Driver assistance") : /^(overspeed|tired|idle|energy|cold|offline|zone)/.test(kind) ? tr("平台判断", "Platform rule") : tr("车载终端", "Telematics unit"));
/** 和车速有关的告警才画前后车速。 */
const byDriving = (a) => /^(dsm|adas|overspeed|tired|zone\d+_speed)/.test(a.kind);
const spoken = {
  dsm_1: tr("您已疲劳，请尽快到安全地点停车休息", "Please pull over somewhere safe and take a break."),
  dsm_2: tr("行车途中请勿接打电话", "Please put your phone away while driving."),
  dsm_3: tr("行车途中请勿抽烟", "Please do not smoke while driving."),
  dsm_4: tr("请注意观察前方路况", "Keep your eyes on the road."),
  adas_3: tr("请与前车保持安全距离", "Please leave more space behind the vehicle ahead."),
  adas_1: tr("请减速，注意前方车辆", "Slow down and watch the vehicle ahead."),
  adas_2: tr("请保持在车道内行驶", "Please stay in your lane."),
  overspeed: tr("您已超速，请减速行驶", "You are over the speed limit. Please slow down."),
};

function eventRow(a) {
  return el("li", {}, el("button", { type: "button", className: `event${a.level === tr("严重", "Critical") ? " serious" : ""}`, onclick: () => openEvent(a) },
    el("strong", { textContent: a.title }), el("time", { textContent: ago(a.started_at, now()) }),
    el("span", { textContent: [a.driver, a.plate].filter(Boolean).join(tr("，", " · ")) }),
    el("small", { textContent: [a.road, a.detail, a.count > 1 && tr(`连续 ${a.count} 次`, `${a.count} occurrences`), a.late && tr("断网期间，补传", "Synced after reconnecting"), a.handled_at && tr(`已处理：${a.result}`, a.result)].filter(Boolean).join(tr("，", " · ")) })));
}
function renderEvents() {
  const list = pending(), box = $("#right"), top = box.dataset.mode === "events" ? box.querySelector(".scroll")?.scrollTop : 0;
  box.dataset.mode = "events";
  const recent = app.done ?? [];
  box.replaceChildren(
    el("div", { className: "sheet-head" }, el("h2", { textContent: tr("待处理告警", "Pending alerts") }), el("b", { className: list.length ? "badge" : "badge zero", textContent: list.length })),
    el("div", { className: "scroll" },
      list.length ? el("ul", { className: "events" }, list.map(eventRow)) : el("p", { className: "empty", textContent: tr("都处理完了。新告警会出现在这里。", "All caught up. New alerts will appear here.") }),
      recent.length ? [el("h3", { className: "sub", textContent: tr("最近处理", "Recently handled") }), el("ul", { className: "events done" }, recent.slice(0, 12).map(eventRow))] : null));
  box.querySelector(".scroll").scrollTop = top;
}

function openEvent(a) {
  return select(a.vehicle_id, { event: a }).catch(fail);
}
async function renderEventBody(a, box) {
  const from = a.started_at - 150_000, data = await api(`vehicles/${a.vehicle_id}/track?start=${from}&end=${a.started_at + 90_000}`);
  if (app.event !== a || !box.isConnected) return;
  const c = app.cars.get(a.vehicle_id) ?? app.archived;
  if (app.archived) city.setTrack(data.points, data.points);
  const chart = data.points.length > 2 ? speedLine(data.points, { limit: c.speed_limit, at: a.started_at }) : el("p", { className: "quiet", textContent: tr("事件前后没有足够的位置数据", "Not enough GPS data around this event.") });
  box.querySelector(".chart").replaceChildren(chart);
}

function renderArchivedEvent(c, a) {
  const box = $("#right");
  box.dataset.mode = "history";
  box.replaceChildren(
    el("div", { className: "sheet-head" }, el("div", {}, el("h2", { textContent: c.plate }),
      el("p", { className: "quiet", textContent: [a.driver, c.fleet, c.active ? tr("历史告警", "Past alert") : tr("已停用，历史告警", "Past alert on an inactive vehicle")].filter(Boolean).join(tr("，", " · ")) })),
      el("button", { type: "button", className: "close", textContent: tr("返回", "Back"), onclick: deselect })),
    el("div", { className: "scroll" }, eventCard(a)));
}
function eventCard(a) {
  const error = el("p", { className: "error", role: "alert" });
  const note = el("input", { placeholder: tr("备注（可不填）", "Optional note"), maxLength: 200, "aria-label": tr("备注", "Note") });
  const handle = async (result) => {
    try {
      await api(`alarms/${a.id}/handle`, { result, note: note.value });
      if (app.event === a) returnToLive();
      await loadAlarms();
    }
    catch (e) { error.textContent = e.message; }
  };
  const box = el("section", { className: `card${a.level === tr("严重", "Critical") ? " serious" : ""}` },
    el("div", { className: "row" }, el("h3", { textContent: a.title }), el("span", { className: "level", textContent: a.level })),
    el("p", { textContent: [clock(a.started_at, true), a.road, a.speed !== null && `${tr("车速 ", "")}${Math.round(a.speed)} km/h`].filter(Boolean).join(tr("，", " · ")) }),
    el("p", { className: "quiet", textContent: `${tr("来源：", "Source · ")}${source(a.kind)}${a.late ? tr("。发生在断网期间，联网后补传", ". Recorded offline and synced later.") : ""}` }),
    a.detail && el("p", { textContent: a.detail }),
    byDriving(a) && el("div", { className: "chart" }),
    a.handled_at
      ? el("p", { textContent: EN ? [clock(a.handled_at), a.handler, a.result, a.note].filter(Boolean).join(" · ") : `${clock(a.handled_at)} ${a.handler || "已"}处理：${a.result}${a.note ? `。${a.note}` : ""}` })
      : can("dispatcher") && el("div", { className: "handle" }, note, el("div", { className: "choices" }, [tr("属实", "Confirmed"), tr("误报", "False alarm"), tr("忽略", "Dismissed"), tr("已解决", "Resolved")].map((r) => el("button", { type: "button", textContent: r, onclick: () => handle(r) })))),
    error);
  if (byDriving(a)) renderEventBody(a, box).catch(fail);
  return box;
}

/** 车辆详情只建一次骨架，之后各块单独刷新，输入框和滚动位置不会被打断。 */
function renderVehicle() {
  const c = app.cars.get(app.selected), box = $("#right");
  box.dataset.mode = "vehicle";
  const input = el("input", { placeholder: tr("让车上终端播报的文字", "Message for the driver"), maxLength: 100, "aria-label": tr("播报文字", "Voice message"), required: true });
  if (app.event) input.value = spoken[app.event.kind] ?? "";
  box.replaceChildren(
    el("div", { className: "sheet-head" }, el("div", {}, el("h2", { textContent: c.plate }), el("p", { className: "quiet", textContent: [c.driver, c.fleet].filter(Boolean).join(tr("，", " · ")) }), el("p", { className: "quiet", textContent: c.model })),
      el("button", { type: "button", className: "close", textContent: tr("返回", "Back"), onclick: () => deselect() })),
    el("div", { className: "scroll" },
      app.event && eventCard(app.event),
      el("div", { className: "speed" }, el("b", { id: "v-speed" }), el("span", { textContent: "km/h" }), el("p", { id: "v-where" })),
      el("div", { id: "v-line" }),
      el("dl", { id: "v-values" }),
      can("dispatcher") && el("h3", { className: "sub", textContent: tr("语音提醒司机", "Voice message to driver") }),
      can("dispatcher") && el("form", { className: "say", onsubmit: async (e) => { e.preventDefault(); if (await command({ kind: "text", text: input.value })) input.value = ""; } }, input, el("button", { className: "primary", textContent: tr("播报", "Send") })),
      el("p", { className: "error", id: "v-error", role: "alert" }),
      el("ul", { id: "v-commands" }),
      el("h3", { className: "sub", textContent: tr("车况诊断", "Vehicle diagnostics") }), el("ul", { id: "v-findings" }),
      el("h3", { className: "sub", textContent: tr("今日告警", "Today’s alerts") }), el("ul", { id: "v-events", className: "events" })));
  updateVehicle();
  loadSide().catch(fail);
}
function updateVehicle() {
  const c = app.cars.get(app.selected), l = c?.latest;
  if (!c || !$("#v-speed")) return;
  const s = stateOf(c), day = app.today?.cars[c.id];
  $("#v-speed").textContent = l?.fixed ? Math.round(l.speed) : "—";
  $("#v-where").textContent = [s.text, l?.road].filter(Boolean).join(tr("，", " · "));
  if (!l) return;
  $("#v-speed").parentNode.classList.toggle("stale", s.key === "off");
  $("#v-speed").nextSibling.textContent = s.key === "off" ? tr("km/h，断开前", "km/h before disconnect") : "km/h";
  const meter = (v, low) => { const m = el("span", { className: `meter${v < low ? " low" : ""}` }, el("i")); m.firstChild.style.width = `${v}%`; return m; };
  const rows = [
    [tr("今日里程", "Distance today"), day ? `${day.km.toFixed(0)} ${tr("公里", "km")}` : tr("无", "—")], [tr("今日行驶", "Drive time"), day ? `${day.hours.toFixed(1)} ${tr("小时", "h")}` : tr("无", "—")],
    l.soc !== null ? [tr("剩余电量", "Battery"), `${l.soc}%`, meter(l.soc, 20)] : [tr("剩余油量", "Fuel"), l.fuel === null ? tr("终端未报", "No data") : `${l.fuel.toFixed(0)} ${tr("升", "L")}`],
    l.temp !== null && [tr("车厢温度", "Cargo temp."), `${l.temp} ${tr("℃", "°C")}`], [tr("总里程", "Odometer"), l.mileage === null ? tr("终端未报", "No data") : `${comma(l.mileage)} ${tr("公里", "km")}`],
    [tr("网络信号", "Signal"), l.signal === null ? tr("终端未报", "No data") : `${l.signal} / 31`], [tr("定位卫星", "Satellites"), l.fixed ? `${l.satellites ?? 0}${tr(" 颗", "")}` : tr("未定位", "No fix")],
    [tr("最近上报", "Last update"), clock(c.last_seen, true)],
  ].filter(Boolean);
  $("#v-values").replaceChildren(...rows.map(([k, v, extra]) => el("div", {}, el("dt", { textContent: k }), el("dd", {}, v, extra))));
  const recent = app.track.filter((p) => p.ts > now() - 600_000);
  $("#v-line").replaceChildren(...(recent.length > 4 ? [speedLine(recent, { limit: c.speed_limit })] : []));
}
const STATUS = { sent: tr("等待应答", "Pending"), done: tr("终端已执行", "Delivered"), rejected: tr("终端拒绝", "Rejected"), unknown: tr("结果未知", "Unknown") };
async function loadSide() {
  const id = app.selected;
  if (!id || app.archived) return;
  const version = session.version;
  const [found, sent, all] = await Promise.all([api(`vehicles/${id}/diagnosis`), api(`vehicles/${id}/commands`), api(`alarms?todo=false&vehicle_id=${id}`)]);
  session.check(version);
  if (id !== app.selected || !$("#v-findings")) return;
  $("#v-findings").replaceChildren(...found.map((f) => el("li", { className: `finding ${{ 严重: "serious", 一般: "warn", 提示: "info", 正常: "good", Critical: "serious", Warning: "warn", Info: "info", Normal: "good" }[f.level]}` }, el("strong", { textContent: f.title }), el("p", { textContent: EN ? [f.basis, f.advice].filter(Boolean).map((s) => /[.!?]$/.test(s) ? s : s + ".").join(" ") : `${f.basis}。${f.advice}。` }))));
  $("#v-commands").replaceChildren(...sent.slice(0, 4).map((c) => el("li", {}, el("time", { textContent: clock(c.created_at) }), el("span", { textContent: c.kind === "text" ? c.text : tr("查询位置", "Location request") }), el("em", { className: c.status, textContent: STATUS[c.status] }))));
  const mine = all.filter((a) => a.started_at >= (app.today?.start ?? 0));
  $("#v-events").replaceChildren(...(mine.length ? mine.map(eventRow) : [el("li", { className: "quiet", textContent: tr("今天没有告警", "No alerts today") })]));
}
async function command(body) {
  if (app.archived || !app.cars.has(app.selected)) return false;
  const error = $("#v-error"), button = $(".say .primary");
  if (button.disabled) return false;
  error.textContent = "";
  button.disabled = true;
  try { await api(`vehicles/${app.selected}/commands`, body); await loadSide(); return true; }
  catch (e) { error.textContent = e.message; return false; }
  finally { button.disabled = false; }
}

// ---------- 选车 ----------
let selectionRequest = 0;
async function select(id, { event = null, fly = true, touring = false } = {}) {
  const request = ++selectionRequest, version = session.version;
  let c = app.cars.get(id), archived = false;
  if (!c && event) {
    c = await api(`vehicles/${id}`);
    session.check(version);
    if (request !== selectionRequest) return;
    archived = true;
  }
  if (!c) return;
  if (!touring) stopTour();
  if (app.view !== "monitor") go("monitor");
  stopPlay();
  const same = app.selected === id;
  const head = event && event.started_at >= app.today?.start ? event.started_at : null;
  Object.assign(app, { selected: id, archived: archived ? c : null, event, head });
  if (!same) { app.track = []; app.truncated = false; city.setTrack([], []); }
  city.select(archived ? null : id, fly && event?.lat == null);
  if (event?.lat != null) city.goto(event.lon, event.lat);
  if (archived) renderArchivedEvent(c, event);
  else renderVehicle();
  renderFleet(); renderRibbon();
  if (narrow()) window.scrollTo(0, 0);
  else $(`#cars [data-id="${id}"]`)?.scrollIntoView({ block: "nearest" });
  await loadTrack().catch(fail);
}
function deselect() {
  selectionRequest++;
  stopPlay();
  Object.assign(app, { selected: null, archived: null, event: null, track: [], head: null });
  city.home();
  renderFleet(); renderEvents(); renderRibbon();
}
function returnToLive() {
  if (app.archived) return deselect();
  stopPlay();
  app.head = app.event = null;
  drawTrack(); renderVehicle(); renderRibbon(); city.select(app.selected);
}
let trackRequest = 0;
async function loadTrack() {
  const id = app.selected, start = app.today?.start;
  if (!id || app.archived || start == null) return;
  const request = ++trackRequest, version = session.version;
  const { points, truncated } = await api(`vehicles/${id}/track?start=${start}&end=${Math.ceil(now())}`);
  session.check(version);
  if (request !== trackRequest || id !== app.selected || start !== app.today.start) return;
  // 在请求往返期间，实时推送可能已经带来了更新的位置。
  const last = points.at(-1)?.ts ?? start - 1;
  app.track = points.concat(app.track.filter((p) => p.ts > last && p.ts >= start));
  app.truncated = truncated;
  drawTrack(); renderRibbon(); updateVehicle();
}
/** 播放头左边最近 20 分钟画成浓线，其余为全天淡线。 */
function drawTrack() {
  const at = app.head ?? now(), recent = app.track.filter((p) => p.ts <= at && p.ts > at - 1_200_000);
  city.setTrack(app.track, recent, app.head != null ? app.track.findLast((p) => p.ts <= at) ?? null : null);
}

// ---------- 时间轴 ----------
let moveHead;
function renderRibbon(cursorOnly = false) {
  if (!app.today) return;
  const c = app.cars.get(app.selected), { start, slots, marks } = app.today, head = $("#ribbon .ribbon-head");
  const play = head.querySelector(".play");
  if (c) {
    const p = app.head != null && app.track.findLast((q) => q.ts <= app.head);
    head.children[0].textContent = app.truncated ? tr("最近 2 万点", "Last 20,000 points") : tr("今日行程", "Today’s trips");
    head.children[1].textContent = p ? `${clock(p.ts, true)}${tr("，", " · ")}${Math.round(p.speed)} km/h${p.late ? tr("，补传", " · Synced") : ""}` : app.track.length ? tr("拖动时间轴回看车辆位置", "Drag to see past positions") : tr("暂无轨迹", "No GPS history");
    if (play.dataset.for !== `${c.id}${!!app.playing}${app.head != null}`) {
      play.dataset.for = `${c.id}${!!app.playing}${app.head != null}`;
      play.replaceChildren(el("button", { type: "button", textContent: app.playing ? tr("暂停", "Pause") : tr("回放", "Replay"), onclick: togglePlay }),
        app.head != null ? el("button", { type: "button", textContent: tr("回到实时", "Go live"), onclick: returnToLive }) : "");
    }
    play.firstChild.disabled = app.track.length < 2;
    if (cursorOnly && moveHead) return moveHead(app.head);
    moveHead = ribbon($("#ribbon .plot"), { start, now: now(), area: app.track.map((q) => [q.ts, q.speed]), top: Math.max(90, c.speed_limit + 10), unit: "km/h", head: app.head,
      marks: marks.filter((m) => m.vehicle_id === c.id), onSeek: seek, onMark: openMark });
  } else {
    head.children[0].textContent = tr("今日出车", "Fleet activity today");
    head.children[1].textContent = tr("每 10 分钟内行驶过的车辆数，三角标记安全事件", "Vehicles moving per 10 min. Triangles mark safety events.");
    play.dataset.for = ""; play.replaceChildren();
    ribbon($("#ribbon .plot"), { start, now: now(), stepped: true, area: slots.map((n, i) => [Math.min(now(), start + (i + 0.5) * 600_000), n]),
      top: Math.max(8, app.cars.size * 1.05), unit: tr("辆在行驶", "moving"), marks, onMark: openMark });
  }
}
async function openMark(m) {
  try {
    const list = await api(`alarms?todo=false&vehicle_id=${m.vehicle_id}`), a = list.find((x) => x.id === m.id);
    if (a) openEvent(a);
  } catch (e) { fail(e); }
}
function seek(ts) {
  if (!app.track.length || !Number.isFinite(ts)) return;
  stopPlay();
  stopTour();
  city.unfollow();
  app.head = Math.max(app.track[0].ts, Math.min(app.track.at(-1).ts, ts));
  drawTrack(); renderRibbon(true);
  const p = app.track.findLast((q) => q.ts <= app.head);
  if (p) city.map.jumpTo({ center: city.position([p.lon, p.lat]) });
}
function togglePlay() {
  if (app.playing) return stopPlay(), renderRibbon();
  if (app.track.length < 2) return;
  stopTour();
  const first = app.track[0].ts, end = app.track.at(-1).ts;
  if (app.head == null || !Number.isFinite(app.head) || app.head >= end) app.head = Math.max(first, end - 3_600_000);
  else app.head = Math.max(first, app.head);
  city.unfollow();
  city.map.jumpTo({ zoom: 14.2, pitch: 50 });
  let lastFrame = performance.now();
  app.playing = setInterval(() => {
    const frame = performance.now(), last = app.track.at(-1)?.ts;
    if (last == null) return stopPlay(), renderRibbon();
    app.head = Math.max(app.track[0].ts, Math.min(last, app.head + (frame - lastFrame) * 120)); // 每秒推进两分钟
    lastFrame = frame;
    const p = app.track.findLast((q) => q.ts <= app.head);
    if (!p || app.head >= last) stopPlay();
    drawTrack(); renderRibbon(true);
    if (p) city.map.easeTo({ center: city.position([p.lon, p.lat]), duration: 90, easing: (t) => t });
  }, 50);
  renderRibbon();
}
function stopPlay() { clearInterval(app.playing); app.playing = null; }

// ---------- 自动巡航 ----------
function stopTour() {
  clearInterval(app.tour); app.tour = null;
  $("#tour").setAttribute("aria-pressed", "false");
}
$("#tour").onclick = () => {
  if (app.tour) return stopTour();
  if (app.view !== "monitor") go("monitor");
  let n = 0;
  const next = () => {
    n += 1;
    if (n % 4 === 0) return deselect();
    const moving = [...app.cars.values()].filter((c) => stateOf(c).key === "go" && c.latest.speed > 25 && c.id !== app.selected);
    const hot = pending().filter((a) => isSafety(a) && moving.some((c) => c.id === a.vehicle_id))[n % 3];
    const c = hot ? app.cars.get(hot.vehicle_id) : moving[Math.floor(Math.random() * moving.length)];
    if (c) select(c.id, { touring: true });
  };
  $("#tour").setAttribute("aria-pressed", "true");
  app.tour = setInterval(next, 13_000);
  next();
};

// ---------- 页面 ----------
async function go(view) {
  stopTour();
  stopPlay();
  if (app.view === "zones") stopDrawing(city);
  if (app.view === "route") city.setRoute([]);
  app.view = view;
  document.documentElement.dataset.view = view;
  for (const b of document.querySelectorAll("nav button")) b.setAttribute("aria-current", b.dataset.go === view ? "page" : "false");
  if (narrow()) $(`nav [data-go="${view}"]`)?.scrollIntoView({ inline: "center", block: "nearest" });
  const page = $("#page"), onMap = ["monitor", "zones", "route"].includes(view);
  page.hidden = onMap;
  if (onMap) { page.replaceChildren(); city.map.resize(); padding(); }
  if (view === "monitor") { city.setZones(app.zones ?? []); city.veil(app.selected !== null); renderRibbon(); return; }
  if (view === "zones") { if (app.selected) deselect(); city.veil(true); }
  if (view !== "route") await renderPage(true);
}
async function renderPage(fresh) {
  const version = session.version;
  if (app.view === "safety") {
    const safety = await api("safety");
    session.check(version);
    app.safety = safety;
    const log = await api("alarms?todo=false");
    session.check(version);
    if (app.view === "safety") safetyPage($("#page"), app, log.filter(isSafety), { select, openEvent, now });
  } else if (app.view === "fleet") await fleetPage($("#page"), app, { select, now, refresh });
  else if (app.view === "events") await eventsPage($("#page"), app, { openEvent, now, fresh, changed: loadAlarms });
  else if (app.view === "trips") await tripsPage($("#page"), app, { now, openRoute });
  else if (app.view === "settings") await settingsPage($("#page"), app, { rebrand });
  else if (app.view === "zones") { await zonesView(app, city, { select, now }, fresh); await loadZones(); }
  session.check(version);
  if (fresh && !$("#page").hidden) { $("#page").scrollTop = 0; $("#page").focus({ preventScroll: true }); }
}
$("nav").onclick = (e) => e.target.dataset.go && go(e.target.dataset.go).catch(fail);

async function openRoute(t) {
  const version = session.version;
  if (city.unavailable) return tell(tr("行车路线暂不可用", "Route unavailable"));
  const { path: rawPath } = await api(`route?vehicle_id=${t.vehicle_id}&start=${t.start_ts}&end=${t.end_ts}`);
  session.check(version);
  const path = city.loop ? city.loop.trace(rawPath) : rawPath;
  if (path.length < 2) return tell(tr("这段行程没有路线", "Route unavailable"), tr("原始轨迹可能已经清理。", "GPS history may have expired."));
  await go("route");
  session.check(version);
  routeCard($("#routecard"), t, () => go("trips").catch(fail));
  city.setRoute(path, [`${clock(t.start_ts)} ${tr("出发", "Departure")}`, t.going ? `${clock(t.end_ts)} ${tr("到这里", "Latest position")}` : `${clock(t.end_ts)} ${tr("到达", "Arrival")}`]);
  city.fit(path, 60);
}

function toast(a) {
  const box = $("#toast"), card = el("button", { type: "button", onclick: () => { card.remove(); openEvent(a); } },
    el("strong", { textContent: a.title }), el("span", { textContent: [a.driver, a.plate, a.road].filter(Boolean).join(tr("，", " · ")) }), el("em", { textContent: tr("查看", "View") }));
  box.replaceChildren(card);
  setTimeout(() => card.remove(), 9000);
}

// ---------- 数据 ----------
async function loadAlarms() {
  const version = session.version;
  const [todo, all] = await Promise.all([api("alarms"), api("alarms?todo=false")]);
  session.check(version);
  app.alarms = todo;
  app.done = all.filter((a) => a.handled_at).sort((a, b) => b.handled_at - a.handled_at);
  if (!app.selected) renderEvents();
  renderFleet();
}
async function refresh(reconnected = false) {
  const version = session.version;
  const data = await api("overview");
  session.check(version);
  app.offset = data.now - Date.now();
  $("#demo").hidden = !data.demo || !can("dispatcher");
  if (EN) $("#demo-label").hidden = !data.demo || can("dispatcher");
  const known = new Set(data.vehicles.map((c) => c.id));
  if (reconnected || [...app.cars.keys()].some((id) => !known.has(id))) {
    if (app.selected && !app.archived && !known.has(app.selected)) deselect();
    app.cars.clear();
    city.shown.clear();
    $("#cars").replaceChildren();
  }
  for (const c of data.vehicles) { app.cars.set(c.id, c); city.update(c); }
  const dayChanged = await loadToday();
  session.check(version);
  await loadAlarms();
  session.check(version);
  renderFacts(); renderRibbon();
  if (app.selected) {
    if (reconnected && !dayChanged) await loadTrack();
    session.check(version);
    updateVehicle();
    await loadSide();
  }
  if (reconnected) await loadZones();
  session.check(version);
  // 正在画围栏、填表单或勾选时不重画，免得打断
  const busy = $("#dialog").open || drawing() || $("#page").contains(document.activeElement) && document.activeElement.matches("input, select");
  if (!busy && (["fleet", "zones"].includes(app.view) || (app.view === "safety" && (reconnected || dayChanged)))) await renderPage();
  $("#broken").hidden = connected;
}
async function loadToday() {
  const version = session.version;
  const today = await api("today");
  session.check(version);
  if (today.start < app.today?.start) return false;
  const changed = today.start !== app.today?.start;
  app.today = today;
  if (changed && app.selected && !app.archived) {
    stopPlay();
    app.head = null;
    app.track = [];
    city.setTrack([], []);
    await loadTrack();
  }
  return changed;
}
let alarmTimer = null, fleetTimer = null, trackTimer = null, zoneTimer = null, connected = false, stream = null;
function scheduleTrack(id) {
  if (id !== app.selected) return;
  clearTimeout(trackTimer);
  trackTimer = setTimeout(() => {
    if (app.selected === id) loadTrack().catch(fail);
  }, 300);
}
function listen() {
  stream = new EventSource("/api/stream");
  const mine = stream, version = session.version, current = () => mine === stream && version === session.version;
  stream.addEventListener("bye", () => { if (current()) session.onLost(); });
  stream.addEventListener("zone", () => {
    if (current() && app.view === "zones") zoneTimer ??= setTimeout(() => { zoneTimer = null; if (current() && !drawing()) renderPage().catch(fail); }, 1000);
  });
  stream.onopen = () => { if (current()) { connected = true; refresh(true).catch(fail); } };
  stream.onerror = () => {
    if (!current()) return;
    connected = false;
    $("#broken").hidden = false;
    if (mine.readyState === EventSource.CLOSED) setTimeout(() => { if (mine === stream) listen(); }, 3000);
  };
  stream.addEventListener("vehicle", (e) => {
    if (!current()) return;
    const c = JSON.parse(e.data), old = app.cars.get(c.id);
    app.cars.set(c.id, c);
    if (c.latest?.ts !== old?.latest?.ts || c.status !== old?.status || c.latest?.fixed !== old?.latest?.fixed) city.update(c);
    fleetTimer ??= setTimeout(() => { fleetTimer = null; if (current()) renderFleet(); }, 500);
    if (c.id !== app.selected || !c.latest) return;
    const last = app.track.at(-1);
    if (c.latest.fixed && c.latest.ts >= app.today?.start && (!last || c.latest.ts > last.ts)) {
      if (last && c.latest.ts - last.ts > 20_000) scheduleTrack(c.id);
      app.track.push({ ...c.latest, late: 0 });
      if (!app.head) drawTrack();
      if (!app.playing) renderRibbon();
    }
    updateVehicle();
  });
  stream.addEventListener("track", (e) => { if (current()) scheduleTrack(JSON.parse(e.data).vehicle_id); });
  stream.addEventListener("alarm", (e) => {
    if (!current()) return;
    const a = JSON.parse(e.data);
    if (a.id && a.level) {
      city.alert(a.vehicle_id);
      if (a.level === tr("严重", "Critical")) api(`alarms?todo=true&vehicle_id=${a.vehicle_id}`).then((l) => { if (!current()) return; const f = l.find((x) => x.id === a.id); if (f) toast(f); }).catch(fail);
    }
    alarmTimer ??= setTimeout(async () => {
      alarmTimer = null;
      if (!current()) return;
      try {
        await Promise.all([loadAlarms(), loadToday()]);
        session.check(version);
        renderFacts();
        if (!app.playing) renderRibbon();
        if (app.selected) await loadSide();
        if (app.view === "safety") await renderPage();
      } catch (err) { fail(err); }
    }, 300);
  });
  stream.addEventListener("command", () => { if (current()) loadSide().catch(fail); });
}

// ---------- 顶栏和对话框 ----------
function showTheme(t) {
  document.documentElement.dataset.theme = t;
  $("#theme").textContent = t === "day" ? tr("夜间模式", "Dark mode") : tr("日间模式", "Light mode");
}
function setTheme(t) {
  showTheme(t);
  city.setTheme(t);
  try { localStorage.setItem("viot-theme", t); } catch { /* 存不了就每次用日间 */ }
}
$("#theme").onclick = () => setTheme(document.documentElement.dataset.theme === "day" ? "night" : "day");
$("#full").onclick = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen());
document.addEventListener("fullscreenchange", () => ($("#full").textContent = document.fullscreenElement ? tr("退出全屏", "Exit full screen") : tr("全屏", "Full screen")));
const scenes = $("#scenes"), openScenes = (on) => { scenes.hidden = !on; $("#demo").setAttribute("aria-expanded", on); };
const mine = $("#mine"), openMine = (on) => { mine.hidden = !on; $("#me").setAttribute("aria-expanded", on); };
$("#demo").onclick = () => { stopTour(); openMine(false); $(".error", scenes).textContent = ""; openScenes(scenes.hidden); };
$("#me").onclick = () => { openScenes(false); openMine(mine.hidden); };
mine.addEventListener("click", (e) => { if (e.target.matches("button")) openMine(false); });
document.addEventListener("pointerdown", (e) => { if (!e.target.closest(".menu")) { openScenes(false); openMine(false); } });
$("#broadcast").onclick = () => broadcast([...app.cars.values()]);
$("#password").onclick = () => ask({ title: tr("修改密码", "Change password"), intro: tr("改完后，这个账号在其他电脑上的登录会失效。", "Changing your password signs you out on other devices."), fields: [
  { name: "old", label: tr("现在的密码", "Current password"), type: "password", required: true }, { name: "new", label: tr("新密码", "New password"), type: "password", required: true, attrs: { minLength: 8 }, hint: tr("至少 8 位", "At least 8 characters") }],
  save: async (v) => { await api("me/password", v); setTimeout(() => tell(tr("密码已修改", "Password changed"))); } });
$("#logout").onclick = async () => {
  const version = session.version;
  await api("logout", {}).catch(() => {});
  if (version === session.version) session.onLost();
};
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || $("#dialog").open || app.view === "login") return;
  stopTour();
  if (!scenes.hidden || !mine.hidden) { openScenes(false); openMine(false); }
  else if (drawing()) return;
  else if (app.view === "route") go("trips");
  else if (app.view !== "monitor") go("monitor");
  else if (app.selected) deselect();
});
scenes.addEventListener("click", async (e) => {
  const scene = e.target.dataset.scene;
  if (!scene) return;
  $(".error", scenes).textContent = "";
  try {
    const { vehicle_id } = await api("demo", { scene, vehicle_id: app.selected });
    openScenes(false);
    if (scene === "tunnel") select(vehicle_id);
  } catch (err) { $(".error", scenes).textContent = err.message; }
});
$("#find").oninput = renderFleet;
setInterval(() => ($("#clock").textContent = clock(now(), true)), 500);
let sized = null;
addEventListener("resize", () => { clearTimeout(sized); sized = setTimeout(() => { padding(); renderRibbon(); }, 120); });

function rebrand(name) {
  document.title = name;
  $("#top h1").textContent = name;
}

// ---------- 登录 ----------
let polling = null;
async function enter(user) {
  session.change(user);
  $("#login").hidden = true;
  $("#login").replaceChildren();
  $("#me").textContent = user.display;
  $("#mine p").textContent = `${{ admin: tr("管理员", "Administrator"), dispatcher: tr("调度员", "Dispatcher"), viewer: tr("只读", "Read-only") }[user.role]}${tr("，", " · ")}${user.fleets ? user.fleets.join(tr("、", ", ")) : tr("全部车队", "All fleets")}`;
  for (const n of document.querySelectorAll("[data-need]")) n.hidden = !can(n.dataset.need);
  city.idle(false);
  if (basemap?.loop) {
    await loadZones();
    await city.prepareLoop(app.zones);
  }
  go("monitor").catch(fail);
  listen();
  polling = setInterval(() => refresh().catch(fail), 20_000);
}
/** 退出、被停用或登录过期：清掉页面上的数据，回到登录页。 */
async function leave() {
  if (app.view === "login") return;
  stopTour(); stopPlay();
  stream?.close(); stream = null; connected = false;
  clearInterval(polling);
  for (const timer of [alarmTimer, fleetTimer, trackTimer, zoneTimer]) clearTimeout(timer);
  alarmTimer = fleetTimer = trackTimer = zoneTimer = null;
  selectionRequest++; trackRequest++;
  if (app.view === "zones") stopDrawing(city);
  if ($("#dialog").open) $("#dialog").close();
  session.change(null);
  Object.assign(app, { cars: new Map(), alarms: [], done: [], zones: [], today: null, safety: null, selected: null, archived: null, event: null, track: [], head: null });
  city.clear();
  for (const id of ["#cars", "#right", "#page", "#zonelist", "#zoneside", "#routecard", "#toast", "#facts"]) $(id).replaceChildren();
  $("#find").value = "";
  $("#tip").hidden = true;
  for (const id of ["#dialog", "#tip", "#moving", "#summary", "#ribbon .plot", "#ribbon .play", "#ribbon h2", "#ribbon p"]) $(id).replaceChildren();
  $("#ribbon .play").dataset.for = "";
  moveHead = null;
  $("#page").hidden = true; $("#broken").hidden = true;
  await login();
}
session.onLost = () => leave().catch(fail);
async function login() {
  const version = session.version;
  app.view = "login";
  document.documentElement.dataset.view = "login";
  padding();
  const info = await api("session");
  session.check(version);
  rebrand(info.brand);
  $("#password").hidden = !!info.viewer_only;
  if (info.user) return enter(info.user);
  city.idle(true);
  showLogin(info, enter);
}

showTheme(theme);
city.map.once("load", () => { padding(); $("#loading").remove(); });
login().catch((e) => { if (e.silent) return; console.error(e); $("#broken").hidden = false; setTimeout(() => location.reload(), 5000); });
