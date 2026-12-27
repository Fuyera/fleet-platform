# Shared Docker build · 双站共用构建

[中文使用说明](../README.md) · [English guide](../README.en.md)

## Build locally · 本机构建

Run from the repository root with Python 3.11+, uv and Docker. The build script selects runtime files, exports locked dependencies, writes a content-based release ID and produces a SHA-256 sidecar. Use an empty directory for the Docker context. The following commands build an image without starting a container or changing a proxy.

在项目根目录运行。先生成带版本号和校验文件的归档，再把归档解到空目录构建镜像。以下命令不会启动容器，也不会修改反向代理。

```sh
set -eu
python3 deploy/build.py --unified
context=$(mktemp -d)
tar -xzf dist/vehicle-iot-shared.tar.gz -C "$context"
release=$(cat "$context/RELEASE")
docker build -f "$context/deploy/unified.Dockerfile" \
  --build-arg FLEET_RELEASE="$release" \
  -t "vehicle-iot-shared:$release" "$context"
```

On Linux, verify a transferred archive in its destination directory before extraction. 收到文件后先在目标目录校验。

```sh
sha256sum -c vehicle-iot-shared.tar.gz.sha256
```

## Site inputs · 站点输入

A clean checkout packages [hk.conf.example](hk.conf.example) and [sg.conf.example](sg.conf.example) as `deploy/hk.conf` and `deploy/sg.conf`. Local files with the latter names override the examples at build time. These files are sourced by the shell. Review them, keep credentials outside them, and use only trusted configurations. The hostnames identify the existing demo profiles. Replace them with your own domains and check the matching host policy in [site_map.py](../viot/site_map.py) before building for a new site. The Singapore mount is explicitly bound to the English host.

干净检出时使用两份示例，构建时优先读取同目录下自备的 `hk.conf` 和 `sg.conf`。这些配置会被 shell 加载并写入归档，只放可信的非敏感参数。示例域名对应现有演示。自行部署需更换域名，核对代码中的主机限制，并重新构建。示例目录和网段仅供参考。

| Profile | Read-only runtime inputs outside the image |
| --- | --- |
| HK · 中文 | Place the checked [simulation input](hangzhou-loop.json) at `<release-dir>/timed-loop.json`. Supply `VIOT_TDT_BROWSER_KEY` and `VIOT_TDT_REVIEW_NO` in `<directory>/tianditu/browser.env`. Use a browser key restricted to your domain. The browser can read this key. |
| SG · English | Copy `demo/graph-sg.json` to `<directory>/site/graph.json`. Copy each `web/city/sg-*.json` to `<directory>/site/city/`, dropping the `sg-` prefix. The loader expects roads, water, buildings, places and green. Use ordinary files, not symlinks. |

香港站额外挂载仿真文件，并在包外配置已授权的天地图浏览器 Key 和当前审图号。新加坡站只读挂载路网和五个图层，按上表去掉文件名前缀。站点文件不参与镜像版本计算，发布时要单独核对来源和内容。

## Host integration · 主机接入

[launch.sh](launch.sh) is a reference for Linux hosts. It expects `<directory>/releases/<RELEASE>` as the working directory, the matching image, an existing isolated internal Docker bridge with a non-overlapping /29 subnet and gateway ending in .1, and the site inputs above. The HK `tdt` mode uses .5 and the SG `active` mode uses its configured address. The script creates a container with a restart policy. It does not provision TLS, DNS or a reverse proxy.

Use an HTTPS reverse proxy that preserves Host, forwards the HTTPS scheme and disables buffering for `/api/stream`. Keep the simulated terminal port private. Verify container health, guest access, fresh reports, map attribution and replay before changing any upstream. An old image plus its site inputs must be retained for rollback. A restart discards demo data.

[launch.sh](launch.sh) 是适配指定主机布局的启动示例。先核对独立网桥、目录、容器地址、站点输入和镜像版本。HTTPS 反向代理须保留 Host、转发原始协议，并关闭实时流缓冲。模拟终端端口不对外发布。切换前检查访客权限、最新定位、地图署名和回放，保留上一版本镜像和配套站点输入。重启会清空演示数据。

The two single-site build modes are for older workflows. Use `--unified` for the shared image. Only distribute archives built in a clean checkout. 本机旧打包方式可能包含运维文件。对外分发请从干净检出构建。
