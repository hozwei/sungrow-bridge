<!--
  - SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
  - SPDX-License-Identifier: MIT
-->
# HTTP API, version 1

The bridge answers `GET` and `HEAD` only, and only for the addresses and networks in `BRIDGE_ALLOW` plus loopback.
Every other client gets `403 {"error": "forbidden"}` (logged at most once per hour and address), every other method
`405`, unknown paths `404`. Answers carry `Cache-Control: no-store`. There is no access log.

**Stability.** Within major version 1 the paths below, the structure of `/api/v1/values`, the keys in `data` and the
unique ids (`sungrow_<serial number in lower case>_<key>`) stay as they are. New keys and paths may be added. The texts
in `/api/v1/status` (reasons, errors) are for people and may change.

## GET /api/v1/values

The current values. Example (made-up values):

```json
{
  "ok": true,
  "updated": "2026-01-15T09:00:00+01:00",
  "age_s": 2.4,
  "bridge": {"name": "sungrow-bridge", "version": "1.1.0"},
  "device": {
    "serial": "TEST1234567", "model": "SH10RT-V112", "rated_w": 10000, "battery_inverter_w": 10000,
    "battery_capacity_kwh": 9.6, "arm": "ARM_SAPPHIRE-H_V11_V01_A", "dsp": "MDSP_SAPPHIRE-H_V11_V01_A",
    "firmware": ["SAPPHIRE-H_01011.90.01", "SAPPHIRE-H_03011.90.01", "SUBCTL-S_04011.01.00"],
    "battery_firmware": "SBRBCU-S_22011.01.20", "protocol": 16781568, "host": "192.0.2.50:502"
  },
  "data": {
    "running_state": "Running", "dc_power_w": 0, "load_power_w": 1630, "meter_power_w": 1410,
    "grid_import_power_w": 1410, "grid_export_power_w": 0, "battery_soc_pct": 4.6, "battery_net_power_w": 0,
    "battery_state": "idle", "pv_total_kwh": 21456.7, "import_total_kwh": 11234.5, "export_total_kwh": 7890.1,
    "house_consumption_today_kwh": 8.8, "autarky_today_pct": 0.0, "pv_power_avg_1m_w": null,
    "flow_grid_to_load_w": 1410, "export_limit_on": true
  }
}
```

| Field | Meaning |
|---|---|
| `ok` | `true` while the fast values are fresh (read within the last `3 × BRIDGE_FAST_S + 5` seconds) |
| `updated` | time of the last successful read of the fast values (ISO 8601 with offset, time zone `TZ`), or `null` |
| `age_s` | seconds since then |
| `bridge` | name and version of the bridge |
| `device` | serial number, model, rated power, power of the battery converter, battery capacity, software and firmware versions, Modbus protocol version, and the address the bridge reads from; `null` where not (yet) known |
| `data` | every value by key, see [entities.md](entities.md). `null` means: not fresh, rejected by a check, or not present on this model (the inverter answers 0xFFFF). Units are in the key: `_w` watts, `_kwh` kilowatt hours, `_v` volts, `_a` amperes, `_pct` percent, `_hz` hertz, `_c` degrees Celsius, `_s` seconds |

Some keys need a word:

- `battery_net_power_w`: + charging, − discharging. The size comes from the battery power register, the direction
  from the energy flow register (`power_flow`), so the sign convention of the firmware does not matter.
- `meter_power_w`: at the grid meter, + import, − export. `grid_import_power_w` and `grid_export_power_w` are its two
  halves, each 0 or more.
- `house_consumption_today_kwh`, `house_consumption_total_kwh`: PV + import + discharge − export − charge. The
  inverter has no counter of its own for this; conversion losses are not in it.
- `flow_*_w`: the power split onto the paths. PV goes to the house first, then to the battery, then to the grid; the
  battery feeds the house first, then the grid; the grid feeds the house first, then the battery.
- `*_avg_1m_w`, `*_avg_5m_w`: averages over the fast readings of the last 1 and 5 minutes; `null` until 60 % of
  the readings in the window are there.
- `clock_offset_s`: the inverter's clock minus local time (`TZ`) at the moment of reading. The daily counters reset
  by the inverter's clock, and the bridge follows that clock.
- `power_flow`: the raw energy flow bits as names (`pv`, `battery_charging`, `battery_discharging`, `load`,
  `exporting`, `importing`, `load_negative`).

## GET /api/v1/status

The state of the bridge itself, for people and monitoring:

| Field | Meaning |
|---|---|
| `bridge` | name, version, start time, uptime, time zone (and a note if it could not be loaded), language |
| `ok` | as in `/api/v1/values` |
| `inverter` | host, port, unit, serial number and where it came from: `configured` (`SUNGROW_SERIAL`), `state` (from the counter state), `learned` (first connection) or `null` (not known yet) |
| `intervals_s`, `max_age_s` | read interval and freshness limit per group (`fast`, `slow`, `static`) |
| `groups` | per group the last successful read and its age |
| `cycles` | successful and failed cycles, failures in a row, unexpected errors (`crashes`), duration of the last cycle in ms |
| `last_error` | time and text of the last failed cycle |
| `failed_keys` | registers that could not be read in the last cycle |
| `rejected` | per key: how often a check rejected a value, when last, why, and the rejected value |
| `state` | file of the counter state and when it was last saved |
| `allow` | the networks in `BRIDGE_ALLOW` |

## GET /api/v1/catalog

All entities as a list of objects: `key`, `name`, `entity_id`, `unique_id` (`null` while the serial number is not
known yet), `kind` (`number`, `text`, `binary`, `timestamp`), `unit`, `device_class`, `state_class`, `group` (`fast`,
`slow`, `static`) and `desc`. `?lang=de` gives the German names and entity ids; the default is `BRIDGE_LANG`.

## GET /api/v1/homeassistant.yaml

The configuration for Home Assistant's REST integration: one entry for the list under `rest:` with one request every
`BRIDGE_FAST_S` seconds and all entities, as `text/plain`.

| Parameter | Meaning |
|---|---|
| `lang` | `en` or `de` for the entity names (default `BRIDGE_LANG`) |
| `url` | the address under which Home Assistant reaches `/api/v1/values`; default: `http://` + the `Host` header of the request + `/api/v1/values` |

`503` until the first successful read if `SUNGROW_SERIAL` is not set (the unique ids need the serial number); `400` for
an unknown language, a malformed `url` or `Host` header, or more than 10 parameters.

Each entity's availability template first checks that the answer is a JSON object, that `ok` is `true` and that the
value has the expected type; only then does Home Assistant render the value. So a missing, stale or rejected value
makes the entity unavailable, never 0.

## GET /healthz

`200 ok` while the fast values are fresh, otherwise `503 stale` (plain text). The image's health check calls it
through `sungrow_bridge.py healthcheck`.
