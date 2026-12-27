import { query, range, span } from "./events.js";
import { choose, link, table, tabs, td } from "./forms.js";
import { api, clock, comma, el, lasting, session, stamp, t as tr, EN } from "./util.js";

let request = 0;

export async function tripsPage(page, app, { now, openRoute }) {
  const state = session.filters.trips ??= { days: "1", start: "", end: "", fleet: "", vehicle_id: "", tab: "cars" };
  if (state.days !== "0") [state.start, state.end] = span(state.days, now());
  const { days, tab, ...params } = state, mine = ++request, version = session.version, keep = page.scrollTop;
  const again = () => tripsPage(page, app, { now, openRoute }).catch((e) => { if (!e.silent) page.querySelector(".lead p").textContent = e.message; });
  const data = await api(`trips?${query(params)}`);
  session.check(version);
  if (mine !== request || app.view !== "trips") return;
  const cars = [...app.cars.values()], fleets = [...new Set(cars.map((c) => c.fleet).filter(Boolean))];
  const ran = data.cars.filter((c) => c.trips), sum = (k) => ran.reduce((a, c) => a + c[k], 0), car = data.cars.length === 1 && state.vehicle_id && data.cars[0];
  const when = { 1: tr("今天", "Today"), 2: tr("昨天", "Yesterday"), 7: tr("近 7 天", "Last 7 days") }[days] ?? tr("所选日期", "Selected dates");
  const title = EN
    ? ran.length ? `${when} · ${car ? car.plate : `${ran.length} ${ran.length === 1 ? "vehicle" : "vehicles"}`} · ${comma(sum("km"))} km` : `${when} · No trips`
    : ran.length ? `${when} ${car ? `${car.plate} ` : `${ran.length} 辆车`}跑了 ${comma(sum("km"))} 公里` : `${when}没有行程`;
  const about = ran.length ? tr(`共 ${comma(data.count)} 段行程，行驶 ${comma(sum("minutes") / 60)} 小时，平均每段 ${(sum("km") / data.count).toFixed(1)} 公里。停车满 5 分钟算一段结束。`, `${comma(data.count)} ${data.count === 1 ? "trip" : "trips"} · ${comma(sum("minutes") / 60)} h driving · ${(sum("km") / data.count).toFixed(1)} km per trip. A trip ends after a stop of 5 minutes.`) : tr("换个日期或车队试试。", "Try another date or fleet.");
  const pick = (k, clear) => (v) => { state[k] = v; if (clear) state[clear] = ""; again(); };
  const most = Math.max(1, ...ran.map((c) => c.km));
  const distance = (c) => { const m = el("span", { className: "score" }, el("i"), el("b", { textContent: comma(c.km) })); m.firstChild.style.setProperty("--w", c.km / most); return m; };
  const byCar = () => table([[tr("车牌", "Plate")], [tr("里程（公里）", "Distance (km)"), "wide"], [tr("司机", "Driver")], [tr("车队", "Fleet")], [tr("出车天数", "Active days"), "r"], [tr("行程", "Trips"), "r"], [tr("行驶", "Driving time"), "r"], [tr("最高车速", "Top speed"), "r"], [tr("告警", "Alerts"), "r"]], ran.map((c) => el("tr", {},
    el("td", {}, link(c.plate, () => { state.vehicle_id = String(c.id); state.tab = "trips"; page.scrollTop = 0; again(); })), el("td", {}, distance(c)), td(c.driver), td(c.fleet), td(c.days, "r"), td(c.trips, "r"),
    td(lasting(c.minutes * 60_000), "r"), td(`${Math.round(c.top_speed)} km/h`, "r"), td(c.events, "r"))), tr("这段时间没有行程", "No trips during this period"));
  const byTrip = () => [table([[tr("车牌", "Plate")], [tr("司机", "Driver")], [tr("出发", "Departure")], [tr("从", "From")], [tr("到达", "Arrival")], [tr("到", "To")], [tr("里程", "Distance"), "r"], [tr("用时", "Duration"), "r"], [tr("最高车速", "Top speed"), "r"], [""]], data.trips.map((t) => el("tr", {},
    td(t.plate, "strong"), td(t.driver), td(stamp(t.start_ts)), td(t.start_road || tr("无路名", "Unnamed road")), td(t.going ? tr("行驶中", "In progress") : clock(t.end_ts), t.going ? "state go" : ""), td(t.end_road || tr("无路名", "Unnamed road")), td(tr(`${t.km.toFixed(1)} 公里`, `${t.km.toFixed(1)} km`), "r"), td(lasting(t.end_ts - t.start_ts), "r"),
    td(`${Math.round(t.top_speed)} km/h`, "r"), el("td", { className: "r" }, link(tr("看路线", "View route"), () => openRoute(t), "do")))), tr("这段时间没有行程", "No trips during this period")),
    data.count > data.trips.length && el("p", { className: "quiet foot", textContent: tr(`这里显示最近 ${comma(data.trips.length)} 段，导出的表格包含全部 ${comma(data.count)} 段。`, `Showing the latest ${comma(data.trips.length)} trips. The export includes all ${comma(data.count)} trips.`) })];
  page.replaceChildren(el("div", { className: "wrap tight" },
    el("div", { className: "lead row" }, el("div", {}, el("h2", { textContent: title }), el("p", { textContent: about })),
      el("a", { className: "ghost", href: `/api/trips.csv?${query({ ...params, kind: tab })}`, download: "", textContent: tr("导出表格", "Export CSV") })),
    el("div", { className: "filters" }, range(state, now(), again),
      fleets.length > 1 && choose([["", tr("全部车队", "All fleets")], ...fleets.map((f) => [f, f])], state.fleet, pick("fleet", "vehicle_id"), tr("车队", "Fleet")),
      choose([["", tr("全部车辆", "All vehicles")], ...cars.filter((c) => !state.fleet || c.fleet === state.fleet).map((c) => [String(c.id), `${c.plate} ${c.driver}`])], state.vehicle_id, pick("vehicle_id"), tr("车辆", "Vehicles"))),
    el("div", {}, tabs([["cars", tr("按车汇总", "By vehicle")], ["trips", tr("行程明细", "Trip details")]], tab, (k) => { state.tab = k; again(); }), tab === "cars" ? byCar() : byTrip())));
  page.scrollTop = keep;
}

export function routeCard(box, t, back) {
  const row = (k, v) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: v }));
  box.replaceChildren(
    el("div", { className: "sheet-head" }, el("div", {}, el("h2", { textContent: t.plate }), el("p", { className: "quiet", textContent: [t.driver, t.fleet].filter(Boolean).join(tr("，", ", ")) })), el("button", { type: "button", className: "close", textContent: tr("返回报表", "Back to reports"), onclick: back })),
    el("dl", {}, row(tr("出发", "Departure"), tr(`${stamp(t.start_ts)}，${t.start_road || tr("无路名", "Unnamed road")}`, `${stamp(t.start_ts)}, ${t.start_road || "Unnamed road"}`)), row(t.going ? tr("现在", "Now") : tr("到达", "Arrival"), tr(`${stamp(t.end_ts)}，${t.end_road || tr("无路名", "Unnamed road")}`, `${stamp(t.end_ts)}, ${t.end_road || "Unnamed road"}`)), row(tr("里程", "Distance"), tr(`${t.km.toFixed(1)} 公里`, `${t.km.toFixed(1)} km`)), row(tr("用时", "Duration"), lasting(t.end_ts - t.start_ts)), row(tr("最高车速", "Top speed"), `${Math.round(t.top_speed)} km/h`)));
}
