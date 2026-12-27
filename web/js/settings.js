import { ask, choose, link, sure, table, tabs, td, tell } from "./forms.js";
import { api, comma, el, session, stamp, t as tr } from "./util.js";

const ROLE = { admin: tr("管理员", "Administrator"), dispatcher: tr("调度员", "Dispatcher"), viewer: tr("只读", "Viewer") };
const TABS = [["rules", tr("告警规则", "Rules")], ["users", tr("账号", "Accounts")], ["links", tr("接口和推送", "Integrations")], ["audit", tr("操作日志", "Audit log")], ["base", tr("平台", "Platform")]];
const SAY = {
  overspeed: [tr("车速超过该车的限速，持续 ", "Alert when the vehicle exceeds its speed limit for "), "seconds", tr(" 秒后告警。降到限速以下 ", " seconds. Clear when its speed falls "), "back", tr(" km/h 才算解除。", " km/h below the limit.")],
  tired: [tr("连续开车满 ", "Alert after "), "hours", tr(" 小时，中途没有停够 ", " hours of continuous driving without a break of "), "rest", tr(" 分钟，就告警。", " minutes.")],
  idle: [tr("车停着但发动机没关，超过 ", "Alert when the vehicle stays still with the engine running for more than "), "minutes", tr(" 分钟告警。", " minutes.")],
  energy: [tr("电动车剩余电量低于 ", "Alert when battery charge falls below "), "percent", tr("% 告警。回升 5 个百分点后解除。", "%. Clear after a recovery of 5 percentage points.")],
  cold: [tr("车厢温度低于 ", "Alert when cargo temperature stays below "), "low", tr(" ℃ 或高于 ", " °C or above "), "high", tr(" ℃，持续 ", " °C for "), "minutes", tr(" 分钟告警。", " minutes.")],
  offline: [tr("终端 30 秒没有消息算离线。离线后再等 ", "A terminal is offline after 30 seconds without a message. Alert if it stays offline for another "), "minutes", tr(" 分钟仍没恢复，就告警。", " minutes.")],
};

export async function settingsPage(page, app, { rebrand }) {
  const state = session.filters.settings ??= { tab: "rules", q: "", page: 1 };
  const version = session.version;
  const again = () => settingsPage(page, app, { rebrand }), keep = page.scrollTop;
  const names = [...new Set([...app.cars.values()].map((c) => c.fleet).filter(Boolean))];
  const body = await { rules, users, links, audit, base }[state.tab](names, again, rebrand);
  session.check(version);
  if (app.view !== "settings") return;
  page.replaceChildren(el("div", { className: "wrap tight" }, el("div", { className: "lead" }, el("h2", { textContent: tr("系统设置", "Settings") })),
    el("div", {}, tabs(TABS, state.tab, (k) => { state.tab = k; page.scrollTop = 0; again().catch((e) => tell(tr("没有打开", "Unable to open"), e.message)); }), body)));
  page.scrollTop = keep;
}

// ---------- 告警规则 ----------
async function rules(names, again) {
  const list = await api("rules");
  return el("ul", { className: "rules" }, list.map((r) => {
    const inputs = {}, error = el("p", { className: "error", role: "alert" });
    const save = el("button", { type: "button", className: "primary", textContent: tr("保存", "Save"), hidden: true });
    const dirty = () => { save.hidden = false; error.textContent = ""; };
    let fleets = r.fleets;
    const on = el("input", { type: "checkbox", className: "switch", checked: r.enabled, "aria-label": tr(`启用${r.title}`, `Enable ${r.title}`), onchange: dirty });
    const level = choose([[tr("一般", "Warning"), tr("一般", "Warning")], [tr("严重", "Critical"), tr("严重", "Critical")]], r.level, dirty, tr(`${r.title}的级别`, `${r.title} severity`));
    const scope = link("", () => ask({ title: tr(`${r.title}对哪些车队生效`, `Fleet access for ${r.title}`), fields: [{ name: "fleets", label: tr("车队", "Fleet"), type: "fleets", names, all: true }], values: { fleets }, action: tr("确定", "Confirm"),
      save: async (v) => { fleets = v.fleets; name(); dirty(); } }), "do");
    const name = () => (scope.textContent = fleets ? fleets.join(tr("、", ", ")) : tr("全部车队", "All fleets"));
    name();
    save.onclick = async () => {
      save.disabled = true;
      try {
        const params = Object.fromEntries(Object.entries(inputs).map(([k, i]) => { if (i.value === "") throw new Error(tr("请把数值填完整", "Complete all numeric fields")); return [k, Number(i.value)]; }));
        await api(`rules/${r.kind}`, { enabled: on.checked, level: level.value, params, fleets }, "PUT");
        await again();
      } catch (e) { error.textContent = e.message; save.disabled = false; }
    };
    const words = SAY[r.kind].map((w) => {
      if (!(w in r.params)) return w;
      const [min, max] = r.limits[w];
      return (inputs[w] = el("input", { type: "number", min, max, step: "any", value: r.params[w], oninput: dirty, "aria-label": tr(`${r.title}：${min} 到 ${max}`, `${r.title}, ${min} to ${max}`) }));
    });
    return el("li", { className: r.enabled ? "" : "off" }, on, el("div", {}, el("h3", { textContent: r.title }), el("p", { className: "say-rule" }, words), error), el("div", { className: "scope" }, scope, level), save);
  }), el("li", { className: "tail quiet", textContent: tr("紧急求助、疲劳、接打电话、车道偏离等告警由车上设备判断，收到就告警，不需要设置。", "Emergency, fatigue, phone use and lane departure alerts are detected by the terminal and appear immediately. No rule configuration is needed.") }));
}

