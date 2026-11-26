<!--
  - SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
  - SPDX-License-Identifier: MIT
-->
# sungrow-bridge

> English version. Deutsche Fassung: [README.de.md](README.de.md).

A local, read-only bridge from a **Sungrow SH-RT hybrid inverter** to **Home Assistant**. It reads the inverter over
Modbus TCP in your own network, checks every value, adds derived values and serves everything as JSON over HTTP.
Home Assistant picks the values up with its built-in REST integration. No cloud, no account, no MQTT broker, and
never a write to the inverter.

This is an independent project, not affiliated with Sungrow or Home Assistant (see
[Affiliation and trademarks](#affiliation-and-trademarks)).

## Why

- **No cloud in the loop.** Integrations that go through the vendor's cloud stop or freeze when the cloud refuses
  or changes something. The bridge talks to the inverter in your LAN.
- **Energy counters you can trust.** A single bad read or a restart can make a counter read 0 and then jump back.
  Home Assistant's long-term statistics count that as a reset, and the energy dashboard shows nonsense for that day.
  The bridge checks every counter before Home Assistant sees it: totals never run backwards, no counter rises faster
  than the installation can deliver, and daily counters reset only around midnight.
- **Never frozen.** A value that is not fresh is `null`, so the entity becomes *unavailable* instead of showing an old
  number that automations keep acting on.
- **Read-only by construction.** The Modbus client can only send read requests (function codes 3 and 4). There is no
  code to write, and it refuses anything else.

## Features

- About 100 entities: PV (also per MPPT), battery (state of charge, power with sign, charged and discharged energy),
  grid (import and export split, per phase), house consumption from the energy balance, self-consumption and
  self-sufficiency, the energy flow split by path (PV → house, battery → grid, …), averages over 1 and 5 minutes,
  inverter state and AC values, backup output, and the battery settings (shown, not changed). Full list:
  [docs/entities.md](docs/entities.md).
- Fast values every 10 s, slow ones (voltages, temperatures, settings) every 60 s, device data every hour.
- The Home Assistant configuration comes ready-made from the bridge, with entity names in English or German.
- Container image for linux/amd64, linux/arm64 and linux/arm/v7; runs as a non-root user on a read-only file system;
  rebuilt weekly on the current official Python image.
- Standard-library Python only; runs without Docker as well.

## Supported inverters

Tested with an **SH10RT-V112**; its LAN port and its WiNet-S dongle answer the same way. The register map is the one
of the SH-RT series (SH5.0RT, SH6.0RT, SH8.0RT, SH10RT and their -V112, -V122 and -20 variants). Other Sungrow hybrid
inverters that use the same registers may work but are untested; please open an issue with the output of
`sungrow_bridge.py once` if you try one.

The bridge needs Modbus TCP on port 502 of the inverter's LAN port or of its WiNet-S dongle, and nothing else. It
opens one short connection per cycle and closes it again, so other Modbus clients can still connect.

## Quick start with Docker Compose

1. Copy [compose.yaml](compose.yaml) and set `SUNGROW_HOST` to the IP address of the inverter (or of its WiNet-S).
   Set `TZ` to your time zone.
2. `docker compose up -d`
3. `curl http://<docker host>:8080/api/v1/values` shows the values; `"ok": true` means the fast values are fresh.
   `docker logs sungrow-bridge` shows what happened (one line per start, first read, error and recovery).

The same with `docker run`:

```sh
docker run -d --name sungrow-bridge --restart unless-stopped -p 8080:8080 \
  -e SUNGROW_HOST=192.0.2.50 -e TZ=Europe/Berlin -v sungrow-state:/state \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  ghcr.io/hozwei/sungrow-bridge:1
```

## Home Assistant

1. **Get the configuration.** Open `http://<docker host>:8080/api/v1/homeassistant.yaml` in a browser in your LAN.
   It is a complete entry for the REST integration, with the address and the serial number already filled in. Add
   `?lang=de` for German entity names. Without a browser:
   `docker exec sungrow-bridge python3 -I /app/sungrow_bridge.py ha-yaml --url http://<docker host>:8080/api/v1/values`
2. **Add it under `rest:`** in `configuration.yaml`. The file is one item of the `rest:` list, so it goes below an
   existing `rest:` key, or you start one:

   ```yaml
   rest: !include sungrow_rest.yaml   # the downloaded file, next to configuration.yaml
   ```

3. **Load it.** Check the configuration, then reload *REST entities* in the developer tools (YAML tab). If `rest:`
   is new in your configuration, restart Home Assistant once instead.
4. **Energy dashboard.** Use the total counters, not the daily ones: grid consumption *Sungrow Grid Import Total*,
   return to grid *Sungrow Grid Export Total*, solar production *Sungrow PV Yield Total*, battery *Sungrow Battery
   Charged Total* and *Sungrow Battery Discharged Total*.

Good to know:

- Every entity has a `unique_id` (`sungrow_<serial>_<key>`), so you can rename it in the user interface. Generate the
  configuration again after an update; your renamed entities stay.
- There are two export counters: *Grid Export Total* (`export_total_kwh`, measured at the meter) and *PV Exported
  Total* (`pv_export_total_kwh`, the inverter's own count of PV fed into the grid). For the energy dashboard take the
  first one.
- The values come every 10 s instead of every few minutes as with cloud integrations. Automations that trigger on
  every change run more often; for control logic use the averages over 1 and 5 minutes.
- Values that change constantly (phase values, MPPT, flows, averages) can be excluded from the recorder if you do not
  need their history.
- `binary_sensor.sungrow_bridge_connected` is off when the fast values are older than 35 s: a good trigger for a
  notification.

## Configuration

All settings come from environment variables. Only `SUNGROW_HOST` is required.

| Variable | Default | Meaning |
|---|---|---|
| `SUNGROW_HOST` | – | IP address or host name of the inverter's LAN port or of its WiNet-S dongle |
| `SUNGROW_PORT` | `502` | Modbus TCP port |
| `SUNGROW_UNIT` | `1` | Modbus unit id |
| `SUNGROW_SERIAL` | empty | Serial number of the inverter. Set: every connection checks it and another device gets no request beyond the serial number. Empty: the serial number of the first connection is kept (in the counter state) and checked from then on |
| `SUNGROW_TIMEOUT_S` | `3` | Timeout per request, 1 to 30 s |
| `BRIDGE_LISTEN` | `0.0.0.0:8080` | Address and port of the HTTP server, `[::]:8080` for IPv6 |
| `BRIDGE_ALLOW` | private networks | Comma-separated addresses or networks that may read: by default `127.0.0.0/8`, `::1/128`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7`, `fe80::/10`. Loopback is always allowed (health check) |
| `BRIDGE_STATE_DIR` | `/state` | Where the counter state is kept (`counters.json`); mount a volume there |
| `BRIDGE_FAST_S` | `10` | Interval of the fast values, 5 to 60 s |
| `BRIDGE_SLOW_S` | `60` | Interval of the slow values, 10 to 600 s, not below `BRIDGE_FAST_S` |
| `BRIDGE_STATIC_S` | `3600` | Interval of the device data, 600 to 86400 s |
| `BRIDGE_LANG` | `en` | Language of the entity names in the Home Assistant configuration: `en` or `de` |
| `TZ` | `UTC` | Time zone, for example `Europe/Berlin`; used for time stamps and the inverter clock offset |

## HTTP API

Only `GET` and `HEAD`, only for `BRIDGE_ALLOW` and loopback; everything else gets 403. Details and examples:
[docs/api.md](docs/api.md).

| Path | Content |
|---|---|
| `/api/v1/values` | `ok` (fast values fresh), `updated`, `age_s`, `bridge`, `device` (serial number, model, firmware, ratings), `data` (all values; `null` = not fresh or not present on this model) |
| `/api/v1/status` | State of the bridge: cycles, errors in a row, last error, unreadable registers, rejected values with the reason, counter state |
| `/api/v1/catalog` | All entities with entity_id, unique_id, unit, classes, interval and meaning (`?lang=de`) |
| `/api/v1/homeassistant.yaml` | The REST configuration for Home Assistant (`?lang=de`, `?url=…`) |
| `/healthz` | `200 ok` while the fast values are fresh, otherwise `503 stale` |

Version 1 of the API is stable: paths, the structure of `values`, the keys in `data` and the unique ids do not change
within major version 1.

## How the values are checked

| Check | Rule | Effect |
|---|---|---|
| Serial number | first request of every connection | another device: no values, error in the log and in `/api/v1/status` |
| Range | generous limits per key, e.g. state of charge 0–100 %, frequency 40–70 Hz | outside: `null`, listed under `rejected` |
| Total counters | never backwards; a lower reading counts only after it has stood for 30 min without falling (meter replaced); never start at 0 | an outlier: the last good reading stays |
| Daily counters | lower only on a new day, or between 23:30 and 00:30 (inverter clock) down to half or 0.5 kWh, and only at the second reading in a row | a single 0 is ignored |
| Rise | at most 60 kW times the time since the last accepted reading, plus 0.3 kWh | a jump up is ignored |
| State of charge, health | a jump of more than 3 points plus 3 per minute (health: 1 point) counts only at the third reading in a row | a single outlier is ignored |
| Lost in the middle of a cycle | three requests in a row without an answer | the cycle ends instead of waiting for every register |

The last accepted counter readings are saved at most once a minute and on shutdown, so an outlier right after a
restart is caught as well. The derived values: grid import and export from the meter; battery power with the
direction from the energy flow register; house consumption = PV + import + discharge − export − charge (conversion
losses are not in it); the flows split PV first to the house, then to the battery, then to the grid.

## Security

- The bridge never writes to the inverter, and the HTTP server only answers `GET` and `HEAD`.
- There is no login: it is meant for your LAN. Keep `BRIDGE_ALLOW` as narrow as you like and do not forward the port
  to the internet. The answers contain measured values, the model, the serial number and the inverter's address, no
  secrets.
- The image runs as user 10001; the example runs it with a read-only file system, without Linux capabilities and
  with `no-new-privileges`.
- Please report vulnerabilities privately, see [SECURITY.md](SECURITY.md).

## Running without Docker

Python 3.11 or newer, nothing else. Download `sungrow_bridge.py` and `sungrow_modbus.py` into one directory, then:

```sh
SUNGROW_HOST=192.0.2.50 TZ=Europe/Berlin BRIDGE_STATE_DIR="$HOME/.local/state/sungrow-bridge" \
  python3 sungrow_bridge.py serve
```

Or install the command with pipx: `pipx install git+https://github.com/hozwei/sungrow-bridge@v1.1.0`, then
`sungrow-bridge serve`. Other commands: `once` (read once, print everything), `ha-yaml`, `catalog`, `healthcheck`,
`version`; `--help` explains them.

## Image tags and updates

| Tag | Moves to |
|---|---|
| `1` | the newest 1.x release (recommended) |
| `1.1`, `1.1.0` | the newest build of that version |
| `latest` | the newest release |
| `1.1.0-<yyyymmdd>` | one build, never moves (to go back) |

Every Monday a workflow checks whether the official base image `python:3.15-slim` changed. If it did, it rebuilds the
newest release, runs all tests on all three platforms and publishes it under the same tags plus a new dated tag. A
newer Python line is not taken over automatically; it comes with a release.

Each image carries an SBOM and build provenance, and a GitHub attestation you can verify:
`gh attestation verify oci://ghcr.io/hozwei/sungrow-bridge:1 --owner hozwei`

## Development

```sh
python3 -I -B -m unittest discover -s tests -v      # PyYAML is optional (YAML tests)
bash tests/image_smoke_test.sh <image>              # needs Docker
python3 sungrow_bridge.py catalog --format md > docs/entities.md   # after changing the entities
```

The tests use a stand-in inverter (`tests/fake_inverter.py`, made-up values) and never reach a real device. Issues
and pull requests are welcome. The repository is maintained from a separate working copy, so a pull request is
applied by hand and closed once `main` contains the change.

## Affiliation and trademarks

This project is not affiliated with, endorsed by or sponsored by Sungrow Power Supply Co., Ltd. or the Open Home
Foundation. *Sungrow*, *iSolarCloud*, *WiNet* and *Home Assistant* are trademarks of their respective owners and are
used here only to say what this project works with.

The register addresses follow Sungrow's Modbus protocol for hybrid inverters and the community register list
[mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant](https://github.com/mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant).

## License

[MIT](LICENSE)
