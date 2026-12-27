import { test } from "node:test";
import assert from "node:assert/strict";
import { mapSettings, onlineMap } from "../web/js/basemap.js";

const fake = { provider: "tianditu", key: "a".repeat(32), review: "GS(2000)0000号" };

test("公开底图只请求天地图墨卡托底图和注记，行列方向与浏览器一致", () => {
  const { sources, layers } = onlineMap(fake);
  assert.deepEqual(layers.map(l => l.source), ["tdt-vec", "tdt-cva"]);
  assert.deepEqual(Object.keys(sources), layers.map(l => l.source));
  for (const [id, source] of Object.entries(sources)) {
    const url = new URL(source.tiles[0]);
    assert.equal(url.origin, "https://t0.tianditu.gov.cn");
    assert.equal(url.pathname, "/" + id.substring(4) + "_w/wmts");
    const params = Object.fromEntries(url.searchParams);
    assert.deepEqual([params.TILEMATRIX, params.TILECOL, params.TILEROW], ["{z}", "{x}", "{y}"]);
    assert.equal(params.tk, fake.key);
    assert.equal(source.tileSize, 256);
  }
});
test("不接受缺少审图号、可注入请求参数或外部端点的配置", () => {
  for (const wrong of [{ review: "" }, { key: fake.key + "&a=b" }, { provider: "file" }])
    assert.throws(() => onlineMap({ ...fake, ...wrong }));
});

test("本机旧进程无需重启，公网配置异常时不能回退到离线图", async () => {
  for (const host of ["localhost", "127.0.0.1"]) {
    assert.deepEqual(await mapSettings(host, () => assert.fail("不应请求配置")), { provider: "local" });
  }
  const host = "fleet.dexuai.com";
  assert.equal(await mapSettings(host, async () => fake), fake);
  assert.equal(await mapSettings(host, async () => ({ provider: "local" })), null);
  assert.equal(await mapSettings(host, async () => { throw new Error("network"); }), null);
});

test("English hosted demo uses its Singapore layers only when explicitly configured", async () => {
  const host = "fleet.fuyera.com";
  const local = { provider: "local" };
  assert.equal(await mapSettings(host, async () => local, true), local);
  assert.equal(await mapSettings(host, async () => fake, true), null);
  assert.equal(await mapSettings(host, async () => { throw new Error("network"); }, true), null);
});

test("External city data is accepted only for its existing language-matched host", async () => {
  for (const [host, english] of [["fleet.dexuai.com", false], ["fleet.fuyera.com", true]]) {
    assert.deepEqual(await mapSettings(host, async () => ({ provider: "site" }), english), { provider: "local" });
    assert.equal(await mapSettings(host, async () => ({ provider: "site" }), !english), null);
    assert.equal(await mapSettings(host, async () => { throw new Error("network"); }, english), null);
  }
  for (const english of [true, false]) {
    assert.equal(await mapSettings("new.example.com", async () => ({ provider: "site" }), english), null);
  }
});
