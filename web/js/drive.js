// 服务器只生成车辆的行程进度。两次在线规划供本页全部车共用，不上传、不持久化路线。
const east = 111320 * Math.cos(30.25 * Math.PI / 180), north = 111320;
const distance = (a, b) => Math.hypot((b[0] - a[0]) * east, (b[1] - a[1]) * north);
const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
function check(ok) {
  if (!ok) throw new Error("行车路线暂不可用");
}

export function parsePath(text) {
  const points = [];
  for (const token of text.trim().replace(/;+$/, "").split(";")) {
    const p = token.split(",").map(Number);
    check(p.length === 2 && p[0] >= 120 && p[0] <= 120.4 && p[1] >= 30.1 && p[1] <= 30.4);
    if (!points.length || distance(p, points.at(-1)) > 0.1) points.push(p);
  }
  check(points.length >= 5 && points.length < 15000);
  return points;
}

async function plan(key, stops) {
  const query = new URLSearchParams({
    postStr: JSON.stringify({ orig: stops[0].join(","), dest: stops.at(-1).join(","),
      mid: stops.slice(1, -1).map(p => p.join(",")).join(";"), style: "0" }),
    type: "search", tk: key,
  });
  for (let attempt = 0; attempt < 2; attempt++) {
    const response = await fetch("https://api.tianditu.gov.cn/drive?" + query, {
      cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(6500),
    });
    if (response.status === 429 && !attempt) {
      await new Promise(done => setTimeout(done, 1600));
      continue;
    }
    check(response.ok);
    const xml = new DOMParser().parseFromString(await response.text(), "application/xml");
    return parsePath(xml.querySelector("routelatlon,routeLatLon")?.textContent || "");
  }
}

// 从站点沿折线量到圆形围栏的边界。服务器用圆心经纬度换算，地图用杭州固定比例。
function boundary(line, center, radius, kx = east) {
  const inside = p => Math.hypot((p[0] - center[0]) * kx, (p[1] - center[1]) * north) <= radius;
  const end = line.findIndex(p => !inside(p));
  check(end > 0);
  let d = 0;
  for (let i = 1; i < end; i++) d += distance(line[i - 1], line[i]);
  let a = line[end - 1], b = line[end];
  for (let i = 0; i < 18; i++) {
    const mid = mix(a, b, 0.5);
    if (inside(mid)) a = mid;
    else b = mid;
  }
  return d + distance(line[end - 1], a);
}

