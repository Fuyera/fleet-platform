import { ask, choose, link, table, td } from "./forms.js";
import { api, can, comma, dateOf, el, lasting, session, stamp, t as tr, EN } from "./util.js";

const RESULTS = [tr("属实", "Confirmed"), tr("误报", "False alarm"), tr("忽略", "Dismissed"), tr("已解决", "Resolved")];
let request = 0;

/** 今天、昨天、近 7 天的切换。选“自定”才出现两个日期框，报表页也用它。 */
export function range(s, now, reload) {
  const presets = [["1", tr("今天", "Today")], ["2", tr("昨天", "Yesterday")], ["7", tr("近 7 天", "Last 7 days")], ["0", tr("自定", "Custom")]];
  const set = (days) => {
    s.days = days;
    if (days !== "0") [s.start, s.end] = span(days, now);
    reload();
  };
  const date = (k, label) => el("input", { type: "date", value: s[k], max: dateOf(now), "aria-label": label, onchange: (e) => { if (e.target.value) { s[k] = e.target.value; reload(); } } });
  return el("div", { className: "range" }, el("div", { className: "seg" }, presets.map(([k, t]) => el("button", { type: "button", "aria-pressed": s.days === k, textContent: t, onclick: () => set(k) }))),
    s.days === "0" && [date("start", tr("开始日期", "Start date")), tr("至", "to"), date("end", tr("结束日期", "End date"))]);
}
export function span(days, now) {
  const back = (n) => dateOf(now - n * 86_400_000);
  return days === "2" ? [back(1), back(1)] : [back(Number(days) - 1), back(0)];
}
export const query = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== "" && v != null)).toString();

