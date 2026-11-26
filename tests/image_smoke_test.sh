#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
# SPDX-License-Identifier: MIT
#
# Starts the stand-in inverter on this machine and the image against it, then checks: the container
# gets healthy, serves the values and the Home Assistant configuration, runs as user 10001 on a
# read-only file system, saves its counter state, and the inverter only saw reads.
# Needs Docker and Python 3.11+. Run from the repository root:
#   bash tests/image_smoke_test.sh <image> [<platform, e.g. linux/arm/v7>]
set -euo pipefail

image=$1
platform=${2:-}
modbus_port=15020
http_port=18080
name=sungrow-bridge-smoke
work=$(mktemp -d)

cleanup() {
  docker logs "$name" > "$work/container.log" 2>&1 || true
  docker rm -f "$name" > /dev/null 2>&1 || true
  if [ -n "${fake_pid:-}" ]; then kill "$fake_pid" 2> /dev/null || true; wait "$fake_pid" 2> /dev/null || true; fi
  echo "--- container log"; cat "$work/container.log" || true
  echo "--- stand-in inverter"; cat "$work/fake.log" || true
  rm -rf "$work"
}
trap cleanup EXIT
fail() { echo "FAILED: $*" >&2; exit 1; }

python3 -I tests/fake_inverter.py --port "$modbus_port" > "$work/fake.log" 2>&1 &
fake_pid=$!
sleep 1

docker run -d --name "$name" ${platform:+--platform "$platform"} --network host --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true \
  -e SUNGROW_HOST=127.0.0.1 -e SUNGROW_PORT="$modbus_port" -e BRIDGE_LISTEN="127.0.0.1:$http_port" \
  -e TZ=Europe/Berlin "$image" > /dev/null

base="http://127.0.0.1:$http_port"
for _ in $(seq 1 90); do
  curl -fsS "$base/healthz" > /dev/null 2>&1 && break
  sleep 1
done
curl -fsS "$base/healthz" | grep -qx ok || fail "/healthz is not ok"

curl -fsS "$base/api/v1/values" -o "$work/values.json"
python3 -I - "$work/values.json" << 'EOF'
import json, sys
p = json.load(open(sys.argv[1]))
assert p["ok"] is True, p
assert p["device"]["serial"] == "TEST1234567", p["device"]
assert p["data"]["battery_soc_pct"] == 4.6, p["data"]["battery_soc_pct"]
assert p["data"]["grid_import_power_w"] == 1410, p["data"]["grid_import_power_w"]
assert p["bridge"]["name"] == "sungrow-bridge"
print("values ok:", p["bridge"]["version"], p["device"]["model"])
EOF

curl -fsS "$base/api/v1/homeassistant.yaml" | grep -q 'unique_id: "sungrow_test1234567_dc_power_w"' \
  || fail "homeassistant.yaml"
curl -fsS "$base/api/v1/status" | grep -q '"serial_source": "learned"' || fail "status"

[ "$(docker exec "$name" id -u)" = 10001 ] || fail "not user 10001"
if docker exec "$name" sh -c 'echo x > /app/x' 2> /dev/null; then fail "/app is writable"; fi
docker exec "$name" python3 -I /app/sungrow_bridge.py version
for _ in $(seq 1 30); do
  docker exec "$name" test -f /state/counters.json && break
  sleep 2
done
docker exec "$name" test -f /state/counters.json || fail "no counter state in /state"

status=starting
for _ in $(seq 1 60); do
  status=$(docker inspect -f '{{.State.Health.Status}}' "$name")
  [ "$status" = healthy ] && break
  sleep 2
done
[ "$status" = healthy ] || fail "health status $status"

docker stop -t 15 "$name" > /dev/null
kill "$fake_pid"
wait "$fake_pid" || true
fake_pid=
grep -q 'function codes: \[3, 4\]' "$work/fake.log" || fail "the inverter saw something other than reads"
echo "image smoke test passed: $image ${platform:-}"
