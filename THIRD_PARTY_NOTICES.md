# Third-party notices · 第三方材料说明

The original software in this project is released under the [Apache License 2.0](LICENSE). The following materials have their own terms. 本项目原创软件使用 Apache-2.0。下列数据、组件、在线服务和品牌材料有各自的使用条件。

## Map databases · 地图数据库

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), available under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). The derived databases below are provided under ODbL 1.0. The complete machine-readable files used by the local demos are in this repository.

| Area | Database files | Source and conversion |
| --- | --- | --- |
| Hangzhou · 杭州 | `demo/graph.json`, `web/city/{roads,water,green,buildings,places}.json` | OpenStreetMap via Overpass, processed by [demo/city.py](demo/city.py) |
| Singapore · 新加坡 | `demo/graph-sg.json`, `web/city/sg-{roads,water,green,buildings,places}.json` | [BBBike Singapore extract](https://download.bbbike.org/osm/bbbike/Singapore/), processed by [demo/singapore.py](demo/singapore.py) |

The converters select and simplify features, construct routing edges and prepare display layers. Some building heights are estimates. Map views in the documentation use these local datasets. Keep attribution visible when sharing a map. 地图数据及其衍生数据库采用 ODbL 1.0。文档中的地图画面来自本地数据，请保留来源署名。部分建筑高度由程序估计。

## Browser assets · 前端组件

- [MapLibre GL JS](https://github.com/maplibre/maplibre-gl-js) in `web/vendor/maplibre-*` includes code under the BSD 3-Clause license and additional notices. See the [bundled license text](web/vendor/maplibre-LICENSE.txt).
- [Barlow Semi Condensed](https://github.com/jpt/barlow) in `web/fonts/` is distributed under the [SIL Open Font License 1.1](web/fonts/LICENSE).
- Python dependencies are listed in [pyproject.toml](pyproject.toml) and [uv.lock](uv.lock). Their respective licenses apply.

## External services and identity · 外部服务与品牌

The Chinese hosted demo accesses [Tianditu](https://www.tianditu.gov.cn/) in the browser. Its [service terms](https://www.tianditu.gov.cn/about/service) apply separately. No service key, online tiles or returned route geometries are supplied. The Hangzhou loop file contains simulation inputs, not a navigable map.

中文在线演示由浏览器调用天地图。请自行核对服务授权、域名、审图号、署名与配额。仓库不提供服务密钥、在线瓦片或接口返回的路线几何数据。杭州环线文件仅供仿真。

The Dexu and Fuyera logos and contact QR codes in `docs/zh/` and `docs/en/` identify the respective contacts. They are excluded from the software license. No trademark license or endorsement is granted. 德旭智联与 Fuyera 的标志和联系二维码只用于标明合作渠道，不随软件授权。
