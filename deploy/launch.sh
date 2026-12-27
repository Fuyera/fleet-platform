#!/bin/sh
# Run from the unpacked shared release on the designated host.
set -eu
case "${1:-}" in hk|sg) . "./deploy/$1.conf" ;; *) echo "Usage: sh deploy/launch.sh hk|sg [stage|active|tdt]" >&2; exit 2;; esac
case "${2:-stage}" in stage) ip=$subnet.4 ;; active) ip=$address ;; tdt) test "$1" = hk; ip=$subnet.5 ;; *) exit 2;; esac
release=$(cat RELEASE)
image=vehicle-iot-shared:$release
name=vehicle-iot-$1-$release
test "$(pwd -P)" = "$directory/releases/$release"
test "$(docker image inspect "$image" -f '{{index .Config.Labels "org.opencontainers.image.version"}}')" = "$release"
test "$(docker network inspect -f '{{.Internal}} {{(index .IPAM.Config 0).Subnet}} {{(index .IPAM.Config 0).Gateway}}' "$network")" = "true $subnet.0/29 $subnet.1"
if [ "$1" = hk ]; then
    # 香港站不挂载旧路网，模拟输入与域名专用 Key 均随部署配置提供。
    test -s "$directory/tianditu/browser.env"
    test -s "$PWD/timed-loop.json"
    set -- --env-file "$directory/tianditu/browser.env" -e VIOT_ROUTE_FILE=/run/viot/routes.json \
        --mount "type=bind,source=$PWD/timed-loop.json,target=/run/viot/routes.json,readonly"
else
    test -s "$directory/site/graph.json"
    for layer in water green buildings roads places; do test -s "$directory/site/city/$layer.json"; done
    set -- -e VIOT_SITE_DATA=/site --mount "type=bind,source=$directory/site,target=/site,readonly"
fi
docker run --detach --name "$name" --restart unless-stopped --init --stop-timeout 30 \
    --network "$network" --ip "$ip" \
    --read-only --cap-drop ALL --security-opt no-new-privileges:true \
    "$@" \
    --tmpfs /data:rw,noexec,nosuid,nodev,size=512m,uid=10001,gid=10001,mode=0700 \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700 \
    --cpus "$cpu" --memory "$memory" --memory-swap "$memory" --pids-limit 96 \
    --log-driver json-file --log-opt max-size="$log_size" --log-opt max-file=3 \
    -e VIOT_LANG="$language" -e VIOT_DEMO_HOST="$domain" -e VIOT_DEMO_GATEWAY="$subnet.1" \
    -e VIOT_DEMO_DB=/data/demo.db -e VIOT_HTTP_PORT="$http" -e VIOT_TCP_PORT="$tcp" \
    "$image"