export async function eventsPage(page, app, { openEvent, now, fresh, changed }) {
  const state = session.filters.events ??= { days: "1", start: "", end: "", status: "todo", level: "", title: "", fleet: "", q: "", page: 1 };
  const picked = session.filters.picked ??= new Set();
  if (fresh) { state.page = 1; picked.clear(); }
  if (state.days !== "0") [state.start, state.end] = span(state.days, now());
  const mine = ++request, version = session.version, { days, ...params } = state;
  const data = await api(`events?${query(params)}`);
  session.check(version);
  if (mine !== request || app.view !== "events") return;
  const again = () => eventsPage(page, app, { openEvent, now, changed });
  const reload = () => { state.page = 1; picked.clear(); again().catch(warn); };
  const warn = (e) => { if (!e.silent) page.querySelector(".lead p").textContent = e.message; };
  const fleets = [...new Set([...app.cars.values()].map((c) => c.fleet).filter(Boolean))];
  const when = { 1: tr("今天", "Today"), 2: tr("昨天", "Yesterday"), 7: tr("近 7 天", "Last 7 days") }[days] ?? tr("所选日期", "Selected dates");
  const filtered = state.level || state.title || state.fleet || state.q;
  const title = EN
    ? `${when} · ${comma(data.total)} ${filtered ? "matching " : ""}${state.status === "todo" ? "pending " : state.status === "done" ? "handled " : ""}${data.total === 1 ? "alert" : "alerts"}`
    : state.status === "todo" ? (data.total ? `${when}有 ${comma(data.total)} 条${filtered ? "符合条件的" : ""}告警待处理` : `${when}没有待处理的告警`)
      : `${when}${filtered ? "符合条件的" : "一共"}${state.status === "done" ? "已处理" : ""}告警 ${comma(data.total)} 条`;
  const search = el("input", { type: "search", value: state.q, placeholder: tr("车牌、司机或道路", "Plate, driver or road"), "aria-label": tr("搜索告警", "Search alerts"), onchange: () => { state.q = search.value.trim(); reload(); } });
  const pick = (k) => (v) => { state[k] = v; reload(); };
  const todo = data.items.filter((a) => !a.handled_at), pages = Math.max(1, Math.ceil(data.total / 50));
  const bar = el("div", { className: "batch" });
  const showBar = () => {
    bar.hidden = !picked.size;
    bar.replaceChildren(el("b", { textContent: tr(`已选 ${picked.size} 条`, `${picked.size} selected`) }), ...RESULTS.map((r) => el("button", { type: "button", textContent: tr(`标为${r}`, `Mark ${r.toLowerCase()}`), onclick: () => ask({
      title: tr(`把 ${picked.size} 条告警标为${r}`, `Mark ${picked.size} alerts as ${r.toLowerCase()}`), action: tr("确定", "Confirm"), fields: [{ name: "note", label: tr("备注（可不填）", "Note (optional)"), attrs: { maxLength: 200 } }],
      save: async ({ note }) => { await api("alarms/handle", { ids: [...picked], result: r, note }); picked.clear(); await Promise.all([again(), changed()]); } }) })),
      link(tr("取消选择", "Clear selection"), () => { picked.clear(); again().catch(warn); }));
  };
  const tick = (a) => el("input", { type: "checkbox", checked: picked.has(a.id), "aria-label": tr(`选择 ${a.plate} ${a.title}`, `Select ${a.plate} ${a.title}`), onchange: (e) => { picked[e.target.checked ? "add" : "delete"](a.id); showBar(); } });
  const every = el("input", { type: "checkbox", "aria-label": tr("选择本页全部待处理", "Select all pending alerts on this page"), checked: todo.length > 0 && todo.every((a) => picked.has(a.id)), onchange: () => {
    for (const a of todo) picked[every.checked ? "add" : "delete"](a.id);
    for (const box of page.querySelectorAll("tbody input")) box.checked = every.checked;
    showBar();
  } });
  const mark = can("dispatcher") && todo.length > 0;
  showBar();
  const top = page.scrollTop;
  page.replaceChildren(el("div", { className: "wrap tight" },
    el("div", { className: "lead row" }, el("div", {}, el("h2", { textContent: title }), el("p", { textContent: tr("点告警名称，可以在地图上看现场和前后车速。", "Select an alert to view its location and speed before and after the event.") })),
      el("a", { className: "ghost", href: `/api/events.csv?${query({ ...params, page: "" })}`, download: "", textContent: tr("导出表格", "Export CSV") })),
    el("div", { className: "filters" }, range(state, now(), reload),
      choose([["todo", tr("待处理", "Pending")], ["done", tr("已处理", "Handled")], ["", tr("全部状态", "All statuses")]], state.status, pick("status"), tr("处理状态", "Status")),
      choose([["", tr("全部级别", "All severities")], [tr("严重", "Critical"), tr("严重", "Critical")], [tr("一般", "Warning"), tr("一般", "Warning")]], state.level, pick("level"), tr("级别", "Severity")),
      choose([["", tr("全部类型", "All types")], ...data.titles.map((t) => [t, t])], state.title, pick("title"), tr("类型", "Type")),
      fleets.length > 1 && choose([["", tr("全部车队", "All fleets")], ...fleets.map((f) => [f, f])], state.fleet, pick("fleet"), tr("车队", "Fleet")), search),
    el("div", {}, bar, table([...(mark ? [[every, "tick"]] : []), [tr("时间", "Time")], [tr("告警", "Alert")], [tr("车牌", "Plate")], [tr("司机", "Driver")], [tr("道路", "Road")], [tr("车速", "Speed"), "r"], [tr("说明", "Details")], [tr("处理", "Outcome")], [tr("处理人", "Handled by")]], data.items.map((a) => el("tr", {},
      mark && el("td", { className: "tick" }, !a.handled_at && tick(a)), td(stamp(a.started_at)),
      el("td", {}, link(a.title, () => openEvent(a), `link${a.level === tr("严重", "Critical") ? " serious" : ""}`)), td(a.plate), td(a.driver), td(a.road || ""),
      td(a.speed === null ? "" : `${Math.round(a.speed)} km/h`, "r"), td([a.detail, a.late && tr("断网期间，补传", "Uploaded after reconnection"), a.ended_at - a.started_at > 60_000 && tr(`持续 ${lasting(a.ended_at - a.started_at)}`, `Duration ${lasting(a.ended_at - a.started_at)}`)].filter(Boolean).join(tr("，", " · ")), "note"),
      td(a.handled_at ? a.result : tr("待处理", "Pending"), a.handled_at ? "" : "todo"), td([a.handler, a.note].filter(Boolean).join(tr("，", " · ")), "note"))), tr("没有符合条件的告警。换个日期或条件试试。", "No matching alerts. Try another date or filter.")),
      pages > 1 && el("div", { className: "pager" }, el("button", { type: "button", textContent: tr("上一页", "Previous"), disabled: state.page <= 1, onclick: () => { state.page--; page.scrollTop = 0; again().catch(warn); } }),
        el("span", { textContent: tr(`第 ${state.page} 页，共 ${pages} 页`, `Page ${state.page} of ${pages}`) }), el("button", { type: "button", textContent: tr("下一页", "Next"), disabled: state.page >= pages, onclick: () => { state.page++; page.scrollTop = 0; again().catch(warn); } })))));
  page.scrollTop = top;
}
