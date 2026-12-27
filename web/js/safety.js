import { bars, heatmap } from "./charts.js";
import { table, td } from "./forms.js";
import { clock, comma, el, t as tr, EN } from "./util.js";

const weekday = (d) => EN ? new Intl.DateTimeFormat("en-GB", { weekday: "short", timeZone: "UTC" }).format(new Date(d)) : `周${"日一二三四五六"[new Date(d).getUTCDay()]}`;

export function safetyPage(page, app, log, { select, openEvent, now }) {
  const s = app.safety, names = Object.keys(s.kinds), chosen = page.dataset.kind && s.kinds[page.dataset.kind] ? page.dataset.kind : "";
  const labels = s.days.map((d, i) => (i === 6 ? tr("今天", "Today") : weekday(d)));
  const daily = s.days.map((_, i) => (chosen ? s.kinds[chosen][i] : names.reduce((a, k) => a + s.kinds[k][i], 0)));
  const rate = daily.map((n, i) => (s.km[i] ? (n / s.km[i]) * 100 : null));
  const distance = s.km.slice(0, 6).reduce((a, b) => a + b, 0);
  const before = distance && daily.slice(0, 6).reduce((a, b) => a + b, 0) / distance * 100;
  const change = before && Math.round((rate[6] / before - 1) * 100);
  const verdict = !before ? "" : Math.abs(change) < 3 ? tr("，和前 6 天持平", ", unchanged from the previous 6 days") : tr(`，比前 6 天${change < 0 ? tr("下降", "down") : tr("上升", "up")} ${Math.abs(change)}%`, `, ${Math.abs(change)}% ${change < 0 ? "lower" : "higher"} than the previous 6 days`);
  const title = rate[6] == null ? tr("今日里程不足，暂无法计算事件率", "Not enough distance today to calculate the event rate") : tr(`今天每百公里 ${rate[6].toFixed(chosen ? 2 : 1)} 起${chosen || tr("安全事件", "safety events")}${verdict}`, `${rate[6].toFixed(chosen ? 2 : 1)} ${chosen ? chosen.toLowerCase() + " events" : "safety events"} per 100 km today${verdict}`);
  const summary = [tr(`近 7 天行驶 ${comma(s.km.reduce((a, b) => a + b, 0))} 公里`, `${comma(s.km.reduce((a, b) => a + b, 0))} km over the last 7 days`), tr(`记录事件 ${comma(s.total)} 起`, `${comma(s.total)} events recorded`)];
  if (s.total) summary.push(tr(`已处理 ${Math.floor((s.handled / s.total) * 100)}%`, `${Math.floor((s.handled / s.total) * 100)}% handled`));
  if (s.handled) summary.push(tr(`处理用时中位数 ${s.median_minutes} 分钟`, `median response time ${s.median_minutes} min`), tr(`误报占已处理事件的 ${Math.round((s.false / s.handled) * 100)}%`, `${Math.round((s.false / s.handled) * 100)}% of handled events were false alarms`));
  const kindRow = (name, values) => el("li", {}, el("button", { type: "button", "aria-pressed": name === (chosen || tr("全部", "All")), onclick: () => { page.dataset.kind = name === tr("全部", "All") ? "" : name; safetyPage(page, app, log, { select, openEvent, now }); } },
    el("span", { textContent: name }), bars(values, labels, { w: 112, h: 26, unit: tr("起", "events") }), el("b", { textContent: comma(values.reduce((a, b) => a + b, 0)) })));
  const all = s.days.map((_, i) => names.reduce((a, k) => a + s.kinds[k][i], 0));

  page.replaceChildren(el("div", { className: "wrap" },
    el("div", { className: "lead" },
      el("h2", { textContent: title }),
      el("p", { textContent: summary.join(tr("，", ", ")) + tr("。事件率、时段统计和司机评分不含误报。", ". Event rates, hourly analysis and driver scores exclude false alarms.") })),
    el("div", { className: "split" },
      el("section", {}, el("h3", { textContent: tr(`每百公里${chosen || tr("安全事件", "safety events")}`, `${chosen || "Safety events"} per 100 km`) }), bars(rate, labels, { w: 620, h: 230, unit: tr("起", "events"), axis: true, digits: chosen ? 2 : 1 })),
      el("section", {}, el("h3", { textContent: tr("按类型查看", "By event type") }), el("ul", { className: "kinds" }, kindRow(tr("全部", "All"), all), names.map((k) => kindRow(k, s.kinds[k]))))),
    el("section", {}, el("h3", { textContent: tr("全部安全事件的时段分布", "Safety events by hour") }), heatmap(s.heat, labels, Number(clock(now()).slice(0, 2))),
      el("p", { className: "scale" }, tr("少", "Fewer"), el("i"), tr("多", "More"))),
    el("section", {}, el("h3", { textContent: tr("司机安全分", "Driver safety scores") }),
      el("p", { className: "quiet", textContent: tr("满分 100。每百公里一般事件扣 4 分，严重事件扣 10 分，最低 40。里程不足 100 公里按 100 公里计算。", "Scores start at 100. Each warning per 100 km deducts 4 points and each critical event deducts 10, with a minimum score of 40. Distances below 100 km are treated as 100 km.") }),
      table([[tr("司机", "Driver")], [tr("安全分", "Safety score"), "wide"], [tr("车队", "Fleet")], [tr("车牌", "Plate")], [tr("近 7 天里程", "7-day distance (km)"), "r"], [tr("事件", "Events"), "r"], [tr("其中严重", "Critical"), "r"]], s.drivers.slice(0, page.dataset.more ? undefined : 10).map((d) => {
        const meter = el("span", { className: `score${d.score < 75 ? " low" : ""}` }, el("i"), el("b", { textContent: d.score }));
        meter.firstChild.style.setProperty("--w", d.score / 100);
        return el("tr", {}, el("td", {}, el("button", { type: "button", className: "link", textContent: d.driver || tr("未登记", "Unassigned"), onclick: () => select(d.id) })), el("td", {}, meter), td(d.fleet), td(d.plate), td(comma(d.km), "r"), td(d.events, "r"), td(d.serious, "r"));
      })),
      !page.dataset.more && s.drivers.length > 10 && el("button", { type: "button", className: "more", textContent: tr(`显示全部 ${s.drivers.length} 位司机`, `Show all ${s.drivers.length} drivers`), onclick: () => { page.dataset.more = "1"; safetyPage(page, app, log, { select, openEvent, now }); } })),
    el("section", {}, el("h3", { textContent: tr("最近事件", "Recent events") }),
      table([[tr("时间", "Time")], [tr("事件", "Event")], [tr("司机", "Driver")], [tr("道路", "Road")], [tr("车速", "Speed"), "r"], [tr("处理", "Outcome")], [tr("备注", "Notes")]], log.filter((a) => !chosen || a.title === chosen).slice(0, 30).map((a) => el("tr", {},
        td(clock(a.started_at)), el("td", {}, el("button", { type: "button", className: `link${a.level === tr("严重", "Critical") ? " serious" : ""}`, textContent: a.title, onclick: () => openEvent(a) })),
        td(a.driver || a.plate), td(a.road || tr("无路名", "Unnamed road")), td(a.speed === null ? "" : `${Math.round(a.speed)} km/h`, "r"), td(a.handled_at ? a.result : tr("待处理", "Pending"), a.handled_at ? "" : "todo"), td(a.note || "")))))));
}
