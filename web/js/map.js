import * as maplibre from "../vendor/maplibre-gl.mjs";
import { driveLoop } from "./drive.js";
import { onlineMap } from "./basemap.js";
import { el, EN, t as tr, stateOf } from "./util.js";

maplibre.setWorkerUrl(new URL("../vendor/maplibre-gl-worker.mjs", import.meta.url).href);

const PAINT = {
  day: {
    ground: "#dfe5e8", water: "#9fc3d4", green: "#c9dac6", casing: "#c3ced3", road: "#ffffff", main: "#fffdf6",
    low: "#eef2f5", high: "#ffffff", text: "#4a5d69", halo: "#eef2f3", place: "#2b3f4c", waterText: "#53819a",
    go: "#0b5fae", stop: "#5f7583", park: "#8d9da6", off: "#b3bdc3", alert: "#d23b2f", trail: "#0b5fae", light: 0.2, edge: "#ffffff", zone: "#6b4bb0",
  },
  night: {
    ground: "#1b2831", water: "#12394d", green: "#20352f", casing: "#1b2831", road: "#3a4d5a", main: "#5a6d78",
    low: "#304351", high: "#54707f", text: "#9db0bc", halo: "#1b2831", place: "#c9d6dd", waterText: "#5f9ab8",
    go: "#5cb8ff", stop: "#a9bac4", park: "#7b8e99", off: "#566873", alert: "#ff6a55", trail: "#5cb8ff", light: 0.22, edge: "#0f1a21", zone: "#bda2ff",
  },
};
const HOME = EN
  ? { center: [103.846, 1.303], zoom: 12.7, pitch: 46, bearing: -15 }
  : { center: [120.192, 30.243], zoom: 12.75, pitch: 57, bearing: -24 };
const LOGIN = EN ? { center: [103.853, 1.29], zoom: 13.65, pitch: 49, bearing: -15 } : HOME;
const KX = 111320 * Math.cos(((EN ? HOME.center[1] : 30.25) * Math.PI) / 180);
const empty = { type: "FeatureCollection", features: [] };
const point = (at, properties) => ({ type: "Feature", properties, geometry: { type: "Point", coordinates: at } });
const line = (coordinates, properties = {}) => ({ type: "Feature", properties, geometry: { type: "LineString", coordinates } });
const area = (ring, properties) => ({ type: "Feature", properties, geometry: { type: "Polygon", coordinates: [[...ring, ring[0]]] } });
const metres = (a, b) => Math.hypot((a[0] - b[0]) * KX, (a[1] - b[1]) * 111320);
/** 围栏的边界点。圆用 72 边形画。 */
export function outline(z) {
  if (z.shape !== "circle") return z.points;
  const [x, y] = z.points[0];
  return Array.from({ length: 72 }, (_, i) => [x + (Math.cos(i * Math.PI / 36) * z.radius) / KX, y + (Math.sin(i * Math.PI / 36) * z.radius) / 111320]);
}
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;

function arrow(fill, edge) {
  const c = document.createElement("canvas"), g = c.getContext("2d");
  c.width = c.height = 80;
  g.translate(40, 40);
  g.beginPath(); g.moveTo(0, -29); g.lineTo(20, 24); g.quadraticCurveTo(0, 11, -20, 24); g.closePath();
  g.lineJoin = "round"; g.lineWidth = 9; g.strokeStyle = edge; g.stroke();
  g.fillStyle = fill; g.fill();
  return g.getImageData(0, 0, 80, 80);
}

