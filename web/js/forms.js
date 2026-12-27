import { $, api, el, t as tr } from "./util.js";

export const table = (heads, rows, none = tr("没有记录", "No records")) => (rows.length ? el("div", { className: "tablewrap" }, el("table", {},
  el("thead", {}, el("tr", {}, heads.map(([t, c]) => (t instanceof Node ? el("th", { className: c ?? "" }, t) : el("th", { textContent: t, className: c ?? "" }))))), el("tbody", {}, rows)))
  : el("p", { className: "none", textContent: none }));
export const td = (text, className = "") => el("td", { textContent: text ?? "", className });
export const link = (text, onclick, className = "link") => el("button", { type: "button", className, textContent: text, onclick });

export function tabs(list, on, pick) {
  return el("div", { className: "tabs", role: "tablist" }, list.map(([key, name]) =>
    el("button", { type: "button", role: "tab", "aria-selected": key === on, textContent: name, onclick: () => pick(key) })));
}
export function choose(list, value, onchange, label) {
  const box = el("select", { "aria-label": label, onchange: () => onchange(box.value) }, list.map(([v, t]) => el("option", { value: v, textContent: t })));
  box.value = value;
  return box;
}

/** 车队范围：没勾“全部”就得挑至少一个车队。值为 null 表示全部。 */
function fleetBox(names, value, all) {
  const every = all && el("input", { type: "checkbox", checked: value === null });
  const ones = names.map((n) => el("input", { type: "checkbox", value: n, checked: value?.includes(n) ?? false }));
  const sync = () => { for (const o of ones) o.disabled = !!every?.checked; };
  const box = el("div", { className: "fleets", onchange: sync }, every && el("label", {}, every, tr("全部车队", "All fleets")), ones.map((o) => el("label", {}, o, o.value)));
  sync();
  box.read = () => {
    if (every?.checked) return null;
    const picked = ones.filter((o) => o.checked).map((o) => o.value);
    if (!picked.length) throw new Error(tr("至少选一个车队", "Select at least one fleet"));
    return picked;
  };
  return box;
}

function input(f, value) {
  if (f.type === "fleets") return fleetBox(f.names, value === undefined ? (f.all ? null : []) : value, f.all);
  let box;
  if (f.type === "select") {
    box = el("select", {}, f.options.map(([v, t]) => el("option", { value: v, textContent: t })));
    box.value = value ?? f.options[0][0];
    box.read = () => box.value;
  } else if (f.type === "check") {
    box = el("input", { type: "checkbox", checked: value ?? f.on ?? false });
    box.read = () => box.checked;
  } else {
    box = el("input", { type: f.type ?? "text", required: !!f.required, ...f.attrs });
    if (f.type === "password") box.autocomplete = "new-password";
    if (f.options) {
      const id = `list-${f.name}`;
      box.setAttribute("list", id);
      box.options = el("datalist", { id }, f.options.map((o) => el("option", { value: o })));
    }
    box.value = value ?? "";
    box.read = () => (box.value === "" ? f.type === "text" || !f.type ? "" : null : f.type === "number" ? Number(box.value) : box.value);
  }
  return box;
}

/** 弹出表单。save 抛出的错误显示在表单里，成功才关闭。 */
export function ask({ title, intro, fields = [], values = {}, action = tr("保存", "Save"), danger = false, extra, save }) {
  const box = $("#dialog"), error = el("p", { className: "error", role: "alert" }), inputs = {};
  const rows = fields.map((f) => {
    const i = (inputs[f.name] = input(f, values[f.name]));
    const hint = f.hint && el("small", { textContent: f.hint });
    if (f.type === "check") return el("label", { className: "check" }, i, f.label, hint);
    if (f.type === "fleets") return el("fieldset", {}, el("legend", { textContent: f.label }), i, hint);
    return el("label", { className: f.half ? "half" : "" }, f.label, i, i.options instanceof HTMLDataListElement && i.options, hint);
  });
  const button = el("button", { className: danger ? "primary danger" : "primary", textContent: action });
  box.className = fields.length > 7 ? "roomy" : "";
  box.replaceChildren(el("form", { onsubmit: async (e) => {
    e.preventDefault();
    error.textContent = "";
    button.disabled = true;
    try {
      await save(Object.fromEntries(Object.entries(inputs).map(([k, i]) => [k, i.read()])));
      box.close();
    } catch (err) { error.textContent = err.message; }
    finally { button.disabled = false; }
  } }, el("h2", { textContent: title }), intro && el("p", { className: "quiet", textContent: intro }), el("div", { className: "fields" }, rows), extra, error,
    el("div", { className: "actions" }, el("button", { type: "button", textContent: tr("取消", "Cancel"), onclick: () => box.close() }), button)));
  box.showModal();
  return inputs;
}
export function sure(title, intro, action, save) { ask({ title, intro, action, danger: true, save }); }

/** 告诉用户一件事已经做完，或给出只出现一次的内容。 */
export function tell(title, ...body) {
  const box = $("#dialog");
  box.className = "";
  box.replaceChildren(el("form", { method: "dialog" }, el("h2", { textContent: title }), body.map((b) => (typeof b === "string" ? el("p", { textContent: b }) : b)),
    el("div", { className: "actions" }, el("button", { className: "primary", textContent: tr("知道了", "Done") }))));
  box.showModal();
}

/** 群发语音。cars 是可选范围内的车。 */
export function broadcast(cars) {
  const names = [...new Set(cars.map((c) => c.fleet))];
  const inputs = ask({
    title: tr("群发语音", "Broadcast"), intro: tr("车上终端会把文字读给司机听。没联网的车会跳过，不补发。", "The terminal reads the message aloud to the driver. Offline vehicles are skipped without a retry."), action: tr("发送", "Send"),
    fields: [
      { name: "fleets", label: tr("发给", "Recipient"), type: "fleets", names, all: true },
      { name: "text", label: tr("播报内容", "Message"), required: true, attrs: { maxLength: 100 } },
    ],
    extra: el("div", { className: "quick" }, [tr("前方路段有雾，请减速慢行", "Fog ahead. Please slow down."), tr("请检查车厢门锁和货物固定", "Please check the cargo door locks and load restraints."), tr("请到最近的停车点休息 20 分钟", "Please stop at the nearest safe parking area and rest for 20 minutes.")].map((t) => link(t, () => { inputs.text.value = t; inputs.text.setCustomValidity(""); }, "chip"))),
    save: async ({ fleets, text }) => {
      const ids = cars.filter((c) => c.status === "online" && (fleets === null || fleets.includes(c.fleet))).map((c) => c.id);
      if (!ids.length) throw new Error(tr("选中的车队里没有在线车辆", "No online vehicles in the selected fleets"));
      const r = await api("broadcast", { ids, text });
      setTimeout(() => tell(tr(`已发给 ${r.sent} 辆车`, `Sent to ${r.sent} vehicles`), r.skipped.length ? tr(`没有联网而跳过：${r.skipped.join(tr("、", ", "))}`, `Skipped offline vehicles — ${r.skipped.join(", ")}`) : tr("每辆车的应答可以在车辆详情里查看。", "View each response in the vehicle details.")));
    },
  });
}
