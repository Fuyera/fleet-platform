export const EN = globalThis.document?.documentElement.lang === "en";
export const t = (zh, en) => EN ? en : zh;

export const $ = (s, root = document) => root.querySelector(s);

/** 建元素。文字都走文本节点，终端报来的内容不会变成 HTML。 */
export function el(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k in node && k !== "list") node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  return node;
}
export function svg(tag, props = {}, ...kids) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(props)) k.startsWith("on") ? (node[k] = v) : node.setAttribute(k, v);
  node.append(...kids.flat().filter(Boolean));
  return node;
}
const timeZone = t("Asia/Shanghai", "Asia/Singapore");
const formatTime = (sec) => new Intl.DateTimeFormat(t("zh-CN", "en-GB"), {
  timeZone, hourCycle: "h23", hour: "2-digit", minute: "2-digit", ...(sec && { second: "2-digit" }),
});
const shortTime = formatTime(false), longTime = formatTime(true);
export const clock = (ms, sec = false) => (sec ? longTime : shortTime).format(ms);
export function ago(ms, now) {
  const s = Math.max(0, (now - ms) / 1000);
  return s < 60 ? t("刚刚", "Just now") : s < 3600 ? `${Math.floor(s / 60)}${t(" 分钟前", " min ago")}` : clock(ms);
}
export const comma = (n) => Math.round(n).toLocaleString("en-US");

const day = new Intl.DateTimeFormat("en-CA", { timeZone });
const shortDate = new Intl.DateTimeFormat("en-GB", { timeZone, day: "numeric", month: "short" });
/** 报表查询使用本地日期，写成 2026-12-26。 */
export const dateOf = (ms) => day.format(ms);
export const stamp = (ms) => `${EN ? shortDate.format(ms) : dateOf(ms).slice(5).replace("-", "/")} ${clock(ms)}`;
export function lasting(ms) {
  const m = Math.max(1, Math.round(ms / 60_000));
  if (EN) return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}`;
  return m < 60 ? `${m} 分钟` : `${Math.floor(m / 60)} 小时${m % 60 ? ` ${m % 60} 分` : ""}`;
}

const requests = new Set();
export const session = {
  user: null, version: 0, filters: {}, onLost: () => {},
  change(user) {
    this.version++;
    this.user = user;
    this.filters = {};
    for (const request of requests) request.abort();
    requests.clear();
  },
  check(version) {
    if (version !== this.version) throw Object.assign(new Error(t("登录已切换", "Session changed")), { name: "AbortError", silent: true });
  },
};
const RANK = { viewer: 0, dispatcher: 1, admin: 2 };
export const can = (role) => RANK[session.user?.role] >= RANK[role];

export async function api(path, body, method = body === undefined ? "GET" : "POST") {
  const raw = body instanceof Blob, version = session.version, request = new AbortController();
  requests.add(request);
  try {
    const r = await fetch(`/api/${path}`, { method, signal: request.signal, ...(body !== undefined && {
      headers: { "Content-Type": raw ? "text/csv" : "application/json" }, body: raw ? body : JSON.stringify(body) }) });
    const data = await r.json().catch(() => ({}));
    session.check(version);
    if (r.status === 401 && session.user) session.onLost();
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : t("填写的内容不符合要求", "Check the form fields and try again."));
    return data;
  } catch (error) {
    session.check(version);
    throw error;
  } finally { requests.delete(request); }
}

const tip = () => $("#tip");
export function showTip(e, ...lines) {
  const t = tip();
  t.replaceChildren(...lines.map((l) => el("div", { textContent: l })));
  t.hidden = false;
  const w = t.offsetWidth, h = t.offsetHeight;
  t.style.left = `${Math.min(innerWidth - w - 8, Math.max(8, e.clientX - w / 2))}px`;
  t.style.top = `${e.clientY - h - 14 < 8 ? e.clientY + 18 : e.clientY - h - 14}px`;
}
export const hideTip = () => (tip().hidden = true);

/** 一辆车现在算行驶、等候、停靠还是离线，各个页面都问这里，说法才一致。 */
export function stateOf(c) {
  if (c.status === "never") return { key: "off", text: t("从未上线", "Never connected") };
  if (c.status === "offline") return { key: "off", text: t("离线", "Offline") };
  if (c.status === "pending") return { key: "off", text: t("状态待确认", "Pending") };
  if (!c.latest) return { key: "waiting", text: t("等待上报", "Awaiting data") };
  if (!c.latest.fixed) return { key: "waiting", text: t("未定位", "No GPS fix") };
  if (c.latest.speed > 3) return { key: "go", text: t("行驶", "Moving") };
  return c.latest.acc ? { key: "stop", text: t("停车等候", "Idling") } : { key: "park", text: t("停靠", "Parked") };
}

export function byFleet(cars) {
  const groups = new Map();
  for (const car of cars) {
    const name = car.fleet || t("未分组", "Unassigned");
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(car);
  }
  return groups;
}