// 按途经顺序分段。优先选精确站点，避免把站点前几米的弯道当成站点。
export function makeLoop(nodes, stops, paths, zones = []) {
  check(nodes.length === 8 && stops.length === 8 && paths.length === 2);
  const lines = [];
  for (const points of paths) {
    let start = 0;
    for (let j = 0; j < 4; j++) {
      const index = lines.length, next = stops[(index + 1) % 8];
      check(distance(points[start], stops[index]) < 3);
      let end = points.length - 1;
      if (j < 3) {
        end = points.findIndex((p, i) => i > start && distance(p, next) < 0.1);
        if (end < 0) end = points.findIndex((p, i) => i > start && distance(p, next) < 3);
      }
      check(end > start && distance(points[end], next) < 3);
      lines.push(points.slice(start, end + 1));
      start = end;
    }
  }
  for (let i = 0; i < 8; i++) {
    const prev = lines[(i + 7) % 8], next = lines[i];
    // 驾车接口有时附加“道路点→路外坐标→原道路点”。停在道路点，拒绝远离道路的站点。
    if (prev.length > 2 && next.length > 2 && distance(prev.at(-2), next[1]) < 1) {
      check(distance(next[0], next[1]) < 150);
      prev.pop();
      next.shift();
    }
    check(distance(prev.at(-1), next[0]) < 6);
    prev[prev.length - 1] = next[0];
  }
  let total = 0;
  const legs = lines.map((line, index) => {
    const a = nodes[index], b = nodes[(index + 1) % 8], length = distance(a, b);
    const metres = [0], offset = total;
    for (let i = 1; i < line.length; i++) {
      const step = distance(line[i - 1], line[i]);
      check(step > 0);
      metres.push(metres.at(-1) + step);
    }
    const size = metres.at(-1);
    check(size > length * 0.55 && size < length * 1.65);
    // 校准进出围栏的两个里程，使模拟上报的边界与地图上的边界同步。
    const anchors = [[0, 0]];
    for (const reverse of [false, true]) {
      const node = reverse ? b : a;
      const zone = zones.find(z => z.shape === "circle" && distance(z.points[0], node) < 1);
      if (!zone) continue;
      const center = zone.points[0], road = reverse ? [...line].reverse() : line;
      const sim = boundary(reverse ? [b, a] : [a, b], center, zone.radius, north * Math.cos(center[1] * Math.PI / 180));
      const actual = boundary(road, road[0], zone.radius);
      anchors.push(reverse ? [length - sim, size - actual] : [sim, actual]);
    }
    anchors.push([length, size]);
    check(anchors.every(([x, y], i) => !i || (x > anchors[i - 1][0] && y > anchors[i - 1][1])));
    total += length;
    return { index, a, b, length, offset, line, metres, anchors };
  });

  // 全部移动、尾迹和回放使用相同的环线里程，过零点时保留方向。
  function delta(from, to) {
    const d = to - from;
    return d > total / 2 ? d - total : d < -total / 2 ? d + total : d;
  }
  function sample(progress) {
    if (progress < 0 || progress >= total) progress = ((progress % total) + total) % total;
    const { index, line, metres, offset, anchors } = legs.findLast(part => progress >= part.offset);
    const d = progress - offset;
    let i = 1;
    while (i < anchors.length - 1 && d > anchors[i][0]) i++;
    const [x, y] = anchors[i - 1], [x1, y1] = anchors[i];
    const along = y + (d - x) * (y1 - y) / (x1 - x);
    let lo = 0, hi = line.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (metres[mid] <= along) lo = mid;
      else hi = mid;
    }
    const u = line[lo], v = line[hi];
    const heading = (Math.atan2((v[0] - u[0]) * east, (v[1] - u[1]) * north) * 180 / Math.PI + 360) % 360;
    return { xy: mix(u, v, (along - metres[lo]) / (metres[hi] - metres[lo])), index, lo, heading, progress };
  }
  // 输入是单向凸多边形上的仿真位置，量化误差约 1 米。输出只在地图视图使用。
  function locate(p) {
    let best = Infinity, leg, fraction;
    for (const part of legs) {
      const { a, b, length } = part;
      const ratio = ((p[0] - a[0]) * (b[0] - a[0]) * east ** 2 +
        (p[1] - a[1]) * (b[1] - a[1]) * north ** 2) / length ** 2;
      const t = Math.min(1, Math.max(0, ratio));
      const d = distance(p, mix(a, b, t));
      if (d < best) { leg = part; fraction = t; best = d; }
    }
    check(best < 20);
    const d = fraction * leg.length;
    if (d < 1) return sample(leg.offset);
    if (leg.length - d < 1) return sample(legs[(leg.index + 1) % 8].offset);
    return sample(leg.offset + d);
  }
  function forward(a, b) {
    const points = [a.xy];
    const steps = (b.index - a.index + 8) % 8;
    for (let k = 0; k <= steps; k++) {
      const { line } = legs[(a.index + k) % 8];
      const from = k ? 1 : a.lo + 1;
      const to = k === steps ? b.lo : line.length - 1;
      for (let i = from; i <= to; i++) points.push(line[i]);
    }
    points.push(b.xy);
    return points;
  }
  function segment(a, b) {
    return delta(a.progress, b.progress) < 0 ? forward(b, a).reverse() : forward(a, b);
  }
  function trace(points) {
    const output = [];
    let prev;
    for (const p of points) {
      const cur = locate(p);
      if (!prev) output.push(cur.xy);
      else {
        // 压缩历史沿行车方向补弯，站点处的小幅逆向抖动不能画成一圈。
        const d = delta(prev.progress, cur.progress);
        const part = d < 0 && d > -12 ? segment(prev, cur) : forward(prev, cur);
        output.push(...part.slice(1));
      }
      prev = cur;
    }
    return output;
  }
  return { locate, sample, delta, segment, trace };
}

export async function driveLoop({ key, loop: { nodes, waypoints } }, query = plan, zones = []) {
  const first = await query(key, waypoints.slice(0, 5));
  const second = await query(key, [...waypoints.slice(4), waypoints[0]]);
  return makeLoop(nodes, waypoints, [first, second], zones);
}
