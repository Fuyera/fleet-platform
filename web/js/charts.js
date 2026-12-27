import { t as tr, clock, comma, el, hideTip, showTip, svg } from "./util.js";

const DAY = 86_400_000;

/** 时间轴。fleet 模式画每 10 分钟的行驶车辆数；车辆模式画全天车速。两种模式都把安全事件标在上沿。 */
export function ribbon(box, { start, now, area, top, marks, unit, head, onSeek, onMark, stepped }) {
  const w = box.clientWidth, h = box.clientHeight, base = h - 18, sky = 14;
  const x = (t) => ((t - start) / DAY) * w, y = (v) => base - (Math.min(v, top) / top) * (base - sky - 4);
  const root = svg("svg", { width: w, height: h, viewBox: `0 0 ${w} ${h}`, role: "img", "aria-label": tr("今日时间轴", "Today’s timeline") });
  for (let i = 0; i <= 24; i += 2) {
    const px = Math.min(w - 0.5, Math.max(0.5, x(start + i * 3_600_000)));
    root.append(svg("line", { x1: px, x2: px, y1: sky, y2: base, class: "grid" }));
    if (i < 24 && (w >= 480 || i % 4 === 0)) { const t = svg("text", { x: px + (i ? 0 : 1), y: h - 4, class: "axis", "text-anchor": i ? "middle" : "start" }); t.textContent = `${i}:00`; root.append(t); }
  }
  root.append(svg("line", { x1: 0, x2: w, y1: base, y2: base, class: "axisline" }));
  let edge = "", fill = "", prev = null;
  for (const [t, v] of area) {
    const gap = !prev || t - prev[0] > 180_000 && !stepped;
    if (gap && prev) fill += `L${x(prev[0]).toFixed(1)} ${base}Z`;
    if (gap) { fill += `M${x(t).toFixed(1)} ${base}`; edge += `M${x(t).toFixed(1)} ${y(v).toFixed(1)}`; }
    else edge += `L${x(t).toFixed(1)} ${y(v).toFixed(1)}`;
    fill += `L${x(t).toFixed(1)} ${y(v).toFixed(1)}`;
    prev = [t, v];
  }
  if (prev) root.append(svg("path", { d: `${fill}L${x(prev[0]).toFixed(1)} ${base}Z`, class: "area" }), svg("path", { d: edge, class: "edge" }));
  const nowX = x(now);
  root.append(svg("line", { x1: nowX, x2: nowX, y1: 2, y2: base, class: "now" }));
  const cursor = svg("line", { x1: 0, x2: 0, y1: 2, y2: base, class: "cursor", visibility: "hidden" });
  root.append(cursor);
  const marker = svg("g", {}, svg("line", { y1: 2, y2: base, class: "head" }), svg("circle", { cy: base, r: 5, class: "headdot" }));
  const moveHead = (ts) => {
    marker.setAttribute("visibility", ts == null ? "hidden" : "visible");
    if (ts != null) marker.setAttribute("transform", `translate(${x(ts)} 0)`);
  };
  root.append(marker);
  moveHead(head);

  const find = (e) => {
    const t = start + ((e.clientX - root.getBoundingClientRect().left) / w) * DAY;
    let lo = 0, hi = area.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (area[mid][0] < t) lo = mid + 1;
      else hi = mid;
    }
    const left = area[lo - 1], right = area[lo];
    return !right || (left && t - left[0] <= right[0] - t) ? left : right;
  };
  // 捕获指针的容器不会随新位置推送重建，拖出边界再回来仍能连续定位。
  box.onpointermove = (e) => {
    const p = find(e);
    if (!p) return;
    cursor.setAttribute("x1", x(p[0])); cursor.setAttribute("x2", x(p[0]));
    cursor.setAttribute("visibility", "visible");
    showTip(e, clock(p[0]), `${Math.round(p[1])} ${unit}`);
    if (box.hasPointerCapture(e.pointerId)) onSeek?.(p[0]);
  };
  box.onpointerleave = box.onlostpointercapture = () => { hideTip(); cursor.setAttribute("visibility", "hidden"); };
  root.classList.toggle("seek", !!onSeek);
  box.onpointerdown = onSeek ? (e) => {
    if (e.button !== 0 || !e.isPrimary) return;
    const p = find(e);
    if (!p) return;
    e.preventDefault();
    box.setPointerCapture(e.pointerId);
    onSeek(p[0]);
  } : null;
  box.onpointerup = (e) => {
    if (!box.hasPointerCapture(e.pointerId)) return;
    const p = find(e);
    box.releasePointerCapture(e.pointerId);
    if (p) onSeek?.(p[0]);
    hideTip(); cursor.setAttribute("visibility", "hidden");
  };
  box.onpointercancel = (e) => {
    if (box.hasPointerCapture(e.pointerId)) box.releasePointerCapture(e.pointerId);
    hideTip(); cursor.setAttribute("visibility", "hidden");
  };
  for (const m of marks) {
    root.append(svg("path", {
      d: `M${x(m.ts)} ${sky - 1}l-3.6 -9h7.2z`, class: m.level === tr("严重", "Critical") ? "mark serious" : "mark",
      onpointermove: (e) => { e.stopPropagation(); showTip(e, m.title, clock(m.ts)); },
      onpointerdown: (e) => { e.stopPropagation(); hideTip(); onMark(m); },
    }));
  }
  box.replaceChildren(root);
  return moveHead;
}