function offlineMap(p) {
  const local = (name) => ({ type: "geojson", data: new URL(`../city/${EN ? "sg-" : ""}${name}.json`, import.meta.url).href });
  const width = (k) => ["interpolate", ["exponential", 1.6], ["zoom"], 11, ["*", k, ["match", ["get", "c"], 5, 2, 4, 1.8, 3, 1.3, 2, 0.9, 0.5]],
    17, ["*", k, ["match", ["get", "c"], 5, 26, 4, 24, 3, 20, 2, 15, 11]]];
  const font = ["Barlow Semi Condensed"];
  return {
    sources: {
      water: local("water"), green: local("green"), buildings: { ...local("buildings"), maxzoom: 14, tolerance: 0.2 }, places: local("places"),
      roads: { ...local("roads"), attribution: tr('© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap 贡献者</a>', '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a>') },
    },
    layers: [
      { id: "green", type: "fill", source: "green", paint: { "fill-color": p.green, "fill-antialias": false } },
      { id: "water", type: "fill", source: "water", paint: { "fill-color": p.water } },
      { id: "casing", type: "line", source: "roads", filter: ["==", ["get", "t"], 0], layout: { "line-join": "round", "line-cap": "round", "line-sort-key": ["get", "c"] }, paint: { "line-color": p.casing, "line-width": width(1.35) } },
      { id: "road", type: "line", source: "roads", filter: ["==", ["get", "t"], 0], layout: { "line-join": "round", "line-cap": "round", "line-sort-key": ["get", "c"] }, paint: { "line-color": ["case", [">=", ["get", "c"], 4], p.main, p.road], "line-width": width(1) } },
      { id: "tunnel", type: "line", source: "roads", filter: ["==", ["get", "t"], 1], paint: { "line-color": p.casing, "line-width": width(0.7), "line-dasharray": [2, 1.2] } },
    ],
    buildings: [
      { id: "buildings", type: "fill-extrusion", source: "buildings", minzoom: 11.5, paint: {
        "fill-extrusion-color": ["interpolate", ["linear"], ["get", "h"], 0, p.low, 90, p.high],
        "fill-extrusion-height": ["interpolate", ["linear"], ["zoom"], 11.5, 0, 12.4, ["get", "h"]],
        "fill-extrusion-opacity": 0.92 } },
    ],
    labels: [
      { id: "road-name", type: "symbol", source: "roads", minzoom: 13.2, filter: ["all", ["!=", ["get", "n"], ""], ["==", ["get", "l"], 0], [">=", ["get", "c"], ["step", ["zoom"], 3, 14.4, 2]]], layout: { "symbol-placement": "line", "symbol-spacing": 420, "text-field": ["get", "n"], "text-font": font, "text-size": ["interpolate", ["linear"], ["zoom"], 12.6, 11, 16, 14], "text-pitch-alignment": "viewport" }, paint: { "text-color": p.text, "text-halo-color": p.halo, "text-halo-width": 1.6 } },
      { id: "place", type: "symbol", source: "places", filter: ["<=", ["get", "r"], ["step", ["zoom"], 2, 14.5, 3]], layout: { "text-field": ["get", "n"], "text-font": font, "text-size": ["match", ["get", "r"], 1, 13, 12], "text-letter-spacing": 0.08, "text-padding": 14 }, paint: { "text-color": p.place, "text-halo-color": p.halo, "text-halo-width": 1.8, "text-opacity": 0.85 } },
    ],
  };
}