// ---------- 账号 ----------
async function users(names, again) {
  const list = await api("users");
  const edit = (u) => ask({ title: u ? tr(`修改账号 ${u.name}`, `Edit account ${u.name}`) : tr("新建账号", "Add account"), values: u ?? {}, fields: [
    { name: "name", label: tr("账号", "Username"), required: true, half: true, attrs: { pattern: "[A-Za-z0-9_.\\-]{2,40}", title: tr("2 到 40 位字母、数字", "2 to 40 letters, digits, underscores, periods or hyphens") } },
    { name: "display", label: tr("姓名", "Name"), required: true, half: true, attrs: { maxLength: 20 } },
    { name: "role", label: tr("岗位", "Role"), type: "select", options: [["dispatcher", tr("调度员：处理告警、喊话、管理围栏", "Dispatcher — alerts, messages and geofences")], ["viewer", tr("只读：只能查看", "Viewer — read-only access")], ["admin", tr("管理员：全部功能，不限车队", "Administrator — full access to all fleets")]] },
    { name: "fleets", label: tr("能看到哪些车队", "Fleet access"), type: "fleets", names, all: true },
    { name: "password", label: u ? tr("重设密码（不改就留空）", "New password (leave blank to keep)") : tr("初始密码", "Initial password"), type: "password", required: !u, attrs: { minLength: 8 }, hint: tr("至少 8 位", "At least 8 characters") },
    ...(u ? [{ name: "active", label: tr("可以登录", "Allow sign-in"), type: "check" }] : []),
  ], save: async (v) => { await api(u ? `users/${u.id}` : "users", { active: true, ...v, password: v.password || null }, u ? "PUT" : "POST"); await again(); } });
  return el("section", {}, el("div", { className: "headrow" }, el("p", { className: "quiet", textContent: tr("改了岗位、车队或密码后，对方需要重新登录。", "Changing a role, fleet access or password requires the user to sign in again.") }), el("button", { type: "button", className: "primary", textContent: tr("新建账号", "Add account"), onclick: () => edit() })),
    table([[tr("账号", "Username")], [tr("姓名", "Name")], [tr("岗位", "Role")], [tr("能看到的车队", "Fleet access")], [tr("最近登录", "Last sign-in")], [tr("状态", "Status")], [""]], list.map((u) => el("tr", {}, td(u.name, "strong"), td(u.display), td(ROLE[u.role]), td(u.fleets ? u.fleets.join(tr("、", ", ")) : tr("全部车队", "All fleets")),
      td(u.last_login ? stamp(u.last_login) : tr("没有登录过", "Never signed in")), td(u.active ? (u.id === session.user.id ? tr("你自己", "You") : tr("正常", "Active")) : tr("已停用", "Inactive"), u.active ? "" : "todo"), el("td", { className: "r" }, link(tr("修改", "Edit"), () => edit(u), "do"))))));
}

