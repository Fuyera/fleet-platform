import { t as tr, $, api, el, session } from "./util.js";

const ROLES = [
  ["admin", tr("平台管理员", "Administrator"), tr("全部功能，包括账号、规则和推送", "Manage all fleets, accounts, rules and integrations.")],
  ["dispatcher", tr("车队调度员", "Dispatcher"), tr("只看自己的两个车队，可以处理告警和喊话", "Review alerts and message drivers in two fleets.")],
  ["viewer", tr("客户访客", "Guest"), tr("只能查看，不能改动", "View all fleets with read-only access.")],
];

/** 登录卡片。演示模式先给岗位入口；第一次启动先建管理员。 */
export function showLogin(info, enter) {
  const box = $("#login"), error = el("p", { className: "error", role: "alert" });
  const go = async (path, body, button) => {
    const version = session.version;
    error.textContent = "";
    button.disabled = true;
    try { const user = await api(path, body); session.check(version); enter(user); }
    catch (e) { error.textContent = e.message; button.disabled = false; }
  };
  const field = (label, props) => el("label", {}, label, el("input", { required: true, ...props }));
  const form = (first) => el("form", { onsubmit: (e) => {
    e.preventDefault();
    const d = Object.fromEntries(new FormData(e.target));
    if (first && d.password !== d.again) { error.textContent = tr("两次输入的密码不一样", "The passwords don’t match."); return; }
    go(first ? "setup" : "login", { name: d.name, password: d.password }, $(".primary", e.target));
  } },
    field(tr("账号", "Username"), { name: "name", autocomplete: "username", maxLength: 40 }),
    field(tr("密码", "Password"), { name: "password", type: "password", autocomplete: first ? "new-password" : "current-password", ...(first && { minLength: 8 }) }),
    first && field(tr("再输一次密码", "Confirm password"), { name: "again", type: "password", autocomplete: "new-password" }),
    error, el("button", { className: "primary", textContent: first ? tr("建立账号并进入", "Create account and sign in") : tr("登录", "Sign in") }));

  // 公开的演示信息预填在可见字段里，客户无需抄写，也不会误填自己的密码。
  const guest = () => {
    const { name, password } = info.demo_guest;
    return el("form", { className: "guest", autocomplete: "off", onsubmit: (e) => {
      e.preventDefault();
      const fields = Object.fromEntries(new FormData(e.currentTarget));
      go("demo/enter", { role: "viewer", name: fields.name.trim(), password: fields.password }, $(".primary", e.currentTarget));
    } },
      field(tr("演示账号", "Demo username"), { name: "name", value: name, placeholder: name, spellcheck: false, autocapitalize: "none", maxLength: 40 }),
      field(tr("演示密码", "Demo password"), { name: "password", type: "text", value: password, placeholder: password, inputMode: "numeric", maxLength: 40 }),
      error, el("button", { type: "submit", className: "primary", textContent: tr("进入演示", "Enter demo") }));
  };
  const roles = () => [el("ul", {}, ROLES.map(([role, name, what]) => el("li", {}, el("button", { type: "button", onclick: (e) => go("demo/enter", { role }, e.currentTarget) },
    el("strong", { textContent: name }), el("span", { textContent: what }))))), error,
    el("button", { type: "button", className: "link other", textContent: tr("用账号密码登录", "Sign in with a username and password"), onclick: () => { error.textContent = ""; body.replaceChildren(form(false)); $("input", body).focus(); } })];
  const body = el("div", {}, info.viewer_only ? guest() : info.demo ? roles() : form(info.first));
  const words = info.viewer_only ? tr("访客只读，车辆和运营数据均为模拟数据。", "This demo is read-only. All vehicles and fleet activity are simulated.") : info.demo ? tr("选一个岗位进入演示。数据全部是模拟的。", "Choose a role to explore the simulated fleet.") : info.first ? tr("第一次使用，先建立管理员账号。密码至少 8 位。", "Create an administrator account. Use at least 8 characters for your password.") : tr("请登录", "Sign in to continue.");
  box.replaceChildren(el("div", {}, el("h2", { textContent: info.brand }), el("p", { textContent: words }), body));
  box.hidden = false;
  if (!info.demo) $("input", box).focus();
}
