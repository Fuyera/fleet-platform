import { choose, link, sure } from "./forms.js";
import { $, api, can, clock, comma, dateOf, el, lasting, session, stamp, t as tr } from "./util.js";

let zones = [], chosen = null, draft = null, form = null;

const reach = (z) => (z.fleets ? z.fleets.join(tr("、", ", ")) : tr("全部车队", "All fleets"));
const alerts = (z) => [z.on_enter && tr("驶入", "Entry"), z.on_leave && tr("驶出", "Exit"), z.speed && tr(`超过 ${z.speed} km/h`, `Above ${z.speed} km/h`)].filter(Boolean).join(tr("、", ", "));
const mine = (z) => can("dispatcher") && (session.user.fleets === null || (z.fleets && z.fleets.every((f) => session.user.fleets.includes(f))));

export async function zonesView(app, city, { select, now }, fresh) {
  const version = session.version;
  if (fresh) { chosen = null; stop(city); }
  const data = await api("zones");
  session.check(version);
  zones = data;
  if (app.view !== "zones") return;
  if (chosen && !zones.some((z) => z.id === chosen)) chosen = null;
  city.onZone = (id) => pick(id);
  const pick = async (id) => { chosen = id; const z = zones.find((x) => x.id === id); await show(); if (z) city.fitZone(z); };
  const show = async () => { if (!draft) city.setZones(zones.filter((z) => z.enabled || z.id === chosen), chosen); list(); await side(); };
  const again = () => zonesView(app, city, { select, now });
  const list = () => {
    const box = $("#zonelist"), top = box.querySelector(".scroll")?.scrollTop ?? 0;
    box.replaceChildren(el("div", { className: "sheet-head" }, el("h2", { textContent: tr(`电子围栏 ${zones.length} 个`, `Geofences (${zones.length})`) }), can("dispatcher") && !draft && el("button", { type: "button", className: "primary", textContent: tr("新建", "New"), onclick: () => start(null) })),
      el("div", { className: "scroll" }, zones.length ? el("ul", { className: "events" }, zones.map((z) => el("li", {}, el("button", { type: "button", className: "event", "aria-current": z.id === chosen, disabled: !!draft, onclick: () => pick(z.id) },
        el("strong", { textContent: z.name }), el("time", { textContent: z.enabled ? tr(`在场 ${z.here} 辆`, `${z.here} inside`) : tr("已停用", "Inactive") }), el("span", { textContent: reach(z) }), el("small", { textContent: [tr(`今天到场 ${z.seen} 次`, `${z.seen} ${z.seen === 1 ? "arrival" : "arrivals"} today`), alerts(z) && tr(`${alerts(z)}时告警`, `Alerts · ${alerts(z)}`)].filter(Boolean).join(tr("，", " · ")) })))))
        : el("p", { className: "empty", textContent: can("dispatcher") ? tr("还没有围栏。点“新建”，在地图上圈出仓库、站点或限速区域。", "No geofences yet. Select New to draw a warehouse, stop or speed zone on the map.") : tr("还没有围栏。", "No geofences yet.") })));
    box.querySelector(".scroll").scrollTop = top;
  };
  const side = async () => {
    const box = $("#zoneside");
    if (draft) return;
    const z = zones.find((x) => x.id === chosen);
    if (!z) { box.hidden = true; return; }
    const visits = await api(`zones/${z.id}/visits`);
    session.check(version);
    if (draft || chosen !== z.id) return;
    const here = visits.filter((v) => !v.left_at), left = visits.filter((v) => v.left_at), today = dateOf(now());
    const time = (ts) => (dateOf(ts) === today ? clock(ts) : stamp(ts));
    const size = z.shape === "circle" ? tr(`半径 ${comma(z.radius)} 米`, `${comma(z.radius)} m radius`) : tr(`${z.points.length} 边形`, `${z.points.length}-sided polygon`);
    const done = left.filter((v) => dateOf(v.left_at) === today).map((v) => v.left_at - v.entered_at).sort((a, b) => a - b);
    const row = (v, note) => el("li", {}, el("button", { type: "button", className: "event", onclick: () => select(v.vehicle_id) }, el("strong", { textContent: v.plate }), el("time", { textContent: note }), el("span", { textContent: v.driver || v.fleet }), el("small", { textContent: v.left_at ? tr(`${time(v.entered_at)} 到，${time(v.left_at)} 离开`, `Arrived ${time(v.entered_at)}, left ${time(v.left_at)}`) : tr(`${time(v.entered_at)} 到`, `Arrived ${time(v.entered_at)}`) })));
    const top = box.dataset.zone === String(z.id) ? box.querySelector(".scroll")?.scrollTop ?? 0 : 0;
    box.dataset.zone = z.id;
    box.hidden = false;
    box.replaceChildren(el("div", { className: "sheet-head" }, el("div", {}, el("h2", { textContent: z.name }), el("p", { className: "quiet", textContent: reach(z) }), el("p", { className: "quiet", textContent: size })), el("button", { type: "button", className: "close", textContent: tr("关闭", "Close"), onclick: () => { chosen = null; show().catch(console.error); } })),
      ...(mine(z) ? [el("div", { className: "tasks" }, link(tr("修改", "Edit"), () => start(z), "ghost"), link(tr("删除", "Delete"), () => sure(tr(`删除“${z.name}”？`, `Delete ${z.name}?`), tr("到场和离场记录会一起删除，已经产生的告警保留。", "Arrival and departure records will be deleted. Existing alerts will be retained."), tr("删除", "Delete"), async () => { await api(`zones/${z.id}`, undefined, "DELETE"); chosen = null; await again(); }), "ghost"))] : []),
      el("div", { className: "scroll" },
        el("p", { className: "fact", textContent: [tr(`今天到场 ${z.seen} 次`, `${z.seen} ${z.seen === 1 ? "arrival" : "arrivals"} today`), done.length && tr(`停留时间中位数 ${lasting(done[done.length >> 1])}`, `Median dwell time ${lasting(done[done.length >> 1])}`)].filter(Boolean).join(tr("，", " · ")) }),
        el("h3", { className: "sub", textContent: tr(`在场 ${here.length} 辆`, `${here.length} ${here.length === 1 ? "vehicle" : "vehicles"} inside`) }), here.length ? el("ul", { className: "events" }, here.map((v) => row(v, tr(`已停留 ${lasting(now() - v.entered_at)}`, `Dwell time ${lasting(now() - v.entered_at)}`)))) : el("p", { className: "fact quiet", textContent: tr("现在没有车在里面", "No vehicles currently inside") }),
        left.length > 0 && [el("h3", { className: "sub", textContent: tr("最近离场", "Recent departures") }), el("ul", { className: "events" }, left.slice(0, 40).map((v) => row(v, tr(`停留 ${lasting(v.left_at - v.entered_at)}`, `Stayed ${lasting(v.left_at - v.entered_at)}`))))]));
    box.querySelector(".scroll").scrollTop = top;
  };

  /** 新建或修改。左边地图上画，右边填名称和条件。 */
  const start = (z) => {
    const fleets = [...new Set([...app.cars.values()].map((c) => c.fleet).filter(Boolean))], all = session.user.fleets === null;
    draft = z ? { ...z, points: z.points.map((p) => [...p]) } : { name: "", shape: "circle", points: [], radius: 200, fleets: all ? null : fleets, on_enter: true, on_leave: false, speed: null, level: tr("一般", "Warning"), enabled: true };
    city.setZones(zones.filter((x) => x.id !== z?.id && x.enabled));
    const box = $("#zoneside"), error = el("p", { className: "error", role: "alert" }), hint = el("p", { className: "quiet" });
    const name = el("input", { value: draft.name, maxLength: 20, required: true, placeholder: tr("例如：城东仓", "East depot") });
    const radius = el("input", { type: "number", min: 20, max: 50000, value: draft.radius ?? 200, oninput: () => { if (radius.checkValidity() && radius.value) { draft.radius = Number(radius.value); city.showDraft(); } } });
    const radiusRow = el("label", {}, tr("半径（米）", "Radius (m)"), radius);
    const speed = el("input", { type: "number", min: 5, max: 150, value: draft.speed ?? "", placeholder: tr("不限", "No limit") });
    const check = (k, t) => el("label", { className: "check" }, el("input", { type: "checkbox", checked: draft[k], onchange: (e) => (draft[k] = e.target.checked) }), t);
    const boxes = fleets.map((f) => el("input", { type: "checkbox", value: f, checked: draft.fleets === null || draft.fleets.includes(f) }));
    const undo = link(tr("撤销上一个点", "Undo point"), () => { draft.points.pop(); city.showDraft(); tellMe(); }, "do"), clear = link(tr("重画", "Redraw"), () => { draft.points = []; city.showDraft(); tellMe(); }, "do");
    const tellMe = () => {
      const n = draft.points.length, circle = draft.shape === "circle";
      hint.textContent = circle ? (n ? tr("再点一下可以换圆心，拖右侧圆点改半径。", "Click to move the center. Drag the right handle to adjust the radius.") : tr("在地图上点一下，放圆心。", "Click the map to place the center.")) : n < 3 ? tr(`沿着边界依次点地图，至少 3 个点。已有 ${n} 个。`, `Click along the boundary to add at least 3 points. ${n} added.`) : tr(`已有 ${n} 个点。继续点地图可以加点，拖动圆点可以调整。`, `${n} points added. Click to add more, or drag a handle to adjust the boundary.`);
      radiusRow.hidden = !circle; undo.hidden = circle || !n; clear.hidden = circle || !n;
      if (circle && document.activeElement !== radius) { radius.value = draft.radius; radius.setCustomValidity(""); }
    };
    const shapes = el("div", { className: "seg" }, [["circle", tr("圆形", "Circle")], ["polygon", tr("多边形", "Polygon")]].map(([k, t]) => el("button", { type: "button", textContent: t, "aria-pressed": draft.shape === k, onclick: (e) => {
      if (draft.shape === k) return;
      Object.assign(draft, { shape: k, points: [], radius: draft.radius ?? 200 });
      for (const b of shapes.children) b.setAttribute("aria-pressed", b === e.target);
      city.showDraft(); tellMe();
    } })));
    const quit = () => { stop(city); show().catch(console.error); };
    form = el("form", { className: "scroll zoneform", onsubmit: async (e) => {
      e.preventDefault();
      error.textContent = "";
      const picked = boxes.filter((b) => b.checked).map((b) => b.value), circle = draft.shape === "circle";
      if (circle ? !draft.points.length : draft.points.length < 3) { error.textContent = tr("先在地图上画出范围", "Draw the boundary on the map first"); return; }
      if (fleets.length && !picked.length) { error.textContent = tr("至少选一个车队", "Select at least one fleet"); return; }
      const body = { name: name.value, shape: draft.shape, points: draft.points, radius: circle ? draft.radius : null, fleets: all && picked.length === fleets.length ? null : picked,
        on_enter: draft.on_enter, on_leave: draft.on_leave, speed: speed.value ? Number(speed.value) : null, level: draft.level, enabled: draft.enabled };
      const button = $(".primary", form);
      button.disabled = true;
      try {
        const r = await api(z ? `zones/${z.id}` : "zones", body, z ? "PUT" : "POST");
        chosen = z?.id ?? r.id;
        stop(city);
        await again();
      } catch (err) { error.textContent = err.message; button.disabled = false; }
    } }, el("div", {}, shapes, hint, el("div", { className: "tasks" }, undo, clear)), el("label", {}, tr("名称", "Name"), name), radiusRow,
      el("fieldset", {}, el("legend", { textContent: tr("对哪些车队生效", "Applies to fleets") }), el("div", { className: "fleets" }, boxes.map((b) => el("label", {}, b, b.value)))),
      el("fieldset", {}, el("legend", { textContent: tr("什么时候告警", "Alert conditions") }), check("on_enter", tr("驶入", "Entry")), check("on_leave", tr("驶出", "Exit")), el("label", {}, tr("区域限速（km/h）", "Zone speed limit (km/h)"), speed)),
      el("label", {}, tr("告警级别", "Alert severity"), choose([[tr("一般", "Warning"), tr("一般", "Warning")], [tr("严重", "Critical"), tr("严重", "Critical")]], draft.level, (v) => (draft.level = v), tr("告警级别", "Alert severity"))), z && check("enabled", tr("启用这个围栏", "Enable this geofence")),
      error, el("div", { className: "actions" }, el("button", { type: "button", textContent: tr("取消", "Cancel"), onclick: quit }), el("button", { className: "primary", textContent: tr("保存", "Save") })));
    box.hidden = false;
    box.dataset.zone = "";
    box.replaceChildren(el("div", { className: "sheet-head" }, el("h2", { textContent: z ? tr("修改围栏", "Edit geofence") : tr("新建围栏", "New geofence") })), form);
    city.edit(draft, tellMe);
    list(); tellMe();
    if (z) city.fitZone(z);
    else name.focus();
  };
  await show();
}

export const drawing = () => draft !== null;
export function stop(city) { draft = form = null; city.edit(null); }