function style(p, config) {
  const base = config?.provider === "local" ? offlineMap(p)
    : config ? onlineMap(config) : { sources: {}, layers: [] };
  const font = ["Barlow Semi Condensed"];
  const live = (extra = {}) => ({ type: "geojson", data: empty, ...extra });
  return {
    version: 8,
    light: { anchor: "map", position: [1.4, 215, 38], color: "#ffffff", intensity: p.light },
    sources: {
      ...base.sources,
      day: live(), trail: live(), tails: live({ lineMetrics: true }), cars: live(), boxes: live(), ghost: live(), pulse: live(), lead: live(),
      zones: live(), draft: live(), handles: live(), route: live(), ends: live(),
    },
    layers: [
      { id: "ground", type: "background", paint: { "background-color": p.ground } },
      ...base.layers,
      { id: "day", type: "line", source: "day", layout: { "line-join": "round" }, paint: { "line-color": p.trail, "line-width": 1.5, "line-opacity": 0.28 } },
      { id: "trail", type: "line", source: "trail", filter: ["==", ["get", "late"], 0], layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": p.trail, "line-width": ["interpolate", ["linear"], ["zoom"], 11, 3, 16, 7], "line-opacity": 0.85 } },
      { id: "trail-late", type: "line", source: "trail", filter: ["==", ["get", "late"], 1], layout: { "line-join": "round" }, paint: { "line-color": "#e08a1e", "line-width": ["interpolate", ["linear"], ["zoom"], 11, 3, 16, 7], "line-dasharray": [1.6, 1] } },
      { id: "lead", type: "line", source: "lead", layout: { "line-cap": "round" }, paint: { "line-color": p.trail, "line-width": ["interpolate", ["linear"], ["zoom"], 11, 3, 16, 7], "line-opacity": 0.85 } },
      { id: "zone-fill", type: "fill", source: "zones", paint: { "fill-color": p.zone, "fill-opacity": ["case", ["get", "on"], 0.24, 0.1] } },
      { id: "route", type: "line", source: "route", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": p.trail, "line-width": 6 } },
      { id: "tails", type: "line", source: "tails", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-width": ["interpolate", ["linear"], ["zoom"], 11, 2.6, 16, 7], "line-gradient": ["interpolate", ["linear"], ["line-progress"], 0, `${p.trail}00`, 1, `${p.trail}b0`] } },
      { id: "pulse", type: "circle", source: "pulse", paint: { "circle-radius": 20, "circle-color": ["case", ["get", "hot"], p.alert, p.go], "circle-opacity": 0.12, "circle-stroke-color": ["case", ["get", "hot"], p.alert, p.go], "circle-stroke-width": 2, "circle-pitch-alignment": "map" } },
      { id: "boxes", type: "fill-extrusion", source: "boxes", minzoom: 14.6, paint: { "fill-extrusion-color": ["get", "color"], "fill-extrusion-base": ["get", "base"], "fill-extrusion-height": ["get", "top"], "fill-extrusion-vertical-gradient": false } },
      ...(base.buildings ?? []),
      { id: "zone-line", type: "line", source: "zones", paint: { "line-color": p.zone, "line-width": ["case", ["get", "on"], 3, 1.5], "line-opacity": 0.85 } },
      ...(base.labels ?? []),
      { id: "zone-name", type: "symbol", source: "zones", minzoom: 12, layout: { "text-field": ["get", "name"], "text-font": font, "text-size": 13.5, "text-padding": 6 }, paint: { "text-color": p.zone, "text-halo-color": p.halo, "text-halo-width": 2 } },
      { id: "draft-fill", type: "fill", source: "draft", filter: ["==", ["geometry-type"], "Polygon"], paint: { "fill-color": p.zone, "fill-opacity": 0.28 } },
      { id: "draft-line", type: "line", source: "draft", paint: { "line-color": p.zone, "line-width": 3 } },
      { id: "ends", type: "circle", source: "ends", paint: { "circle-radius": 8, "circle-color": ["case", ["get", "last"], p.trail, "#ffffff"], "circle-stroke-color": ["case", ["get", "last"], "#ffffff", p.trail], "circle-stroke-width": 4 } },
      { id: "ends-name", type: "symbol", source: "ends", layout: { "text-field": ["get", "name"], "text-font": font, "text-size": 14, "text-offset": [0, 1.1], "text-anchor": "top", "text-allow-overlap": true }, paint: { "text-color": p.place, "text-halo-color": p.halo, "text-halo-width": 2.2 } },
      { id: "cars", type: "symbol", source: "cars", layout: { "icon-image": ["get", "icon"], "icon-size": ["interpolate", ["linear"], ["zoom"], 11, 0.55, 12.8, 0.8, 15, 1], "icon-rotate": ["get", "heading"], "icon-rotation-alignment": "map", "icon-pitch-alignment": "map", "icon-allow-overlap": true, "icon-ignore-placement": true, "symbol-sort-key": ["get", "z"] }, paint: { "icon-opacity": ["interpolate", ["linear"], ["zoom"], 15, 1, 15.7, 0] } },
      { id: "plates", type: "symbol", source: "cars", minzoom: 12.5, layout: { "text-field": ["get", "plate"], "text-font": font, "text-size": 12.5, "text-offset": [0, 1.7], "text-anchor": "top", "text-optional": true, "symbol-sort-key": ["-", 0, ["get", "z"]] }, paint: { "text-color": p.place, "text-halo-color": p.halo, "text-halo-width": 2 } },
      { id: "ghost", type: "circle", source: "ghost", paint: { "circle-radius": 9, "circle-color": "#ffffff", "circle-stroke-color": p.alert, "circle-stroke-width": 4, "circle-pitch-alignment": "map" } },
      { id: "handles", type: "circle", source: "handles", paint: { "circle-radius": 8, "circle-color": "#ffffff", "circle-stroke-color": p.zone, "circle-stroke-width": 4 } },
    ],
  };
}

export class City {
  constructor(box, theme, onPick, onHand, config) {
    this.config = config;
    this.unavailable = !config || !!config.loop;
    this.online = config?.provider === "tianditu";
    this.homeView = this.online ? { ...HOME, bearing: 0, pitch: 0 } : HOME;
    this.theme = theme;
    this.shown = new Map(); // 车辆 -> 正在播放的位移动画
    this.alerts = new Map(); // 车辆 -> 脉冲结束时间
    this.selected = null;
    this.follow = false;
    this.ready = false;
    this.map = new maplibre.Map({
      container: box, style: style(PAINT[theme], this.config), ...this.homeView, maxPitch: this.online ? 40 : 70, minZoom: 10.5, maxZoom: 18, fadeDuration: 0,
      maxBounds: EN ? [[103.69, 1.20], [104.00, 1.43]] : [[119.98, 30.1], [120.4, 30.4]], attributionControl: false, canvasContextAttributes: { antialias: true },
    });
    if (this.online) {
      // 单独留出署名，避免 AttributionControl 在小屏自动折叠。
      const link = el("a", { href: "https://www.tianditu.gov.cn/", target: "_blank", rel: "noopener" }, "www.tianditu.gov.cn");
      const credit = el("div", { className: "map-credit" },
        el("span", {}, "引自天地图 ", link), el("span", {}, "审图号 ", config.review), el("span", {}, "自然资源部 & NavInfo"));
      this.map.getContainer().append(credit);
      this.map.dragRotate.disable();
      this.map.touchZoomRotate.disableRotation();
    } else if (config) {
      this.map.addControl(new maplibre.AttributionControl({ compact: false }), "bottom-right");
    }
    if (!config || this.online) {
      const status = el("div", { className: "map-status", role: "status", hidden: !!config },
        tr("地图暂不可用，请稍后刷新", "Map unavailable. Please refresh later."));
      this.map.getContainer().append(status);
      // 不向日志打印带有浏览器 Key 的请求地址。出错时禁止切回旧数据。
      const failed = new Set();
      this.map.on("error", ({ sourceId }) => {
        if (sourceId && !sourceId.startsWith("tdt-")) return;
        failed.add(sourceId ?? "map");
        status.hidden = false;
      });
      this.map.on("sourcedata", ({ sourceId, isSourceLoaded, tile }) => {
        if (isSourceLoaded && tile?.state === "loaded" && failed.delete(sourceId) && failed.size === 0) status.hidden = true;
      });
    }
    this.map.once("style.load", () => this.icons());
    this.map.once("load", () => { this.ready = true; requestAnimationFrame(this.frame); });
    for (const id of ["cars", "boxes"]) {
      this.map.on("click", id, (e) => { if (!this.draft) onPick(e.features[0].properties.id); });
      this.map.on("mouseenter", id, () => (this.map.getCanvas().style.cursor = "pointer"));
      this.map.on("mouseleave", id, () => (this.map.getCanvas().style.cursor = ""));
    }
    for (const type of ["dragstart", "wheel", "touchstart"]) this.map.on(type, () => { this.unfollow(); onHand(); });
    this.map.on("click", (e) => this.draw(e.lngLat));
    this.map.on("click", "zone-fill", (e) => { if (!this.draft && this.onZone) this.onZone(e.features[0].properties.id); });
    for (const [down, move, up] of [["mousedown", "mousemove", "mouseup"], ["touchstart", "touchmove", "touchend"]]) {
      this.map.on(down, "handles", (e) => {
        e.preventDefault();
        const i = e.features[0].properties.i, drag = (m) => this.pull(i, [m.lngLat.lng, m.lngLat.lat]);
        this.map.on(move, drag);
        this.map.once(up, () => { this.map.off(move, drag); this.pulled = performance.now(); });
      });
    }
    this.map.on("mouseenter", "handles", () => (this.map.getCanvas().style.cursor = "grab"));
    this.map.on("mouseleave", "handles", () => (this.map.getCanvas().style.cursor = this.draft ? "crosshair" : ""));
  }

  // 仅公开杭州演示使用。接口不可用时，保留报表，不把虚拟进度画成穿楼的直线。
  async prepareLoop(zones = []) {
    if (!this.online || !this.config.loop || this.loop) return;
    const notice = el("div", { className: "map-status", role: "status" }, "正在加载行车路线…");
    this.map.getContainer().append(notice);
    try {
      this.loop = await driveLoop(this.config, undefined, zones);
      this.unavailable = false;
      notice.remove();
    } catch {
      notice.textContent = "行车路线暂不可用，请刷新重试。";
      this.routeError = notice;
    }
  }

  position(p) {
    if (this.unavailable) return this.homeView.center;
    return this.loop ? this.loop.locate(p).xy : p;
  }

  displayZone(z) {
    return this.loop ? { ...z, points: z.points.map(p => this.position(p)) } : z;
  }

  // ---------- 围栏 ----------

  setZones(list, on = null) {
    this.zones = [list, on];
    if (this.unavailable) return;
    this.put("zones", list.map((z) => area(outline(this.displayZone(z)), { id: z.id, name: z.name, on: z.id === on })));
  }

  /** 开始画或改围栏。点地图加点，拖圆点改形状，每次变化都告诉调用方。 */
  edit(draft, onChange) {
    this.draft = draft;
    this.onDraft = onChange;
    this.map.doubleClickZoom[draft ? "disable" : "enable"]();
    this.map.getCanvas().style.cursor = draft ? "crosshair" : "";
    this.showDraft();
  }

  draw({ lng, lat }) {
    const d = this.draft;
    if (!d || performance.now() - (this.pulled ?? -1e9) < 250) return;
    if (d.shape === "circle") d.points = [[lng, lat]];
    else if (d.points.length < 200) d.points.push([lng, lat]);
    this.showDraft();
    this.onDraft();
  }

  pull(i, at) {
    const d = this.draft;
    if (!d) return;
    if (d.shape === "circle" && i === 1) d.radius = Math.round(Math.min(50_000, Math.max(20, metres(d.points[0], at))));
    else d.points[i] = at;
    this.showDraft();
    this.onDraft();
  }

  showDraft() {
    const d = this.draft, shapes = [], dots = [];
    if (d?.points.length) {
      const circle = d.shape === "circle";
      if (circle || d.points.length > 2) shapes.push(area(outline(d), {}));
      if (!circle && d.points.length > 1) shapes.push(line(d.points));
      dots.push(...d.points.map((p, i) => point(p, { i })));
      if (circle) dots.push(point([d.points[0][0] + d.radius / KX, d.points[0][1]], { i: 1 }));
    }
    this.put("draft", shapes);
    this.put("handles", dots);
  }

  fit(points, padding, pitch = 45) {
    const box = new maplibre.LngLatBounds();
    for (const p of points) box.extend(p);
    this.unfollow();
    this.map.fitBounds(box, { padding, pitch, maxZoom: 16, duration: calm ? 0 : 1600 });
  }

  fitZone(z) { if (!this.unavailable) this.fit(outline(this.displayZone(z)), 90, 30); }

  /** 历史行程的整条路线。看路线时收起实时车辆，免得混在一起。 */
  setRoute(path, names = []) {
    this.route = [path, names];
    if (this.unavailable) return;
    this.put("route", path.length > 1 ? [line(path)] : []);
    this.put("ends", path.length > 1 ? [point(path[0], { name: names[0] ?? "", last: false }), point(path.at(-1), { name: names[1] ?? "", last: true })] : []);
    for (const id of ["cars", "plates", "boxes", "tails", "pulse", "zone-fill", "zone-line", "zone-name"]) {
      if (this.map.getLayer(id)) this.map.setLayoutProperty(id, "visibility", path.length ? "none" : "visible");
    }
  }

  /** 登录页背景：镜头绕着城市慢慢转。 */
  idle(on) {
    this.turning = on && !calm && !this.online;
    this.map.stop();
    this.map.jumpTo(on && !this.online ? LOGIN : this.homeView);
  }

  /** 退出登录时把车辆、轨迹和围栏都从地图上拿掉，不留给下一个人看。 */
  clear() {
    this.unfollow();
    this.shown.clear();
    this.routeError?.remove();
    this.alerts.clear();
    this.selected = this.tip = this.tipPosition = this.dayLength = null;
    this.setRoute([]);
    this.setTrack([], []);
    this.setZones([]);
    this.veil(false);
    for (const id of ["cars", "tails", "boxes", "pulse", "lead"]) this.put(id, []);
  }

  icons() {
    const p = PAINT[this.theme];
    for (const k of ["go", "stop", "park", "off", "alert"]) {
      if (this.map.hasImage(k)) this.map.removeImage(k);
      this.map.addImage(k, arrow(p[k], p.edge), { pixelRatio: 2 });
    }
    this.veil(this.selected !== null);
    if (this.track) {
      this.dayLength = null;
      this.setTrack(...this.track);
    }
    if (this.zones) this.setZones(...this.zones);
    if (this.route) this.setRoute(...this.route);
    if (this.draft) this.showDraft();
  }

  setTheme(theme) {
    this.theme = theme;
    // 只改颜色，不重新加载城市数据
    this.map.setStyle(style(PAINT[theme], this.config), { diff: true });
    this.icons();
  }

  setPadding(padding) { this.map.easeTo({ padding, duration: 0 }); }

  update(c) {
    if (this.unavailable || c.latest?.lat == null || c.latest.lon == null) {
      this.shown.delete(c.id);
      return;
    }
    const now = performance.now(), raw = [c.latest.lon, c.latest.lat];
    const projected = this.loop?.locate(raw), to = projected?.xy ?? raw;
    const heading = projected?.heading ?? c.latest.heading;
    const s = this.shown.get(c.id) ?? { from: to, at: to, h0: heading, h: heading, tail: [to] };
    const key = stateOf(c).key;
    if (projected) {
      const previous = s.routeAt ?? projected, step = this.loop.delta(previous.progress, projected.progress);
      // 断线后的大跳跃直接落到新道路位置，不能沿半圈道路补播或连一条长尾迹。
      const far = Math.abs(step) > 400;
      Object.assign(s, { car: c, to, t0: now, icon: key === "waiting" ? "stop" : key,
        routeFrom: far ? projected.progress : previous.progress, routeStep: far ? 0 : step,
        routeAt: far ? projected : previous, routeTail: far ? [projected] : s.routeTail ?? [previous] });
      if (far) { s.at = to; s.h = heading; }
      this.shown.set(c.id, s);
      return;
    }
    const far = Math.hypot((to[0] - s.at[0]) * KX, (to[1] - s.at[1]) * 111320) > 400;
    const last = s.tail.at(-1);
    if (Math.hypot((to[0] - last[0]) * KX, (to[1] - last[1]) * 111320) > 5) s.tail = [...s.tail, to].slice(-16);
    Object.assign(s, { car: c, from: far ? to : s.at, to, h0: s.h, h1: c.latest.fixed && c.latest.speed > 3 ? heading : s.h, t0: now, icon: key === "waiting" ? "stop" : key });
    if (far) { s.at = to; s.tail = [to]; }
    this.shown.set(c.id, s);
  }

  alert(id, ms = 25000) { this.alerts.set(id, performance.now() + ms); }

  frame = (now) => {
    requestAnimationFrame(this.frame);
    const near = this.map.getZoom() > 14.4;
    if (this.turning && !document.hidden) this.map.setBearing(LOGIN.bearing + ((now / 1000) * 1.2) % 360);
    if (document.hidden || !["monitor", "zones"].includes(document.documentElement.dataset.view) ||
        now - (this.last ?? 0) < (near ? 30 : 40) || !this.map.getSource("cars")) return;
    this.last = now;
    const cars = [], boxes = [], tails = [], pulses = [], lead = [], p = PAINT[this.theme];
    for (const [id, s] of this.shown) {
      const t = calm ? 1 : Math.min(1, (now - s.t0) / 2150);
      if (this.loop) {
        s.routeAt = this.loop.sample(s.routeFrom + s.routeStep * Math.max(0, t));
        s.at = s.routeAt.xy;
        if (s.car.latest.fixed && s.car.latest.speed > 3) s.h = s.routeAt.heading;
        if (Math.abs(this.loop.delta(s.routeTail.at(-1).progress, s.routeAt.progress)) > 5) s.routeTail = [...s.routeTail, s.routeAt].slice(-16);
      } else {
        s.at = [s.from[0] + (s.to[0] - s.from[0]) * t, s.from[1] + (s.to[1] - s.from[1]) * t];
        s.h = s.h0 + ((((s.h1 - s.h0) % 360) + 540) % 360 - 180) * Math.min(1, t * 2.2);
      }
      const hot = (this.alerts.get(id) ?? 0) > now, chosen = id === this.selected;
      cars.push(point(s.at, { id, plate: s.car.plate, heading: s.h, icon: hot ? "alert" : s.icon, z: chosen ? 9 : hot ? 5 : s.icon === "go" ? 2 : 1 }));
      if (chosen && this.tip) {
        if (!this.loop) lead.push(line([this.tip, s.at]));
        else if (this.tipPosition && Math.abs(this.loop.delta(this.tipPosition.progress, s.routeAt.progress)) <= 400) {
          lead.push(line(this.loop.segment(this.tipPosition, s.routeAt)));
        }
      }
      if (hot || chosen) pulses.push(point(s.at, { hot }));
      if (s.icon === "go" && !chosen) {
        if (this.loop && s.routeTail.length > 1) {
          const points = [...s.routeTail, s.routeAt], body = [points[0].xy];
          for (let i = 1; i < points.length; i++) body.push(...this.loop.segment(points[i - 1], points[i]).slice(1));
          tails.push(line(body));
        } else if (!this.loop && s.tail.length > 1) {
          const body = s.tail.slice(0, t < 1 ? -1 : undefined);
          if (body.length) tails.push(line([...body, s.at]));
        }
      }
      if (near) boxes.push(...this.truck(id, s, hot ? p.alert : p[s.icon]));
    }
    this.put("cars", cars);
    this.put("tails", tails);
    if (lead.length || this.hadLead) this.put("lead", lead);
    this.hadLead = lead.length > 0;
    if (near || this.hadBoxes) this.put("boxes", boxes);
    if (pulses.length || this.hadPulses) this.put("pulse", pulses);
    this.hadBoxes = near;
    this.hadPulses = pulses.length > 0;
    if (pulses.length) {
      const k = calm ? 0.5 : (now % 1900) / 1900;
      this.map.setPaintProperty("pulse", "circle-radius", 14 + k * 26);
      this.map.setPaintProperty("pulse", "circle-stroke-opacity", 1 - k);
      this.map.setPaintProperty("pulse", "circle-opacity", 0.16 * (1 - k));
    }
    const s = this.follow && this.shown.get(this.selected);
    if (s && this.map.getCenter().distanceTo({ lng: s.at[0], lat: s.at[1] }) > 0.1) this.map.jumpTo({ center: s.at });
  };

  /** 近景里的车：车头加货箱两段立体块，比真车放大一些才看得清。 */
  truck(id, s, color) {
    const a = (s.h * Math.PI) / 180, k = 2.6, sin = Math.sin(a), cos = Math.cos(a);
    const block = (y0, y1, w, base, top, fill) => {
      const ring = [[-w, y0], [w, y0], [w, y1], [-w, y1], [-w, y0]].map(([x, y]) => [
        s.at[0] + ((x * cos + y * sin) * k) / KX, s.at[1] + ((-x * sin + y * cos) * k) / 111320]);
      return { type: "Feature", properties: { id, base: base * k, top: top * k, color: fill }, geometry: { type: "Polygon", coordinates: [ring] } };
    };
    const body = this.theme === "day" ? "#fbfcfc" : "#dfe8ed";
    if (s.car.fleet === tr("定制客运", "Shuttle Services")) return [block(-5, 5, 1.25, 0.4, 2.3, color), block(-4.9, 4.9, 1.2, 2.3, 3.1, body)];
    return [block(2.1, 4, 1.1, 0.4, 2.2, color), block(-4, 1.8, 1.2, 0.7, 3.3, body), block(-4, 1.8, 1.22, 0.7, 1.3, color)];
  }

  put(id, features) { this.map.getSource(id)?.setData({ type: "FeatureCollection", features }); }

  unfollow() {
    if (this.arrived) this.map.off("moveend", this.arrived);
    this.arrived = null;
    this.follow = false;
  }

  select(id, fly = true) {
    this.unfollow();
    this.map.stop();
    this.selected = id;
    this.veil(true);
    const s = this.shown.get(id);
    if (!s || !fly) return;
    this.arrived = () => { this.follow = this.selected === id; this.arrived = null; };
    this.map.once("moveend", this.arrived);
    this.map.flyTo({ center: s.at, zoom: 17, pitch: 60, bearing: this.online ? 0 : s.h - 35, duration: calm ? 0 : 2600, curve: 1.3 });
  }

  /** 看单辆车时楼体变半透明，不挡车。 */
  veil(on) {
    if (this.map.getLayer("buildings")) this.map.setPaintProperty("buildings", "fill-extrusion-opacity", on ? 0.5 : 0.92);
  }

  goto(lon, lat) { this.unfollow(); this.map.flyTo({ center: this.position([lon, lat]), zoom: 15.6, pitch: 58, duration: calm ? 0 : 2000 }); }

  home() {
    this.selected = null;
    this.unfollow();
    this.veil(false);
    this.setTrack([], []);
    this.map.flyTo({ ...this.homeView, duration: calm ? 0 : 2200 });
  }

  /** day 是全天路线（淡），recent 是近一段（浓）。补传的部分用橙色虚线。 */
  setTrack(day, recent, ghost = null) {
    const dayChanged = day !== this.track?.[0] || this.dayLength !== day.length;
    this.track = [day, recent, ghost];
    if (this.unavailable) return;
    // 实时跟车时，最后一小段跟着车头画，不然线会跑到车前面
    const to = this.shown.get(this.selected)?.to, tail = recent.at(-1);
    const at = p => [p.lon, p.lat];
    const live = !ghost && recent.length > 1 && to && metres(this.position(at(tail)), to) < 0.1;
    if (live) recent = recent.slice(0, -1);
    this.tip = live ? this.position(at(recent.at(-1))) : null;
    this.tipPosition = live && this.loop ? this.loop.locate(at(recent.at(-1))) : null;
    if (!this.map.getSource("day")) return;
    const parts = [], path = points => line(this.loop ? this.loop.trace(points) : points);
    for (let i = 1; i < recent.length; ) {
      const late = recent[i].late, part = [at(recent[i - 1])];
      while (i < recent.length && recent[i].late === late) part.push(at(recent[i++]));
      parts.push(line(this.loop ? this.loop.trace(part) : part, { late }));
    }
    if (dayChanged) {
      this.put("day", day.length > 1 ? [path(day.map(at))] : []);
      this.dayLength = day.length;
    }
    this.put("trail", parts);
    this.put("ghost", ghost ? [point(this.position(at(ghost)), {})] : []);
  }
}