// ---------- 接口和推送 ----------
async function links(names, again) {
  const version = session.version;
  const [keys, { hooks, recent }] = await Promise.all([api("keys"), api("hooks")]);
  session.check(version);
  const addKey = () => ask({ title: tr("新建接口密钥", "Create API key"), intro: tr("给别的系统读取车辆、告警和行程用。只能读，不能改。", "Give another system read-only access to vehicles, alerts and trips."), action: tr("生成", "Generate"), fields: [
    { name: "name", label: tr("给谁用", "Key name"), required: true, attrs: { maxLength: 30, placeholder: tr("例如：仓储系统", "Warehouse system") } }, { name: "fleets", label: tr("能看到哪些车队", "Fleet access"), type: "fleets", names, all: true }],
    save: async (v) => { const { key } = await api("keys", v); session.check(version); await again(); setTimeout(() => { if (version === session.version) tell(tr("密钥只显示这一次，请现在保存", "Save this key now. It is shown only once."), el("code", { textContent: key }), tr("调用时放在请求头里：", "Include it in the request header."), el("code", { textContent: `Authorization: Bearer ${key.slice(0, 9)}…` })); }); } });
  const editHook = (h) => ask({ title: h ? tr("修改推送", "Edit webhook") : tr("新建推送", "Add webhook"), intro: tr("告警一产生，就把内容发到这个地址。对方没收到会自动重发，最多重发 5 次。", "Send new alerts to this URL. Failed deliveries are retried up to 5 times."), values: h ?? {}, fields: [
    { name: "name", label: tr("名称", "Name"), required: true, attrs: { maxLength: 30 } }, { name: "url", label: tr("接收地址", "Receiver URL"), type: "url", required: true, attrs: { pattern: "https?://.+", placeholder: "https://" } },
    { name: "serious_only", label: tr("只推送严重告警", "Critical alerts only"), type: "check" }, { name: "active", label: tr("启用", "Enabled"), type: "check", on: true }],
    save: async (v) => { await api(h ? `hooks/${h.id}` : "hooks", v, h ? "PUT" : "POST"); await again(); } });
  const test = async (h) => { const r = await api(`hooks/${h.id}/test`, {}); session.check(version); tell(r.ok ? tr("对方收到了", "Delivered") : tr("没有送达", "Delivery failed"), tr(`${h.name}返回：${r.answer}`, `${h.name} returned ${r.answer}`)); };
  const secret = (h) => tell(tr(`${h.name}的签名密钥`, `Signing key for ${h.name}`), tr("接收方用它核对消息是不是本平台发的。", "The receiver uses this key to verify that messages came from this platform."), el("code", { textContent: h.secret }), tr("算法：HMAC-SHA256，内容为请求头 X-Viot-Time 的值、一个换行符和请求正文，结果与 X-Viot-Sign 比较。", "Use HMAC-SHA256 on the X-Viot-Time header value, a newline and the request body. Compare the result with X-Viot-Sign."));
  return [el("section", {}, el("div", { className: "headrow" }, el("div", {}, el("h3", { textContent: tr("告警推送", "Alert webhooks") }), el("p", { className: "quiet", textContent: tr("把告警实时送到客户自己的系统。", "Deliver alerts to your own systems in real time.") })), el("button", { type: "button", className: "primary", textContent: tr("新建推送", "Add webhook"), onclick: () => editHook() })),
    table([[tr("名称", "Name")], [tr("接收地址", "Receiver URL")], [tr("内容", "Content")], [tr("已送达", "Delivered"), "r"], [tr("等待重发", "Awaiting retry"), "r"], [tr("失败", "Failed"), "r"], [""]], hooks.map((h) => el("tr", {}, td(h.name, "strong"), td(h.url, "note"), td(h.active ? (h.serious_only ? tr("严重告警", "Critical alerts") : tr("全部告警", "All alerts")) : tr("已停用", "Inactive")), td(comma(h.done), "r"), td(h.wait, "r"), td(h.failed, h.failed ? "r todo" : "r"),
      el("td", { className: "r acts" }, link(tr("测试", "Test"), () => test(h).catch((e) => { if (!e.silent) tell(tr("没有送达", "Delivery failed"), e.message); }), "do"), link(tr("密钥", "Key"), () => secret(h), "do"), link(tr("修改", "Edit"), () => editHook(h), "do"), link(tr("删除", "Delete"), () => sure(tr(`删除“${h.name}”？`, `Delete ${h.name}?`), tr("还没送达的消息也会一起删除。", "Pending deliveries will also be deleted."), tr("删除", "Delete"), async () => { await api(`hooks/${h.id}`, undefined, "DELETE"); await again(); }), "do")))), tr("还没有推送", "No webhooks yet")),
    recent.length > 0 && el("details", { className: "more-list" }, el("summary", { textContent: tr("最近的推送", "Recent deliveries") }), table([[tr("时间", "Time")], [tr("内容", "Content")], [tr("发给", "Recipient")], [tr("结果", "Result")], [tr("对方返回", "Response")], [tr("次数", "Count"), "r"]], recent.map((r) => el("tr", {}, td(stamp(r.created_at)), td(r.title), td(r.name), td({ done: tr("已送达", "Delivered"), wait: tr("等待重发", "Awaiting retry"), failed: tr("失败", "Failed") }[r.status], r.status === "failed" ? "todo" : ""), td(r.answer), td(r.tries, "r")))))),
  el("section", {}, el("div", { className: "headrow" }, el("div", {}, el("h3", { textContent: tr("接口密钥", "API keys") }), el("p", { className: "quiet", textContent: tr("别的系统凭密钥读取数据。", "Other systems use API keys to read data.") })), el("button", { type: "button", className: "primary", textContent: tr("新建密钥", "Create key"), onclick: addKey })),
    table([[tr("名称", "Name")], [tr("密钥开头", "Key prefix")], [tr("能看到的车队", "Fleet access")], [tr("建立时间", "Created")], [tr("最近使用", "Last used")], [""]], keys.map((k) => el("tr", {}, td(k.name, "strong"), td(`${k.hint}…`), td(k.fleets ? k.fleets.join(tr("、", ", ")) : tr("全部车队", "All fleets")), td(stamp(k.created_at)), td(k.last_used ? stamp(k.last_used) : tr("还没用过", "Never used")),
      el("td", { className: "r" }, link(tr("作废", "Revoke"), () => sure(tr(`作废“${k.name}”的密钥？`, `Revoke the key for ${k.name}?`), tr("作废后，用它的系统马上读不到数据，不能恢复。", "Revocation immediately removes access for systems using this key and cannot be undone."), tr("作废", "Revoke"), async () => { await api(`keys/${k.id}`, undefined, "DELETE"); await again(); }), "do")))), tr("还没有密钥", "No API keys yet")))];
}