/** 事件前后的车速曲线，或最近几分钟车速。 */
export function speedLine(points, { limit, at, w = 304, h = 96 }) {
  const t0 = points[0].ts, t1 = points.at(-1).ts, top = Math.max(90, limit + 10);
  const x = (t) => 2 + ((t - t0) / Math.max(1, t1 - t0)) * (w - 4), y = (v) => h - 16 - (v / top) * (h - 24);
  const d = points.map((p, i) => `${i ? "L" : "M"}${x(p.ts).toFixed(1)} ${y(p.speed).toFixed(1)}`).join("");
  const text = (px, py, s, anchor = "start") => { const t = svg("text", { x: px, y: py, class: "axis", "text-anchor": anchor }); t.textContent = s; return t; };
  const root = svg("svg", { viewBox: `0 0 ${w} ${h}`, class: "speedline", role: "img", "aria-label": tr("车速曲线", "Speed over time") },
    svg("line", { x1: 0, x2: w, y1: y(0), y2: y(0), class: "axisline" }), svg("line", { x1: 0, x2: w, y1: y(limit), y2: y(limit), class: "limit" }),
    text(0, y(limit) - 4, `${tr("限速", "Limit")} ${limit}`),
    svg("path", { d: `${d}L${x(t1)} ${y(0)}L${x(t0)} ${y(0)}Z`, class: "area" }), svg("path", { d, class: "edge" }),
    text(0, h - 3, clock(t0, true)), text(w, h - 3, clock(t1, true), "end"));
  if (at) {
    const near = points.reduce((a, p) => (Math.abs(p.ts - at) < Math.abs(a.ts - at) ? p : a));
    root.append(svg("line", { x1: x(at), x2: x(at), y1: 4, y2: y(0), class: "head" }), svg("circle", { cx: x(near.ts), cy: y(near.speed), r: 4.5, class: "headdot" }));
  }
  root.onpointermove = (e) => {
    const box = root.getBoundingClientRect(), t = t0 + ((e.clientX - box.left) / box.width) * (t1 - t0);
    const p = points.reduce((a, q) => (Math.abs(q.ts - t) < Math.abs(a.ts - t) ? q : a));
    showTip(e, clock(p.ts, true), `${Math.round(p.speed)} km/h`);
  };
  root.onpointerleave = hideTip;
  return root;
}

/** 单色柱。每根柱都有悬浮提示，最后一根（今天）用强调色。 */
export function bars(values, labels, { w = 300, h = 60, unit = "", axis = false, digits = 0 } = {}) {
  const top = Math.max(...values, 1), step = w / values.length, foot = axis ? 28 : 0, head = axis ? 26 : 0, bw = Math.min(44, step * 0.62);
  const caption = (v) => v == null ? tr("里程不足", "Insufficient mileage") : `${v.toFixed(digits)} ${unit}`;
  const root = svg("svg", { viewBox: `0 0 ${w} ${h}`, class: "bars", role: "img", "aria-label": labels.map((l, i) => `${l} ${caption(values[i])}`).join(tr("，", ", ")) });
  values.forEach((v, i) => {
    const bh = Math.max(1, (v / top) * (h - foot - head)), px = i * step + (step - bw) / 2, py = h - foot - bh, r = Math.min(3, bh);
    root.append(
      svg("path", { d: `M${px} ${py + bh}V${py + r}q0 ${-r} ${r} ${-r}h${bw - 2 * r}q${r} 0 ${r} ${r}V${py + bh}Z`, class: i === values.length - 1 ? "bar today" : "bar" }),
      svg("rect", { x: i * step, y: 0, width: step, height: h, fill: "transparent", onpointermove: (e) => showTip(e, labels[i], caption(v)), onpointerleave: hideTip }));
    if (axis) {
      const a = svg("text", { x: px + bw / 2, y: h - 4, class: "axis", "text-anchor": "middle" }), b = svg("text", { x: px + bw / 2, y: py - 5, class: "value", "text-anchor": "middle" });
      a.textContent = labels[i];
      b.textContent = v == null ? "—" : v.toFixed(digits);
      root.append(a, b);
    }
  });
  if (axis) root.append(svg("line", { x1: 0, x2: w, y1: h - foot, y2: h - foot, class: "axisline" }));
  return root;
}

/** 日期 × 小时热力图，单一色相由浅到深。 */
export function heatmap(rows, labels, future) {
  const top = Math.max(1, ...rows.flat());
  const grid = el("div", { className: "heat", role: "img", "aria-label": tr("各日各时段的事件数", "Incidents by day and hour") });
  rows.forEach((row, d) => {
    grid.append(el("span", { className: "axis", textContent: labels[d] }));
    row.forEach((v, hour) => {
      const none = d === rows.length - 1 && hour > future;
      const cell = el("i", { className: none ? "none" : "" });
      if (!none) {
        cell.style.setProperty("--v", `${Math.round((v / top) * 100)}%`);
        cell.onpointermove = (e) => showTip(e, `${labels[d]} ${hour}:00${tr(" 到 ", "–")}${hour + 1}:00`, `${comma(v)} ${tr("起", v === 1 ? "event" : "events")}`);
        cell.onpointerleave = hideTip;
      }
      grid.append(cell);
    });
  });
  grid.append(el("span"));
  for (let i = 0; i < 24; i++) grid.append(el("span", { className: "axis hour", textContent: i % 3 ? "" : i }));
  return grid;
}
