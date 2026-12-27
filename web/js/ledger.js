import { ask, link, sure, table, tabs, td, tell } from "./forms.js";
import { EN, api, byFleet, can, clock, comma, dateOf, el, session, stamp, stateOf, t as tr } from "./util.js";

const state = { tab: "cars", all: false };
let request = 0;

const left = (d) => (d.unit === tr("公里", "km") ? (d.left > 0 ? tr(`还差 ${comma(d.left)} 公里`, `${comma(d.left)} km remaining`) : tr(`已超 ${comma(-d.left)} 公里`, `${comma(-d.left)} km overdue`)) : d.left > 0 ? tr(`还有 ${d.left} 天`, `${d.left} ${d.left === 1 ? "day" : "days"} remaining`) : d.left === 0 ? tr("今天到期", "Due today") : tr(`已过期 ${-d.left} 天`, `${-d.left} ${d.left === -1 ? "day" : "days"} overdue`));

export async function fleetPage(page, app, { select, now, refresh }) {
  const mine = ++request, version = session.version, data = await api("ledger");
  session.check(version);
  if (mine !== request || app.view !== "fleet") return;
  const again = async () => { session.check(version); await refresh(); session.check(version); await fleetPage(page, app, { select, now, refresh }); };
  const redraw = () => fleetPage(page, app, { select, now, refresh });
  const live = [...app.cars.values()], admin = can("admin"), top = page.scrollTop;
  const fleets = [...new Set(data.cars.map((c) => c.fleet).filter(Boolean))], drivers = data.drivers.map((d) => d.name);

  const editCar = (c) => ask({ title: c?.id ? tr(`修改 ${c.plate}`, `Edit ${c.plate}`) : tr("登记车辆", "Add vehicle"), values: { speed_limit: 80, active: true, ...c }, action: c?.id ? tr("保存", "Save") : tr("登记", "Add"), fields: [
    { name: "plate", label: tr("车牌", "Plate"), required: true, half: true, attrs: { minLength: 2, maxLength: 12 } },
    { name: "phone", label: tr("终端手机号", "Terminal phone"), required: true, half: true, attrs: { pattern: "\\d{6,20}", inputMode: "numeric", title: tr("6 到 20 位数字", "6 to 20 digits") } },
    { name: "fleet", label: tr("车队", "Fleet"), half: true, options: fleets, attrs: { maxLength: 20 } }, { name: "driver", label: tr("司机", "Driver"), half: true, options: drivers, attrs: { maxLength: 20 } },
    { name: "model", label: tr("车型", "Model"), half: true, attrs: { maxLength: 40 } }, { name: "speed_limit", label: tr("限速（km/h）", "Speed limit (km/h)"), type: "number", required: true, half: true, attrs: { min: 10, max: 150 } },
    { name: "inspect_due", label: tr("年检到期", "Inspection due"), type: "date", half: true }, { name: "insure_due", label: tr("保险到期", "Insurance due"), type: "date", half: true },
    { name: "service_every", label: tr("每多少公里保养", "Service interval (km)"), type: "number", half: true, attrs: { min: 500, max: 100000 } }, { name: "service_at", label: tr("上次保养时的里程", "Odometer at last service (km)"), type: "number", half: true, attrs: { min: 0, max: 5000000, step: "any" } },
    ...(c?.id ? [{ name: "active", label: tr("在用", "Active"), type: "check", hint: tr("停用后不再接收这辆车的数据，历史记录保留", "Deactivating stops new data from this vehicle. History is retained.") }] : []),
  ], save: async (v) => { await api(c?.id ? `vehicles/${c.id}` : "vehicles", v, c?.id ? "PUT" : "POST"); await again(); } });
  const editDriver = (d) => ask({ title: d ? tr(`修改 ${d.name}`, `Edit ${d.name}`) : tr("登记司机", "Add driver"), values: d ?? {}, action: d ? tr("保存", "Save") : tr("登记", "Add"), fields: [
    { name: "name", label: tr("姓名", "Name"), required: true, half: true, attrs: { maxLength: 20 } }, { name: "phone", label: tr("电话", "Phone"), half: true, attrs: { maxLength: 20, pattern: "[0-9 +\\-]*", title: tr("只填数字", "Use digits, spaces, + or -") } },
    { name: "licence", label: tr("准驾车型", "License class"), half: true, attrs: { maxLength: 10 } }, { name: "licence_due", label: tr("驾驶证到期", "License expiry"), type: "date", half: true }, { name: "fleet", label: tr("车队", "Fleet"), options: fleets, attrs: { maxLength: 20 } },
  ], save: async (v) => { await api(d ? `drivers/${d.id}` : "drivers", v, d ? "PUT" : "POST"); await again(); } });
  const bring = () => {
    const file = el("input", { type: "file", accept: ".csv,text/csv", required: true });
    const filename = el("span", { "aria-live": "polite", textContent: "No file selected" });
    if (EN) file.onchange = () => { filename.textContent = file.files[0]?.name || "No file selected"; };
    ask({ title: tr("批量导入车辆", "Import vehicles"), intro: tr("用表格另存为 CSV。第一行写列名：车牌、终端手机号必填，车队、车型、司机、限速、年检到期、保险到期可以不填。有一行不对就整批不导入。", "Save your spreadsheet as CSV. The first row must contain Plate and Terminal phone. Fleet, Model, Driver, Speed limit, Inspection due and Insurance due are optional. Any invalid row cancels the whole import."), action: tr("导入", "Import"), extra: el("label", { className: "file" }, tr("选择文件", "Choose CSV file"), EN && filename, file),
      save: async () => { const r = await api("vehicles/import", file.files[0]); await again(); setTimeout(() => tell(tr(`已导入 ${r.added} 辆车`, `Imported ${r.added} vehicles`))); } });
  };

  const due = data.due.length > 0 && el("section", {}, el("h3", { textContent: tr("快到期的", "Upcoming renewals and service") }), el("ul", { className: "due" }, data.due.map((d) => {
    const act = d.kind === tr("保养", "Service") ? can("dispatcher") && link(tr("已保养", "Mark serviced"), () => sure(tr(`${d.who}已经保养？`, `Confirm service for ${d.who}?`), tr("按当前里程重新计算下次保养。", "The next service will be calculated from the current odometer reading."), tr("确定", "Confirm"), async () => { await api(`vehicles/${d.vehicle_id}/service`, {}); await again(); }), "do")
      : admin && link(tr("更新日期", "Update date"), () => (d.driver_id ? editDriver(data.drivers.find((x) => x.id === d.driver_id)) : editCar(data.cars.find((x) => x.id === d.vehicle_id))), "do");
    return el("li", { className: d.left <= 0 ? "over" : "" }, el("strong", { textContent: d.who }), el("span", { textContent: d.kind }), el("em", { textContent: left(d) }), act || el("i"));
  })));
  const strange = data.rejects.length > 0 && el("section", {}, el("h3", { textContent: tr("没登记的终端", "Unregistered terminals") }), el("p", { className: "quiet", textContent: tr("这些终端连过平台，但号码不在档案里，所以没有接入。确认是自己的车再登记。", "These terminals attempted to connect with an unregistered number. Confirm that they belong to your vehicles before adding them.") }),
    table([[tr("终端手机号", "Terminal phone")], [tr("原因", "Reason")], [tr("次数", "Count"), "r"], [tr("最近一次", "Last attempt")], [""]], data.rejects.map((r) => el("tr", {}, td(r.phone, "strong"), td(r.detail), td(r.count, "r"), td(stamp(r.at)), el("td", { className: "r" }, link(tr("登记", "Add"), () => editCar({ phone: r.phone }), "do"))))));

  const carTables = () => {
    const book = new Map(data.cars.map((c) => [c.id, c])), cold = (c) => c.latest?.temp ?? null;
    const off = data.cars.filter((c) => !c.active);
    return [...[...byFleet(live)].map(([name, list]) => el("section", {}, el("h3", { textContent: tr(`${name}，${list.length} 辆`, `${name} · ${list.length} vehicles`) }),
      table([[tr("车牌", "Plate")], [tr("司机", "Driver")], [tr("车型", "Model")], [tr("状态", "Status")], [tr("当前道路", "Current road")], [tr("今日里程", "Distance today"), "r"], [tr("能源", "Energy"), "r"], ...(list.some((c) => cold(c) !== null) ? [[tr("车厢温度", "Cargo temperature"), "r"]] : []), [tr("总里程", "Odometer"), "r"], [tr("年检到期", "Inspection due"), "r"], [tr("保险到期", "Insurance due"), "r"], [tr("最近上报", "Last update"), "r"], ...(admin ? [[""]] : [])], list.map((c) => {
        const l = c.latest, d = app.today?.cars[c.id], s = stateOf(c), b = book.get(c.id);
        return el("tr", {}, el("td", {}, link(c.plate, () => select(c.id))), td(c.driver), td(c.model), td(s.key === "go" ? tr(`行驶 ${Math.round(l.speed)} km/h`, `Moving at ${Math.round(l.speed)} km/h`) : s.text, `state ${s.key}`), td(l?.road ?? ""), td(d ? tr(`${Math.round(d.km)} 公里`, `${Math.round(d.km)} km`) : "", "r"),
          td(!l ? "" : l.soc !== null ? tr(`电量 ${l.soc}%`, `Battery ${l.soc}%`) : l.fuel !== null ? tr(`油量 ${Math.round(l.fuel)} 升`, `Fuel ${Math.round(l.fuel)} L`) : "", "r"), list.some((x) => cold(x) !== null) && td(cold(c) === null ? "" : `${cold(c)} ${tr("℃", "°C")}`, "r"),
          td(l?.mileage != null ? comma(l.mileage) : "", "r"), td(b?.inspect_due, "r"), td(b?.insure_due, "r"), td(c.last_seen ? clock(c.last_seen, true) : tr("从未上线", "Never connected"), "r"), admin && b && el("td", { className: "r" }, link(tr("修改", "Edit"), () => editCar(b), "do")));
      })))),
    off.length > 0 && el("section", {}, el("h3", { textContent: tr(`已停用，${off.length} 辆`, `Inactive · ${off.length} vehicles`) }), table([[tr("车牌", "Plate")], [tr("车队", "Fleet")], [tr("车型", "Model")], [tr("终端手机号", "Terminal phone")], [""]], off.map((c) => el("tr", {}, td(c.plate, "strong"), td(c.fleet), td(c.model), td(c.phone), el("td", { className: "r" }, admin && link(tr("修改", "Edit"), () => editCar(c), "do"))))))];
  };
  const today = dateOf(now());
  const driverTable = () => el("section", {}, table([[tr("姓名", "Name")], [tr("车队", "Fleet")], [tr("电话", "Phone")], [tr("准驾车型", "License class")], [tr("驾驶证到期", "License expiry")], [tr("车辆", "Vehicles")], ...(admin ? [[""]] : [])], data.drivers.map((d) => el("tr", {}, td(d.name, "strong"), td(d.fleet), td(d.phone), td(d.licence), td(d.licence_due, d.licence_due && d.licence_due < today ? "todo" : ""), td(d.plates.join(tr("、", ", "))),
    admin && el("td", { className: "r acts" }, link(tr("修改", "Edit"), () => editDriver(d), "do"), !d.plates.length && link(tr("删除", "Delete"), () => sure(tr(`删除司机${d.name}？`, `Delete driver ${d.name}?`), tr("历史行程和告警里的名字保留。", "The name remains in historical trips and alerts."), tr("删除", "Delete"), async () => { await api(`drivers/${d.id}`, undefined, "DELETE"); await again(); }), "do")))), tr("还没有司机档案", "No driver records yet")));

  const inUse = data.cars.filter((c) => c.active).length, over = data.due.filter((d) => d.left <= 0).length;
  page.replaceChildren(el("div", { className: "wrap tight" },
    el("div", { className: "lead row" }, el("div", {}, el("h2", { textContent: tr(`在册 ${inUse} 辆车，${live.filter((c) => c.status === "online").length} 辆在线`, `${inUse} active vehicles · ${live.filter((c) => c.status === "online").length} online`) }),
      el("p", { textContent: data.due.length ? tr(`有 ${data.due.length} 项证照或保养快到期${over ? `，其中 ${over} 项已经超期` : ""}。`, `${data.due.length} document renewals or services due${over ? `, including ${over} overdue` : ""}.`) : tr("证照和保养都在有效期内。", "All documents and services are up to date.") })),
      el("div", { className: "tasks" }, el("a", { className: "ghost", href: "/api/vehicles.csv", download: "", textContent: tr("导出表格", "Export CSV") }), admin && link(tr("批量导入", "Import CSV"), bring, "ghost"),
        admin && el("button", { type: "button", className: "primary", textContent: state.tab === "cars" ? tr("登记车辆", "Add vehicle") : tr("登记司机", "Add driver"), onclick: () => (state.tab === "cars" ? editCar() : editDriver()) }))),
    due, strange, el("div", {}, tabs([["cars", tr("车辆", "Vehicles")], ["drivers", tr(`司机 ${data.drivers.length} 位`, `Drivers (${data.drivers.length})`)]], state.tab, (k) => { state.tab = k; redraw(); }), el("div", { className: "stack" }, state.tab === "cars" ? carTables() : driverTable()))));
  page.scrollTop = top;
}