// ---------- 日志 ----------
async function audit(names, again) {
  const state = session.filters.settings;
  const { items, total } = await api(`audit?q=${encodeURIComponent(state.q)}&page=${state.page}`), pages = Math.max(1, Math.ceil(total / 50));
  const search = el("input", { type: "search", value: state.q, placeholder: tr("搜人、操作或对象", "Search user, action or target"), "aria-label": tr("搜索日志", "Search audit log"), onchange: () => { state.q = search.value; state.page = 1; again(); } });
  const turn = (n) => () => { state.page += n; again(); };
  return el("section", {}, el("div", { className: "headrow" }, el("p", { className: "quiet", textContent: tr(`共 ${comma(total)} 条。谁在什么时候改了什么，都记在这里，不能修改。`, `${comma(total)} records. This permanent log records who changed what and when.`) }), search),
    table([[tr("时间", "Time")], [tr("谁", "User")], [tr("做了什么", "Action")], [tr("对象", "Target")], [tr("内容", "Content")]], items.map((r) => el("tr", {}, td(stamp(r.at)), td(r.who, "strong"), td(r.action), td(r.target), td(r.detail, "note"))), tr("没有符合条件的记录", "No matching records")),
    pages > 1 && el("div", { className: "pager" }, el("button", { type: "button", textContent: tr("上一页", "Previous"), disabled: state.page <= 1, onclick: turn(-1) }), el("span", { textContent: tr(`第 ${state.page} 页，共 ${pages} 页`, `Page ${state.page} of ${pages}`) }), el("button", { type: "button", textContent: tr("下一页", "Next"), disabled: state.page >= pages, onclick: turn(1) })));
}

// ---------- 平台 ----------
async function base(names, again, rebrand) {
  const s = await api("settings"), error = el("p", { className: "error", role: "alert" }), done = el("p", { className: "good" });
  const brand = el("input", { value: s.brand, minLength: 2, maxLength: 20, required: true }), days = el("input", { type: "number", min: 7, max: 1095, value: s.keep_days, required: true });
  return el("form", { className: "plain", onsubmit: async (e) => {
    e.preventDefault(); error.textContent = done.textContent = "";
    try { await api("settings", { brand: brand.value, keep_days: Number(days.value) }, "PUT"); rebrand(brand.value.trim()); done.textContent = tr("已保存", "Saved"); } catch (err) { error.textContent = err.message; }
  } }, el("label", {}, tr("平台名称", "Platform name"), brand, el("small", { textContent: tr("显示在登录页和左上角", "Shown on the sign-in page and in the top-left corner") })), el("label", {}, tr("原始轨迹保留天数", "Raw track retention (days)"), days, el("small", { textContent: tr(`超过的部分每天自动清理。行程、里程和告警长期保留。数据库现在 ${comma(s.size / 1048576)} MB。`, `Older raw tracks are removed daily. Trips, mileage and alerts are retained. Database size is ${comma(s.size / 1048576)} MB.`) })), error, done, el("div", {}, el("button", { className: "primary", textContent: tr("保存", "Save") })));
}
