// 只在域名白名单内用浏览器 Key 直连天地图，不经演示服务下载或转存瓦片。
export function onlineMap(config) {
  if (config?.provider !== "tianditu" || !/^[A-Za-z0-9_-]{16,128}$/.test(config.key) ||
      !/^GS(?:\(20\d\d\)|（20\d\d）)\d{1,8}号$/.test(config.review)) {
    throw new Error("地图服务配置无效");
  }
  const sources = {}, layers = [];
  for (const name of ["vec", "cva"]) {
    const id = "tdt-" + name;
    const url = "https://t0.tianditu.gov.cn/" + name + "_w/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0" +
      "&LAYER=" + name + "&STYLE=default&TILEMATRIXSET=w&FORMAT=tiles&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}&tk=" + config.key;
    sources[id] = { type: "raster", tiles: [url], tileSize: 256, minzoom: 1, maxzoom: 18 };
    layers.push({ id, type: "raster", source: id });
  }
  return { sources, layers };
}

// 既有站点显式配置外置数据后，沿用对应城市的渲染；其他中文站仍只接受天地图。
export async function mapSettings(hostname, api, english = false) {
  if (hostname === "127.0.0.1" || hostname === "localhost") return { provider: "local" };
  const config = await api("basemap").catch(() => null);
  if (config?.provider === "site") {
    return hostname === (english ? "fleet.fuyera.com" : "fleet.dexuai.com") ? { provider: "local" } : null;
  }
  return config?.provider === (english ? "local" : "tianditu") ? config : null;
}
