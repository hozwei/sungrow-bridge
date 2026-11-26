#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
# SPDX-License-Identifier: MIT
"""sungrow-bridge: local, read-only bridge from a Sungrow SH-RT hybrid inverter to Home Assistant.

Reads the inverter over Modbus TCP (sungrow_modbus.py; it can only read), checks every value (ranges; energy
counters never run backwards and never rise faster than the installation can; daily counters reset only around
midnight; the state of charge does not jump), derives further values (grid import and export, battery power with a
sign, house consumption, self-consumption, self-sufficiency, energy flows, averages over 1 and 5 minutes) and serves
everything as JSON over HTTP. Home Assistant fetches the values with its REST integration (the configuration comes
from GET /api/v1/homeassistant.yaml or the ha-yaml command). A value that is not fresh is null, so the entity in
Home Assistant becomes unavailable instead of freezing.

Standard library only (Python 3.11 or newer). Usage:
  python3 sungrow_bridge.py [serve]          run the service; settings from the environment (SETTINGS below)
  python3 sungrow_bridge.py once             read everything once, print the answer of /api/v1/values plus status
  python3 sungrow_bridge.py ha-yaml --url URL [--serial S] [--lang en|de]
                                             REST configuration for Home Assistant
  python3 sungrow_bridge.py catalog [--lang en|de] [--format json|md]
  python3 sungrow_bridge.py healthcheck      exit code 0 while the fast values are fresh (for the container)
  python3 sungrow_bridge.py version
HTTP (GET and HEAD only, only for the networks in BRIDGE_ALLOW and loopback): /api/v1/values, /api/v1/status,
/api/v1/catalog, /api/v1/homeassistant.yaml, /healthz. Documentation: README.md and docs/api.md.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import http.server
import ipaddress
import json
import math
import os
import re
import signal
import socket
import sys
import threading
import time
import traceback
import unicodedata
import urllib.parse
import urllib.request
from collections import deque
from typing import ClassVar

try:
    import sungrow_modbus
except ImportError:  # started as a script with -I: the script's own directory is not on sys.path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import sungrow_modbus
from sungrow_modbus import REGISTERS, Inverter, ModbusError, Session

VERSION = "1.1.0"
NAME = "sungrow-bridge"
LANGS = ("en", "de")

# ---------- Settings (environment) ----------
PRIVATE_NETS = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7,fe80::/10"
# environment variable -> (key, default); a default of None means: required to read the inverter
SETTINGS = {
    "SUNGROW_HOST": ("host", None),
    "SUNGROW_PORT": ("port", "502"),
    "SUNGROW_UNIT": ("unit", "1"),
    "SUNGROW_SERIAL": ("serial", ""),
    "SUNGROW_TIMEOUT_S": ("timeout_s", "3"),
    "BRIDGE_LISTEN": ("listen", "0.0.0.0:8080"),
    "BRIDGE_ALLOW": ("allow", PRIVATE_NETS),
    "BRIDGE_STATE_DIR": ("state_dir", "/state"),
    "BRIDGE_FAST_S": ("fast_s", "10"),
    "BRIDGE_SLOW_S": ("slow_s", "60"),
    "BRIDGE_STATIC_S": ("static_s", "3600"),
    "BRIDGE_LANG": ("lang", "en"),
    "TZ": ("tz", "UTC"),
}
INT_RANGES = {"port": (1, 65535), "unit": (0, 247), "timeout_s": (1, 30), "fast_s": (5, 60), "slow_s": (10, 600),
              "static_s": (600, 86400)}


def settings_from_env(env, need_host: bool = False) -> dict:
    """Settings from the environment, checked; SystemExit with the reason for a wrong value."""
    out = {}
    for var, (key, default) in SETTINGS.items():
        text = env.get(var)
        text = (default if text is None or text.strip() == "" else text.strip())
        if key in INT_RANGES:
            low, high = INT_RANGES[key]
            if not re.fullmatch(r"[0-9]{1,6}", text) or not low <= int(text) <= high:
                raise SystemExit(f"{var} must be a whole number from {low} to {high}")
            out[key] = int(text)
        else:
            out[key] = text
    if out["host"] is None:
        if need_host:
            raise SystemExit("SUNGROW_HOST is required: IP address or host name of the inverter (LAN port) or of "
                             "its WiNet-S dongle")
    elif not sungrow_modbus.HOST.fullmatch(out["host"]):
        raise SystemExit("SUNGROW_HOST: an IP address or host name, for example 192.0.2.50")
    serial = out["serial"].upper()
    if serial and not sungrow_modbus.SERIAL.fullmatch(serial):
        raise SystemExit("SUNGROW_SERIAL: the serial number of the inverter (6 to 20 letters and digits), or empty "
                         "to accept the first inverter that answers")
    out["serial"] = serial or None
    if out["slow_s"] < out["fast_s"]:
        raise SystemExit("BRIDGE_SLOW_S must not be smaller than BRIDGE_FAST_S")
    m = re.fullmatch(r"\[?([0-9A-Fa-f:.]+)\]?:([0-9]{1,5})", out["listen"])
    if not m or not 1 <= int(m.group(2)) <= 65535:
        raise SystemExit("BRIDGE_LISTEN: <address>:<port>, for example 0.0.0.0:8080 or [::]:8080")
    try:
        ipaddress.ip_address(m.group(1))
        out["allow_nets"] = [ipaddress.ip_network(part.strip(), strict=False)
                             for part in out["allow"].split(",") if part.strip()]
    except ValueError as e:
        raise SystemExit(f"BRIDGE_LISTEN or BRIDGE_ALLOW: {e}") from None
    if not out["allow_nets"]:
        raise SystemExit("BRIDGE_ALLOW: at least one address or network")
    out["listen_host"], out["listen_port"] = m.group(1), int(m.group(2))
    if out["lang"] not in LANGS:
        raise SystemExit("BRIDGE_LANG: en or de")
    if not os.path.isabs(out["state_dir"]):
        raise SystemExit("BRIDGE_STATE_DIR must be an absolute path")
    return out


# ---------- Time ----------
class Clock:
    """Wall clock and local time (time zone from TZ; UTC if the zone cannot be loaded)."""

    def __init__(self, tz: str = "UTC"):
        self.zone, self.zone_note = dt.UTC, ""
        if tz != "UTC":
            try:
                if not re.fullmatch(r"[A-Za-z0-9_+/-]{1,64}", tz):
                    raise ValueError("not a time zone name")
                from zoneinfo import ZoneInfo
                self.zone = ZoneInfo(tz)
            except Exception as e:  # zoneinfo or its data missing, or an unknown zone
                self.zone_note = f"time zone {tz!r} not loadable ({type(e).__name__}); using UTC"

    def time(self) -> float:
        return time.time()

    def mono(self) -> float:
        return time.monotonic()

    def local(self, ts: float) -> dt.datetime:
        return dt.datetime.fromtimestamp(ts, self.zone)

    def iso(self, ts):
        return None if ts is None else self.local(ts).isoformat(timespec="seconds")


_LOG_CLOCK = None  # clock for the time stamps in the log (local time)


def say(text: str) -> None:
    """One line in the log (stderr; in a container: docker logs). There are no secrets to leak."""
    stamp = (_LOG_CLOCK.local(time.time()).strftime("%Y-%m-%dT%H:%M:%S") if _LOG_CLOCK is not None
             else time.strftime("%Y-%m-%dT%H:%M:%S"))
    sys.stderr.write(stamp + " " + text.replace("\n", " ") + "\n")
    sys.stderr.flush()


# ---------- Reading ----------
class CycleAbort(Exception):
    """Several requests in a row without an answer: end the cycle instead of letting every register time out."""


class CountingSession(Session):
    """Session of sungrow_modbus that ends the cycle (CycleAbort) after MAX_FAILURES failed requests in a row."""
    MAX_FAILURES = 3

    def __init__(self, inverter):
        super().__init__(inverter)
        self.failures = 0

    def read_words(self, kind: str, addr: int, count: int) -> list:
        try:
            words = super().read_words(kind, addr, count)
        except ModbusError as e:
            self.failures += 1
            if self.failures >= self.MAX_FAILURES:
                raise CycleAbort(f"{self.failures} requests in a row without an answer, last: {e}") from None
            raise
        self.failures = 0
        return words


class BridgeInverter(Inverter):
    def session(self) -> Session:
        return CountingSession(self)


# ---------- Groups: what is read how often ----------
# fast (every 10 s): what automations and dashboards need (power, state of charge, state, energy counters);
# slow (every 60 s): voltages, currents, temperatures, settings (they change slowly; Home Assistant does not have to
# record them every few seconds); static (hourly): device, firmware, capacity and what this model lacks (0xFFFF).
# Every key of REGISTERS is in exactly one group (test); a new register must be placed here.
FAST = (
    "running_state", "power_flow", "dc_power_w", "load_power_w", "meter_power_w", "export_power_w",
    "battery_soc_pct", "battery_power_w",
    "pv_today_kwh", "pv_total_kwh", "pv_export_today_kwh", "pv_export_total_kwh", "output_today_kwh",
    "output_total_kwh", "import_today_kwh", "import_total_kwh", "export_today_kwh", "export_total_kwh",
    "direct_consumption_today_kwh", "direct_consumption_total_kwh", "battery_charge_today_kwh",
    "battery_charge_total_kwh", "battery_charge_pv_today_kwh", "battery_charge_pv_total_kwh",
    "battery_discharge_today_kwh", "battery_discharge_total_kwh",
)
STATIC = (
    "firmware_1", "firmware_2", "firmware_3", "firmware_battery", "protocol_version", "arm_software", "dsp_software",
    "serial", "device_type", "rated_power_w", "battery_capacity_kwh", "bdc_rated_power_w", "export_limit_min_w",
    "export_limit_max_w", "mppt3_v", "mppt3_a", "mppt4_v", "mppt4_a", "active_power_limit", "active_power_limit_pct",
    "apl_shutdown_at_zero",
)
SLOW = tuple(k for k in REGISTERS if k not in FAST and k not in STATIC)
GROUPS = {"fast": FAST, "slow": SLOW, "static": STATIC}

# Derived values and the group whose interval keeps them fresh
DERIVED = {
    "grid_import_power_w": "fast", "grid_export_power_w": "fast",
    "battery_net_power_w": "fast", "battery_charge_power_w": "fast", "battery_discharge_power_w": "fast",
    "battery_state": "fast", "flow_pv": "fast", "flow_battery_charging": "fast", "flow_battery_discharging": "fast",
    "flow_importing": "fast", "flow_exporting": "fast",
    "house_consumption_today_kwh": "fast", "house_consumption_total_kwh": "fast",
    "self_consumption_today_pct": "fast", "autarky_today_pct": "fast",
    "pv_power_avg_1m_w": "fast", "pv_power_avg_5m_w": "fast", "load_power_avg_1m_w": "fast",
    "load_power_avg_5m_w": "fast", "grid_power_avg_1m_w": "fast", "grid_power_avg_5m_w": "fast",
    "battery_power_avg_1m_w": "fast", "battery_power_avg_5m_w": "fast",
    "flow_pv_to_load_w": "fast", "flow_pv_to_battery_w": "fast", "flow_pv_to_grid_w": "fast",
    "flow_battery_to_load_w": "fast", "flow_battery_to_grid_w": "fast", "flow_grid_to_load_w": "fast",
    "flow_grid_to_battery_w": "fast",
    "mppt1_power_w": "slow", "mppt2_power_w": "slow", "clock_offset_s": "slow",
    "export_limit_on": "slow", "backup_mode_on": "slow",
}
KEY_GROUP = dict({k: g for g, keys in GROUPS.items() for k in keys}, **DERIVED)
AVERAGES = {  # name -> (source, window in s)
    "pv_power_avg_1m_w": ("dc_power_w", 60), "pv_power_avg_5m_w": ("dc_power_w", 300),
    "load_power_avg_1m_w": ("load_power_w", 60), "load_power_avg_5m_w": ("load_power_w", 300),
    "grid_power_avg_1m_w": ("meter_power_w", 60), "grid_power_avg_5m_w": ("meter_power_w", 300),
    "battery_power_avg_1m_w": ("battery_net_power_w", 60), "battery_power_avg_5m_w": ("battery_net_power_w", 300),
}
AVG_COVERAGE = 0.6  # share of the cycles in the window that must have been read, otherwise null

# ---------- Checks ----------
# Range per key (in units); outside -> null. Generous on purpose: they catch read errors, not operating states.
RANGES = {
    "dc_power_w": (0, 15000), "load_power_w": (-20000, 60000), "meter_power_w": (-60000, 60000),
    "export_power_w": (-60000, 60000), "active_power_w": (-15000, 15000), "battery_power_w": (-15000, 15000),
    "backup_power_w": (-15000, 15000), "reactive_power_var": (-15000, 15000), "power_factor": (-1, 1),
    "battery_soc_pct": (0, 100), "battery_soh_pct": (0, 100), "battery_voltage_v": (0, 1000),
    "battery_current_a": (-200, 200), "battery_temperature_c": (-40, 100), "inverter_temperature_c": (-40, 120),
    "grid_frequency_hz": (40, 70), "battery_capacity_kwh": (0, 200),
    "bms_max_charge_a": (0, 1000), "bms_max_discharge_a": (0, 1000),
}
for _n in (1, 2, 3, 4):
    RANGES[f"mppt{_n}_v"], RANGES[f"mppt{_n}_a"] = (0, 1100), (0, 40)
for _p in "abc":
    RANGES[f"phase_{_p}_v"], RANGES[f"meter_phase_{_p}_v"] = (0, 300), (0, 300)
    RANGES[f"phase_{_p}_a"], RANGES[f"meter_phase_{_p}_a"] = (-200, 200), (0, 200)
    RANGES[f"meter_phase_{_p}_w"], RANGES[f"backup_phase_{_p}_w"] = (-25000, 25000), (-15000, 15000)
COUNTERS = {k: ("daily" if k.endswith("_today_kwh") else "total") for k in REGISTERS
            if k.endswith("_today_kwh") or k.endswith("_total_kwh")}
COUNTERS.update(house_consumption_today_kwh="daily", house_consumption_total_kwh="total")
for _k, _kind in COUNTERS.items():
    RANGES.setdefault(_k, (0, 300) if _kind == "daily" else (0, 10_000_000))
MAX_KW = 60.0  # no counter rises faster (house connection); catches jumps caused by read errors
SLACK_KWH = 0.3  # resolution of 0.1 kWh and the offset between the counters
TOTAL_CONFIRM_S = 1800  # how long a total counter must stay lower before it counts as restarted (meter replaced)
SPIKES = {"battery_soc_pct": (3.0, 3.0), "battery_soh_pct": (1.0, 0.0)}  # allowed jump: a + b per minute
SPIKE_CONFIRM = 3  # this many readings in a row, then the jump counts as real
STATE_FILE = "counters.json"
LEGACY_STATE_FILE = "zaehler.json"  # name used by version 1.0.0; read once if counters.json is missing


class Counter:
    """Guard for one energy counter (kWh). total: never backwards; a lower reading counts only once it has stood
    for TOTAL_CONFIRM_S without a break and without falling further (meter replaced or reset). daily: lower only on a
    new day (the date changed since the last accepted reading) or between 23:30 and 00:30 down to at most half the
    old reading or 0.5 kWh, and only at the second reading in a row. Both: rise at most MAX_KW times the hours since
    the last accepted reading plus SLACK_KWH. A total counter never starts at 0.
    Midnight and the date follow the inverter's clock (it resets the daily counters; local_now and local_then are
    local time plus its measured offset).
    A rejected reading returns the last accepted one (a counter stays right that way: never too high)."""

    def __init__(self, kind: str):
        self.kind, self.value, self.t = kind, None, None
        self.lower_since = self.lower_last = None  # total: lower reading since
        self.reset_pending = None  # daily: first reading of the reset

    def restore(self, value: float, t: float) -> None:
        self.value, self.t = value, t

    def feed(self, v: float, now: float, local_now: dt.datetime, local_then) -> tuple:
        """(output, reason or None, accepted?)."""
        if self.value is None:
            if self.kind == "total" and v <= 0:
                return None, "total counter reads 0", False
            self._take(v, now)
            return v, None, True
        hours = max(now - self.t, 0.0) / 3600
        if v >= self.value:
            self.lower_since = self.lower_last = self.reset_pending = None
            if v - self.value > MAX_KW * hours + SLACK_KWH:
                return self.value, f"rises too fast ({self.value} -> {v} kWh)", False
            self._take(v, now)
            return v, None, True
        if self.kind == "daily":
            window = ((local_now.hour == 23 and local_now.minute >= 30)
                      or (local_now.hour == 0 and local_now.minute < 30))
            new_day = local_then is not None and local_then.date() != local_now.date()
            small = v <= max(0.5 * self.value, 0.5)
            if new_day or (window and small):
                if self.reset_pending is not None:
                    self.reset_pending = None
                    self._take(v, now)
                    return v, None, True
                self.reset_pending = v
                return self.value, f"new day {self.value} -> {v} kWh, waiting for the second reading", False
            self.reset_pending = None
            return self.value, f"runs backwards ({self.value} -> {v} kWh)", False
        if self.lower_since is None or v < self.lower_last:
            self.lower_since = now
        self.lower_last = v
        if now - self.lower_since >= TOTAL_CONFIRM_S:
            self.lower_since = self.lower_last = None
            self._take(v, now)
            return v, f"total counter restarted ({self.value} kWh accepted after {TOTAL_CONFIRM_S // 60} min)", True
        return self.value, f"runs backwards ({self.value} -> {v} kWh)", False

    def _take(self, v: float, now: float) -> None:
        self.value, self.t = v, now


class Spike:
    """Guard against jumps (state of charge): allowed are step plus per_min per minute since the last accepted value;
    a bigger jump counts only after SPIKE_CONFIRM readings in a row; until then the last value stays."""

    def __init__(self, step: float, per_min: float):
        self.step, self.per_min, self.value, self.t, self.pending = step, per_min, None, None, 0

    def feed(self, v: float, now: float) -> tuple:
        if self.value is None or abs(v - self.value) <= self.step + self.per_min * max(now - self.t, 0) / 60:
            self.value, self.t, self.pending = v, now, 0
            return v, None
        self.pending += 1
        if self.pending >= SPIKE_CONFIRM:
            self.value, self.t, self.pending = v, now, 0
            return v, None
        return self.value, f"jump {self.value} -> {v}, waiting ({self.pending}/{SPIKE_CONFIRM})"


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def flows(pv, load, imp, exp, charge, discharge) -> dict:
    """Split of the power onto the paths (W), as an energy flow card shows it. Order: PV supplies the house first,
    then the battery, the rest goes to the grid; the battery supplies the house first, then the grid; the grid
    supplies the house first, then the battery. PV is DC, the rest AC: conversion losses stay unassigned. If one
    value is missing, all are null."""
    keys = ("flow_pv_to_load_w", "flow_pv_to_battery_w", "flow_pv_to_grid_w", "flow_battery_to_load_w",
            "flow_battery_to_grid_w", "flow_grid_to_load_w", "flow_grid_to_battery_w")
    if not all(is_num(x) for x in (pv, load, imp, exp, charge, discharge)):
        return dict.fromkeys(keys)
    pv, load, imp, exp, charge, discharge = (max(x, 0) for x in (pv, load, imp, exp, charge, discharge))
    pv_load = min(pv, load)
    pv_battery = min(pv - pv_load, charge)
    pv_grid = min(pv - pv_load - pv_battery, exp)
    battery_load = min(discharge, load - pv_load)
    battery_grid = min(discharge - battery_load, exp - pv_grid)
    grid_load = min(imp, load - pv_load - battery_load)
    grid_battery = min(imp - grid_load, charge - pv_battery)
    return dict(zip(keys, (round(max(x, 0)) for x in (pv_load, pv_battery, pv_grid, battery_load, battery_grid,
                                                       grid_load, grid_battery)), strict=True))


# ---------- The bridge ----------
class Bridge:
    """Read (cycle, called by the poller), check, derive and serve (payload, status). Thread safe."""

    def __init__(self, settings: dict, inverter: Inverter, clock: Clock, persist: bool = True):
        self.s, self.inv, self.clock = settings, inverter, clock
        self.lock = threading.RLock()
        self.save_lock = threading.Lock()  # one writer of the counter state at a time
        self.values = {}  # key -> (value, time)
        self.group_ok = {}  # group -> last time with values
        self.next_due = {"fast": 0.0, "slow": 0.0, "static": 0.0}
        self.interval = {"fast": settings["fast_s"], "slow": settings["slow_s"], "static": settings["static_s"]}
        self.max_age = {g: 3 * i + 5 + (i if g == "static" else 0) for g, i in self.interval.items()}
        self.series = {src: deque() for src in {s for s, _ in AVERAGES.values()}}
        self.counters = {k: Counter(kind) for k, kind in COUNTERS.items()}
        self.spikes = {k: Spike(*v) for k, v in SPIKES.items()}
        self.rejected = {}  # key -> {count, last, reason, value}
        self.cycles_ok = self.cycles_failed = self.consecutive_failures = self.crashes = 0
        self.last_error, self.last_cycle_ms, self.failed_keys = None, None, []
        self.inverter_offset_s = None  # inverter clock minus local time (for the day change of the counters)
        self.serial_source = "configured" if inverter.serial else None  # configured, state or learned
        self.started = clock.time()
        self.state_path = os.path.join(settings["state_dir"], STATE_FILE) if persist else None
        self.state_dirty, self.state_saved = False, None
        self._log_times = {}
        if self.state_path:
            self._load_state()

    # --- Counter state (survives restarts; without it a read error right after a start could slip through) ---
    def _load_state(self) -> None:
        path = self.state_path
        if not os.path.exists(path):
            legacy = os.path.join(os.path.dirname(path), LEGACY_STATE_FILE)
            if not os.path.exists(legacy):
                say(f"Counter state: {path} does not exist yet, starting without")
                return
            path = legacy
        try:
            with open(path, encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, ValueError) as e:
            say(f"Counter state not readable ({type(e).__name__}), starting without")
            return
        serial = state.get("serial") if isinstance(state, dict) else None
        if not isinstance(serial, str) or not sungrow_modbus.SERIAL.fullmatch(serial):
            say("Counter state has no valid serial number, starting without")
            return
        if self.inv.serial is not None and serial != self.inv.serial:
            say(f"Counter state belongs to another inverter ({serial}), starting without")
            return
        if self.inv.serial is None:
            self.inv.serial, self.serial_source = serial, "state"
            say(f"Serial number {serial} taken from the counter state (SUNGROW_SERIAL is not set)")
        restored = 0
        for key, entry in (state.get("counters") or {}).items():
            if key in self.counters and isinstance(entry, dict) and is_num(entry.get("v")) and is_num(entry.get("t")):
                self.counters[key].restore(float(entry["v"]), float(entry["t"]))
                restored += 1
        say(f"Counter state: {restored} counters from {path}")

    def save_state(self, force: bool = False) -> None:
        """Write the counter state (poller: at most once a minute; on shutdown: forced). One writer at a time, each
        through its own temporary file, so a save at shutdown never collides with one of the poller."""
        if not self.state_path:
            return
        with self.save_lock:
            with self.lock:
                if not (self.state_dirty or force) or self.inv.serial is None:
                    return
                state = {"version": 1, "serial": self.inv.serial, "saved": self.clock.iso(self.clock.time()),
                         "counters": {k: {"v": c.value, "t": c.t} for k, c in self.counters.items()
                                      if c.value is not None}}
                self.state_dirty = False
            tmp = f"{self.state_path}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(state, f, ensure_ascii=False, indent=1)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.state_path)
                self.state_saved = self.clock.time()
            except OSError as e:
                self.state_dirty = True
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                self._log_limited("state", f"Counter state not saved ({type(e).__name__}: {e})")

    # --- Reading ---
    def cycle(self):
        """One cycle: read the groups that are due over one connection. True read, False error, None nothing due."""
        now = self.clock.time()
        groups = [g for g in ("fast", "slow", "static") if now >= self.next_due[g]]
        if not groups:
            return None
        regs = [REGISTERS[k] for g in groups for k in GROUPS[g]]
        t0 = self.clock.mono()
        try:
            with self.inv.session() as session:
                if self.inv.serial is None:  # trust on first use: keep the serial of the first device that answers
                    self.inv.serial, self.serial_source = session.serial, "learned"
                    self.state_dirty = True
                    say(f"Serial number {session.serial} learned from the first connection; from now on only this "
                        f"inverter is accepted (set SUNGROW_SERIAL={session.serial} to make it explicit)")
                values, _raws, failed = session.read(regs)
        except (ModbusError, CycleAbort) as e:
            text = str(e)[:300]
            if self.serial_source in ("learned", "state") and "is not the inverter" in text:
                text += (" The expected serial number was learned automatically: after replacing the inverter set "
                         "SUNGROW_SERIAL or delete counters.json in BRIDGE_STATE_DIR.")
            with self.lock:
                self.cycles_failed += 1
                self.consecutive_failures += 1
                self.last_error = (now, text)
                n = self.consecutive_failures
            if n in (1, 3) or n % 360 == 0:
                say(f"Reading failed ({n} in a row): {text}")
            return False
        ms = round((self.clock.mono() - t0) * 1000)
        with self.lock:
            if self.consecutive_failures:
                say(f"Inverter reachable again after {self.consecutive_failures} failed attempts")
            self.cycles_ok += 1
            self.consecutive_failures = 0
            self.last_cycle_ms, self.failed_keys = ms, sorted(failed)
            for key, value in values.items():
                self.values[key] = (self._check(key, value, now), now)
            for g in groups:
                if any(k in values for k in GROUPS[g]):
                    self.group_ok[g] = now
                    # due 1 s early, so the interval does not fail on the milliseconds of the timer
                    self.next_due[g] = now + self.interval[g] - 1
            self._derive(now, sample="fast" in groups and self.group_ok.get("fast") == now)
            first = self.cycles_ok == 1
        if failed:
            self._log_limited("failed:" + ",".join(sorted(failed)), f"not readable: {', '.join(sorted(failed))}")
        if first:
            say(f"First read in {ms} ms: {len(values)} values, {len(failed)} not readable")
        if self.state_dirty and (self.state_saved is None or now - self.state_saved >= 60):
            self.save_state()
        return True

    def _check(self, key: str, value, now: float):
        if value is None:
            return None
        rng = RANGES.get(key)
        if rng is not None and is_num(value) and not rng[0] <= value <= rng[1]:
            self._reject(key, value, now, f"outside {rng[0]} to {rng[1]}")
            return None
        if key in self.counters and is_num(value):
            return self._counter(key, float(value), now)
        if key in self.spikes and is_num(value):
            out, why = self.spikes[key].feed(value, now)
            if why:
                self._reject(key, value, now, why)
            return out
        return value

    def _counter(self, key: str, value: float, now: float):
        c = self.counters[key]
        shift = dt.timedelta(seconds=self.inverter_offset_s or 0)
        then = self.clock.local(c.t) + shift if c.t is not None else None
        out, why, taken = c.feed(value, now, self.clock.local(now) + shift, then)
        if taken:
            self.state_dirty = True
        if why:
            self._reject(key, value, now, why)
        return None if out is None else round(out, 1)

    def _reject(self, key: str, value, now: float, why: str) -> None:
        entry = self.rejected.setdefault(key, {"count": 0})
        entry.update(count=entry["count"] + 1, last=self.clock.iso(now), reason=why, value=value)
        self._log_limited("reject:" + key, f"{key}: {why} (value {value})")

    def _log_limited(self, topic: str, text: str, every_s: int = 3600) -> None:
        """At most one line per topic and hour, so a recurring error does not flood the log."""
        now = time.monotonic()
        if now - self._log_times.get(topic, -1e9) >= every_s:
            self._log_times[topic] = now
            say(text)

    def _fresh(self, key: str, now: float):
        entry = self.values.get(key)
        if entry is None or now - entry[1] > self.max_age[KEY_GROUP.get(key, "fast")]:
            return None
        return entry[0]

    def _derive(self, now: float, sample: bool) -> None:
        """Derived values from fresh values. The fast ones (DERIVED = fast) only when this cycle brought fast values
        (sample): otherwise averages and counter guards would get no new reading and would not age."""
        f = lambda k: self._fresh(k, now)
        d = {}
        # slow ones: MPPT power, clock, switches among the settings
        for n in (1, 2):
            volt, amp = f(f"mppt{n}_v"), f(f"mppt{n}_a")
            d[f"mppt{n}_power_w"] = round(volt * amp) if is_num(volt) and is_num(amp) else None
        for key, src in (("export_limit_on", "export_limit"), ("backup_mode_on", "backup_mode")):
            d[key] = {"on": True, "off": False}.get(f(src))
        clock, read_at = f("clock"), self.values.get("clock", (None, now))[1]
        try:
            inverter_time = dt.datetime.fromisoformat(clock) if isinstance(clock, str) else None
        except ValueError:
            inverter_time = None
        # against the local time of the reading, not against now (the clock is read only once a minute)
        offset = (round((inverter_time - self.clock.local(read_at).replace(tzinfo=None)).total_seconds())
                  if inverter_time else None)
        d["clock_offset_s"] = offset
        if offset is not None and abs(offset) <= 12 * 3600:
            self.inverter_offset_s = offset
        if sample:
            # grid and battery
            meter = f("meter_power_w")
            d["grid_import_power_w"] = max(meter, 0) if is_num(meter) else None
            d["grid_export_power_w"] = max(-meter, 0) if is_num(meter) else None
            flow, battery = f("power_flow"), f("battery_power_w")
            flags = isinstance(flow, list)
            charging = flags and "battery_charging" in flow
            discharging = flags and "battery_discharging" in flow
            net = None  # direction from the energy flow, size from the register (its sign depends on the firmware)
            if flags and is_num(battery) and not (charging and discharging):
                net = abs(battery) if charging else -abs(battery) if discharging else 0
            d["battery_net_power_w"] = net
            d["battery_charge_power_w"] = max(net, 0) if net is not None else None
            d["battery_discharge_power_w"] = max(-net, 0) if net is not None else None
            d["battery_state"] = (None if not flags or (charging and discharging)
                                  else "charging" if charging else "discharging" if discharging else "idle")
            d.update(flows(f("dc_power_w"), f("load_power_w"), d["grid_import_power_w"], d["grid_export_power_w"],
                           d["battery_charge_power_w"], d["battery_discharge_power_w"]))
            for key, bit in (("flow_pv", "pv"), ("flow_battery_charging", "battery_charging"),
                             ("flow_battery_discharging", "battery_discharging"), ("flow_importing", "importing"),
                             ("flow_exporting", "exporting")):
                d[key] = (bit in flow) if flags else None
            # house consumption from the energy balance: PV + import + discharge - export - charge
            # (without conversion losses)
            for span in ("today", "total"):
                parts = [f(f"{name}_{span}_kwh") for name in ("pv", "import", "battery_discharge", "export",
                                                              "battery_charge")]
                key = f"house_consumption_{span}_kwh"
                d[key] = (self._counter(key, round(max(parts[0] + parts[1] + parts[2] - parts[3] - parts[4], 0.0), 1),
                                        now) if all(is_num(p) for p in parts) else None)
            pv, pv_export = f("pv_today_kwh"), f("pv_export_today_kwh")
            imp, use = f("import_today_kwh"), d["house_consumption_today_kwh"]
            d["self_consumption_today_pct"] = (round(min(max((pv - pv_export) / pv * 100, 0.0), 100.0), 1)
                                               if is_num(pv) and is_num(pv_export) and pv > 0 else None)
            d["autarky_today_pct"] = (round(min(max((1 - imp / use) * 100, 0.0), 100.0), 1)
                                      if is_num(imp) and is_num(use) and use > 0 else None)
            # averages over the fast readings of the last 5 minutes
            for src, value in (("dc_power_w", f("dc_power_w")), ("load_power_w", f("load_power_w")),
                               ("meter_power_w", meter), ("battery_net_power_w", net)):
                q = self.series[src]
                if is_num(value):
                    q.append((now, value))
                while q and now - q[0][0] > 300:
                    q.popleft()
            for key, (src, window) in AVERAGES.items():
                points = [v for t, v in self.series[src] if now - t <= window]
                need = math.ceil(AVG_COVERAGE * window / self.interval["fast"])
                d[key] = round(sum(points) / len(points)) if len(points) >= need else None
        for key, value in d.items():
            self.values[key] = (value, now)

    # --- Serving ---
    def ok(self, now=None) -> bool:
        now = self.clock.time() if now is None else now
        t = self.group_ok.get("fast")
        return t is not None and now - t <= self.max_age["fast"]

    def payload(self) -> dict:
        now = self.clock.time()
        with self.lock:
            data = {k: self._fresh(k, now) for k in KEY_GROUP}
            updated = self.group_ok.get("fast")
            device = {"serial": self._fresh("serial", now), "model": self._fresh("device_type", now),
                      "rated_w": self._fresh("rated_power_w", now),
                      "battery_inverter_w": self._fresh("bdc_rated_power_w", now),
                      "battery_capacity_kwh": self._fresh("battery_capacity_kwh", now),
                      "arm": self._fresh("arm_software", now), "dsp": self._fresh("dsp_software", now),
                      "firmware": [self._fresh(k, now) for k in ("firmware_1", "firmware_2", "firmware_3")],
                      "battery_firmware": self._fresh("firmware_battery", now),
                      "protocol": self._fresh("protocol_version", now),
                      "host": f"{self.inv.host}:{self.inv.port}"}
            return {"ok": self.ok(now), "updated": self.clock.iso(updated),
                    "age_s": None if updated is None else round(now - updated, 1),
                    "bridge": {"name": NAME, "version": VERSION}, "device": device, "data": data}

    def status(self) -> dict:
        now = self.clock.time()
        with self.lock:
            return {
                "bridge": {"name": NAME, "version": VERSION, "started": self.clock.iso(self.started),
                           "uptime_s": round(now - self.started), "timezone": self.s["tz"],
                           "timezone_note": self.clock.zone_note or None, "language": self.s["lang"]},
                "ok": self.ok(now),
                "inverter": {"host": self.inv.host, "port": self.inv.port, "unit": self.inv.unit,
                             "serial": self.inv.serial, "serial_source": self.serial_source},
                "intervals_s": dict(self.interval), "max_age_s": dict(self.max_age),
                "groups": {g: {"last_ok": self.clock.iso(t), "age_s": round(now - t, 1)}
                           for g, t in self.group_ok.items()},
                "cycles": {"ok": self.cycles_ok, "failed": self.cycles_failed,
                           "consecutive_failures": self.consecutive_failures, "crashes": self.crashes,
                           "last_ms": self.last_cycle_ms},
                "last_error": None if self.last_error is None else {"at": self.clock.iso(self.last_error[0]),
                                                                    "text": self.last_error[1]},
                "failed_keys": self.failed_keys,
                "rejected": self.rejected,
                "state": {"file": self.state_path, "saved": self.clock.iso(self.state_saved)},
                "allow": [str(n) for n in self.s["allow_nets"]],
            }


# ---------- Entities for Home Assistant ----------
class Entity:
    """One entity in Home Assistant: key in data, names (English, German), kind (number, text, binary, timestamp),
    unit, device_class, state_class, meaning. The German names are those of version 1.0.0; they make the entity_ids
    and must not change."""

    def __init__(self, key, en, de, kind="number", unit=None, device_class=None, state_class=None, desc=""):
        self.key, self.names, self.kind, self.unit = key, {"en": en, "de": de}, kind, unit
        self.device_class, self.state_class, self.desc = device_class, state_class, desc

    def name(self, lang: str = "en") -> str:
        return self.names[lang]


def _power(key, en, de, desc=""):
    return Entity(key, en, de, "number", "W", "power", "measurement", desc)


def _energy(key, en, de, desc=""):
    return Entity(key, en, de, "number", "kWh", "energy", "total_increasing", desc)


def _volt(key, en, de):
    return Entity(key, en, de, "number", "V", "voltage", "measurement")


def _amp(key, en, de):
    return Entity(key, en, de, "number", "A", "current", "measurement")


def _pct(key, en, de, device_class=None, desc=""):
    return Entity(key, en, de, "number", "%", device_class, "measurement", desc)


_S = "Sungrow "
CATALOG = [
    # PV
    _power("dc_power_w", _S + "PV Power", _S + "PV Leistung", "PV power (DC, all MPPTs)"),
    _power("pv_power_avg_1m_w", _S + "PV Power Average 1 min", _S + "PV Leistung Mittel 1 min",
           "Average of the PV power over 1 min"),
    _power("pv_power_avg_5m_w", _S + "PV Power Average 5 min", _S + "PV Leistung Mittel 5 min",
           "Average of the PV power over 5 min"),
    _power("mppt1_power_w", _S + "PV MPPT1 Power", _S + "PV MPPT1 Leistung", "Voltage times current at MPPT 1"),
    _volt("mppt1_v", _S + "PV MPPT1 Voltage", _S + "PV MPPT1 Spannung"),
    _amp("mppt1_a", _S + "PV MPPT1 Current", _S + "PV MPPT1 Strom"),
    _power("mppt2_power_w", _S + "PV MPPT2 Power", _S + "PV MPPT2 Leistung", "Voltage times current at MPPT 2"),
    _volt("mppt2_v", _S + "PV MPPT2 Voltage", _S + "PV MPPT2 Spannung"),
    _amp("mppt2_a", _S + "PV MPPT2 Current", _S + "PV MPPT2 Strom"),
    _energy("pv_today_kwh", _S + "PV Yield Today", _S + "PV Ertrag heute"),
    _energy("pv_total_kwh", _S + "PV Yield Total", _S + "PV Ertrag gesamt"),
    _energy("direct_consumption_today_kwh", _S + "PV Direct Consumption Today", _S + "PV direkt verbraucht heute"),
    _energy("direct_consumption_total_kwh", _S + "PV Direct Consumption Total", _S + "PV direkt verbraucht gesamt"),
    _energy("pv_export_today_kwh", _S + "PV Exported Today", _S + "PV eingespeist heute"),
    _energy("pv_export_total_kwh", _S + "PV Exported Total", _S + "PV eingespeist gesamt"),
    Entity("flow_pv", _S + "PV Producing", _S + "PV erzeugt", "binary", device_class="power",
           desc="Energy flow: PV is producing"),
    # Battery
    _pct("battery_soc_pct", _S + "Battery State of Charge", _S + "Batterie Ladestand", "battery"),
    _power("battery_net_power_w", _S + "Battery Power", _S + "Batterie Leistung", "Battery: + charging, − discharging"),
    _power("battery_power_avg_1m_w", _S + "Battery Power Average 1 min", _S + "Batterie Leistung Mittel 1 min",
           "+ charging, − discharging, over 1 min"),
    _power("battery_power_avg_5m_w", _S + "Battery Power Average 5 min", _S + "Batterie Leistung Mittel 5 min",
           "+ charging, − discharging, over 5 min"),
    _power("battery_charge_power_w", _S + "Battery Charging Power", _S + "Batterie Ladeleistung",
           "Charging power of the battery (0 while discharging)"),
    _power("battery_discharge_power_w", _S + "Battery Discharging Power", _S + "Batterie Entladeleistung",
           "Discharging power of the battery (0 while charging)"),
    Entity("battery_state", _S + "Battery State", _S + "Batterie Zustand", "text",
           desc="charging, discharging or idle"),
    Entity("flow_battery_charging", _S + "Battery Charging", _S + "Batterie lädt", "binary",
           device_class="battery_charging", desc="Energy flow: the battery is charging"),
    Entity("flow_battery_discharging", _S + "Battery Discharging", _S + "Batterie entlädt", "binary",
           device_class="power", desc="Energy flow: the battery is discharging"),
    _volt("battery_voltage_v", _S + "Battery Voltage", _S + "Batterie Spannung"),
    _amp("battery_current_a", _S + "Battery Current", _S + "Batterie Strom"),
    Entity("battery_temperature_c", _S + "Battery Temperature", _S + "Batterie Temperatur", "number", "°C",
           "temperature", "measurement"),
    _pct("battery_soh_pct", _S + "Battery State of Health", _S + "Batterie Gesundheit", desc="State of health"),
    Entity("battery_capacity_kwh", _S + "Battery Capacity", _S + "Batterie Kapazität", "number", "kWh",
           "energy_storage", "measurement"),
    _amp("bms_max_charge_a", _S + "Battery Max Charge Current", _S + "Batterie max. Ladestrom"),
    _amp("bms_max_discharge_a", _S + "Battery Max Discharge Current", _S + "Batterie max. Entladestrom"),
    _energy("battery_charge_today_kwh", _S + "Battery Charged Today", _S + "Batterie geladen heute"),
    _energy("battery_charge_total_kwh", _S + "Battery Charged Total", _S + "Batterie geladen gesamt"),
    _energy("battery_charge_pv_today_kwh", _S + "Battery Charged from PV Today", _S + "Batterie aus PV geladen heute"),
    _energy("battery_charge_pv_total_kwh", _S + "Battery Charged from PV Total", _S + "Batterie aus PV geladen gesamt"),
    _energy("battery_discharge_today_kwh", _S + "Battery Discharged Today", _S + "Batterie entladen heute"),
    _energy("battery_discharge_total_kwh", _S + "Battery Discharged Total", _S + "Batterie entladen gesamt"),
    # House
    _power("load_power_w", _S + "Load Power", _S + "Hausverbrauch Leistung", "House load"),
    _power("load_power_avg_1m_w", _S + "Load Power Average 1 min", _S + "Hausverbrauch Leistung Mittel 1 min",
           "Average of the house load over 1 min"),
    _power("load_power_avg_5m_w", _S + "Load Power Average 5 min", _S + "Hausverbrauch Leistung Mittel 5 min",
           "Average of the house load over 5 min"),
    _energy("house_consumption_today_kwh", _S + "House Consumption Today", _S + "Hausverbrauch heute",
            "PV + import + discharge − export − charge (today)"),
    _energy("house_consumption_total_kwh", _S + "House Consumption Total", _S + "Hausverbrauch gesamt",
            "PV + import + discharge − export − charge (total)"),
    _pct("self_consumption_today_pct", _S + "Self-Consumption Today", _S + "Eigenverbrauchsquote heute",
         desc="Share of today's PV yield used in the house"),
    _pct("autarky_today_pct", _S + "Self-Sufficiency Today", _S + "Autarkie heute",
         desc="Share of today's consumption not taken from the grid"),
    # Grid
    _power("meter_power_w", _S + "Grid Power", _S + "Netz Leistung", "At the meter: + import, − export"),
    _power("grid_power_avg_1m_w", _S + "Grid Power Average 1 min", _S + "Netz Leistung Mittel 1 min",
           "+ import, − export, over 1 min"),
    _power("grid_power_avg_5m_w", _S + "Grid Power Average 5 min", _S + "Netz Leistung Mittel 5 min",
           "+ import, − export, over 5 min"),
    _power("grid_import_power_w", _S + "Grid Import Power", _S + "Netzbezug Leistung",
           "Power drawn from the grid (0 while exporting)"),
    _power("grid_export_power_w", _S + "Grid Export Power", _S + "Einspeisung Leistung",
           "Power fed into the grid (0 while importing)"),
    Entity("flow_importing", _S + "Grid Importing", _S + "Netzbezug aktiv", "binary", device_class="power",
           desc="Energy flow: power comes from the grid"),
    Entity("flow_exporting", _S + "Grid Exporting", _S + "Einspeisung aktiv", "binary", device_class="power",
           desc="Energy flow: power goes into the grid"),
    _power("meter_phase_a_w", _S + "Grid Power L1", _S + "Netz Leistung L1", "+ import, − export"),
    _power("meter_phase_b_w", _S + "Grid Power L2", _S + "Netz Leistung L2", "+ import, − export"),
    _power("meter_phase_c_w", _S + "Grid Power L3", _S + "Netz Leistung L3", "+ import, − export"),
    _volt("meter_phase_a_v", _S + "Grid Voltage L1", _S + "Netz Spannung L1"),
    _volt("meter_phase_b_v", _S + "Grid Voltage L2", _S + "Netz Spannung L2"),
    _volt("meter_phase_c_v", _S + "Grid Voltage L3", _S + "Netz Spannung L3"),
    _amp("meter_phase_a_a", _S + "Grid Current L1", _S + "Netz Strom L1"),
    _amp("meter_phase_b_a", _S + "Grid Current L2", _S + "Netz Strom L2"),
    _amp("meter_phase_c_a", _S + "Grid Current L3", _S + "Netz Strom L3"),
    Entity("grid_frequency_hz", _S + "Grid Frequency", _S + "Netzfrequenz", "number", "Hz", "frequency", "measurement"),
    _energy("import_today_kwh", _S + "Grid Import Today", _S + "Netzbezug heute"),
    _energy("import_total_kwh", _S + "Grid Import Total", _S + "Netzbezug gesamt"),
    _energy("export_today_kwh", _S + "Grid Export Today", _S + "Einspeisung heute"),
    _energy("export_total_kwh", _S + "Grid Export Total", _S + "Einspeisung gesamt"),
    # Energy flow, split onto the paths
    _power("flow_pv_to_load_w", _S + "Flow PV → House", _S + "Fluss PV → Haus",
           "Part of the PV power used in the house"),
    _power("flow_pv_to_battery_w", _S + "Flow PV → Battery", _S + "Fluss PV → Batterie",
           "Part of the PV power that charges the battery"),
    _power("flow_pv_to_grid_w", _S + "Flow PV → Grid", _S + "Fluss PV → Netz",
           "Part of the PV power fed into the grid"),
    _power("flow_battery_to_load_w", _S + "Flow Battery → House", _S + "Fluss Batterie → Haus",
           "Part of the discharge used in the house"),
    _power("flow_battery_to_grid_w", _S + "Flow Battery → Grid", _S + "Fluss Batterie → Netz",
           "Part of the discharge fed into the grid"),
    _power("flow_grid_to_load_w", _S + "Flow Grid → House", _S + "Fluss Netz → Haus",
           "Part of the grid import used in the house"),
    _power("flow_grid_to_battery_w", _S + "Flow Grid → Battery", _S + "Fluss Netz → Batterie",
           "Part of the grid import that charges the battery"),
    # Inverter
    Entity("running_state", _S + "Inverter State", _S + "Wechselrichter Zustand", "text",
           desc="Running state (Running, Standby, …)"),
    _power("active_power_w", _S + "Inverter Active Power", _S + "Wechselrichter Wirkleistung",
           "AC active power of the inverter"),
    Entity("reactive_power_var", _S + "Inverter Reactive Power", _S + "Wechselrichter Blindleistung", "number", "var",
           "reactive_power", "measurement"),
    Entity("power_factor", _S + "Inverter Power Factor", _S + "Wechselrichter Leistungsfaktor", "number", None,
           "power_factor", "measurement"),
    _volt("phase_a_v", _S + "Inverter Voltage L1", _S + "Wechselrichter Spannung L1"),
    _volt("phase_b_v", _S + "Inverter Voltage L2", _S + "Wechselrichter Spannung L2"),
    _volt("phase_c_v", _S + "Inverter Voltage L3", _S + "Wechselrichter Spannung L3"),
    _amp("phase_a_a", _S + "Inverter Current L1", _S + "Wechselrichter Strom L1"),
    _amp("phase_b_a", _S + "Inverter Current L2", _S + "Wechselrichter Strom L2"),
    _amp("phase_c_a", _S + "Inverter Current L3", _S + "Wechselrichter Strom L3"),
    Entity("inverter_temperature_c", _S + "Inverter Temperature", _S + "Wechselrichter Temperatur", "number", "°C",
           "temperature", "measurement"),
    _energy("output_today_kwh", _S + "Inverter Output Today", _S + "Erzeugung heute",
            "PV and battery discharge (today)"),
    _energy("output_total_kwh", _S + "Inverter Output Total", _S + "Erzeugung gesamt",
            "PV and battery discharge (total)"),
    Entity("clock_offset_s", _S + "Inverter Clock Offset", _S + "Wechselrichter Uhr Abweichung", "number", "s",
           "duration", "measurement", "Inverter clock minus local time"),
    # Backup output
    _power("backup_power_w", _S + "Backup Power", _S + "Notstrom Leistung", "Power at the backup output"),
    _power("backup_phase_a_w", _S + "Backup Power L1", _S + "Notstrom Leistung L1"),
    _power("backup_phase_b_w", _S + "Backup Power L2", _S + "Notstrom Leistung L2"),
    _power("backup_phase_c_w", _S + "Backup Power L3", _S + "Notstrom Leistung L3"),
    Entity("backup_mode_on", _S + "Backup Enabled", _S + "Notstrom aktiv", "binary",
           desc="Backup function switched on"),
    # Settings (shown only; this bridge never writes)
    Entity("ems_mode", _S + "EMS Mode", _S + "EMS-Modus", "text",
           desc="self_consumption, forced, external_ems, vpp, microgrid"),
    Entity("forced_cmd", _S + "Forced Command", _S + "Zwangsbetrieb", "text", desc="stop, charge or discharge"),
    _power("forced_power_w", _S + "Forced Power", _S + "Zwangsbetrieb Leistung",
           "Power for forced charge or discharge"),
    _pct("soc_min_pct", _S + "Min State of Charge", _S + "Ladestand Minimum",
         desc="Lowest state of charge (discharge limit)"),
    _pct("soc_max_pct", _S + "Max State of Charge", _S + "Ladestand Maximum", desc="Highest state of charge"),
    _pct("reserve_soc_pct", _S + "Backup Reserve", _S + "Notstrom Reserve", desc="Reserve for the backup output"),
    _power("max_charge_power_w", _S + "Max Charging Power", _S + "max. Ladeleistung"),
    _power("max_discharge_power_w", _S + "Max Discharging Power", _S + "max. Entladeleistung"),
    Entity("export_limit_on", _S + "Export Limit Enabled", _S + "Einspeisegrenze aktiv", "binary",
           desc="Export limit switched on"),
    _power("export_limit_w", _S + "Export Limit", _S + "Einspeisegrenze"),
    # Bridge
    Entity("bridge_connected", _S + "Bridge Connected", _S + "Anbindung", "binary", device_class="connectivity",
           desc="On while the fast values are fresh"),
    Entity("bridge_updated", _S + "Data Updated", _S + "Daten Zeitpunkt", "timestamp", device_class="timestamp",
           desc="Last successful read"),
    Entity("device_model", _S + "Inverter Model", _S + "Wechselrichter Modell", "text",
           desc="Model; serial number, firmware and ratings as attributes"),
]
SPECIAL = {"bridge_connected", "bridge_updated", "device_model"}  # not in data
DEVICE_ATTRS = ["serial", "model", "rated_w", "battery_inverter_w", "battery_capacity_kwh", "arm", "dsp", "firmware",
                "battery_firmware", "protocol", "host"]


def slugify(text: str) -> str:
    """How Home Assistant turns a name into an entity_id (python-slugify: ä -> a, ß -> ss, anything else _)."""
    text = text.replace("ß", "ss")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def entity_id(e: Entity, lang: str = "en") -> str:
    return ("binary_sensor." if e.kind == "binary" else "sensor.") + slugify(e.name(lang))


def unique_id(e: Entity, serial: str) -> str:
    return f"sungrow_{serial.lower()}_{e.key}"


def templates(e: Entity) -> tuple:
    """(value_template, availability) for an entity. Home Assistant renders availability strictly: an error in it
    made the entity available. So every availability first checks that value_json exists and is a mapping, and reads
    only with .get(...); Home Assistant renders value_template only while availability is true. Access always with
    [...] or .get, never with a dot (value_json.values would be the method of the dict)."""
    head = "value_json is defined and value_json is mapping"
    if e.key == "bridge_connected":
        return "{{ value_json['ok'] }}", f"{{{{ {head} and value_json.get('ok') is boolean }}}}"
    if e.key == "bridge_updated":
        return "{{ value_json['updated'] }}", f"{{{{ {head} and value_json.get('updated') is string }}}}"
    if e.key == "device_model":
        return ("{{ value_json['device']['model'] }}",
                f"{{{{ {head} and value_json.get('device') is mapping and "
                f"value_json['device'].get('model') is string }}}}")
    test = {"number": "number", "text": "string", "binary": "boolean"}[e.kind]
    return (f"{{{{ value_json['data']['{e.key}'] }}}}",
            f"{{{{ {head} and value_json.get('ok') is sameas true and value_json.get('data') is mapping and "
            f"value_json['data'].get('{e.key}') is {test} }}}}")


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)  # JSON text is valid YAML in double quotes


URL = re.compile(r"https?://[A-Za-z0-9.:\[\]-]+(/[A-Za-z0-9._/-]*)?")


def ha_yaml(url: str, serial: str, lang: str = "en", scan_interval: int = 10) -> str:
    """REST configuration for Home Assistant (one entry of the list under rest:)."""
    lines = [
        f"# Generated by {NAME} {VERSION}. Do not edit by hand; generate it again after an update.",
        "# One entry of the list under rest: (one request for all entities). A value that is not fresh is null,",
        "# and the entity is then unavailable.",
        f"- resource: {_q(url)}",
        "  method: GET",
        f"  scan_interval: {scan_interval}",
        "  timeout: 8",
    ]
    for kind, title in (("sensor", "sensor"), ("binary", "binary_sensor")):
        items = [e for e in CATALOG if (e.kind == "binary") == (kind == "binary")]
        lines.append(f"  {title}:")
        for e in items:
            value, avail = templates(e)
            lines += [f"    - name: {_q(e.name(lang))}", f"      unique_id: {_q(unique_id(e, serial))}",
                      f"      value_template: {_q(value)}", f"      availability: {_q(avail)}"]
            if e.device_class:
                lines.append(f"      device_class: {e.device_class}")
            if e.state_class:
                lines.append(f"      state_class: {e.state_class}")
            if e.unit:
                lines.append(f"      unit_of_measurement: {_q(e.unit)}")
            if e.key == "device_model":
                lines.append('      json_attributes_path: "$.device"')
                lines.append("      json_attributes:")
                lines += [f"        - {a}" for a in DEVICE_ATTRS]
    return "\n".join(lines) + "\n"


def describe(e: Entity) -> str:
    return e.desc or (REGISTERS[e.key].desc if e.key in REGISTERS else "")


def catalog_rows(serial, lang: str = "en") -> list:
    return [{"key": e.key, "name": e.name(lang), "entity_id": entity_id(e, lang),
             "unique_id": unique_id(e, serial) if serial else None, "kind": e.kind, "unit": e.unit,
             "device_class": e.device_class, "state_class": e.state_class, "group": KEY_GROUP.get(e.key, "fast"),
             "desc": describe(e)} for e in CATALOG]


def entities_markdown() -> str:
    """Table of all entities in both languages (docs/entities.md)."""
    out = ["<!-- Generated by `python3 sungrow_bridge.py catalog --format md`; do not edit by hand. -->",
           "# Entities", "",
           "The bridge reads the `fast` group every `BRIDGE_FAST_S` seconds (default 10), the `slow` group every "
           "`BRIDGE_SLOW_S` seconds (default 60) and the `static` group every `BRIDGE_STATIC_S` seconds (default "
           "3600). The entity ids follow the names; `BRIDGE_LANG=de` gives the German names. The unique_id is "
           "`sungrow_<serial number in lower case>_<key>` in both languages.", "",
           "| Key | entity_id (en) | entity_id (de) | Unit | Group | Meaning |", "|---|---|---|---|---|---|"]
    for e in CATALOG:
        out.append(f"| `{e.key}` | `{entity_id(e, 'en')}` | `{entity_id(e, 'de')}` | {e.unit or ''} | "
                   f"{KEY_GROUP.get(e.key, 'fast')} | {describe(e)} |")
    return "\n".join(out) + "\n"


# ---------- HTTP ----------
HOST_HEADER = re.compile(r"(?:[A-Za-z0-9-]{1,63}\.)*[A-Za-z0-9-]{1,63}(?::[0-9]{1,5})?"
                         r"|\[[0-9A-Fa-f:.]{2,45}\](?::[0-9]{1,5})?")


def make_handler(bridge: Bridge, allow_nets: list):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = NAME
        sys_version = ""
        timeout = 10
        denied: ClassVar[dict] = {}

        def _allowed(self) -> bool:
            try:
                ip = ipaddress.ip_address(self.client_address[0].split("%", 1)[0])
            except ValueError:
                return False
            if ip.version == 6 and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            return ip.is_loopback or any(ip in net for net in allow_nets if net.version == ip.version)

        def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, value) -> None:
            self._send(code, json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))

        def _lang(self, query: dict):
            lang = query.get("lang", [bridge.s["lang"]])[0]
            return lang if lang in LANGS else None

        def _ha_yaml(self, query: dict) -> None:
            lang = self._lang(query)
            if lang is None:
                return self._json(400, {"error": "lang must be en or de"})
            url = query.get("url", [None])[0]
            if url is None:
                host = self.headers.get("Host") or ""
                if not HOST_HEADER.fullmatch(host):
                    return self._json(400, {"error": "no usable Host header; add ?url=http://<address>:<port>"
                                                     "/api/v1/values"})
                url = f"http://{host}/api/v1/values"
            if not URL.fullmatch(url):
                return self._json(400, {"error": "url must look like http://<address>:<port>/api/v1/values"})
            serial = bridge.inv.serial
            if serial is None:
                return self._json(503, {"error": "serial number not known yet; try again after the first read"})
            text = ha_yaml(url, serial, lang, bridge.interval["fast"])
            return self._send(200, text.encode("utf-8"), "text/plain; charset=utf-8")

        def do_GET(self):
            if not self._allowed():
                ip = self.client_address[0]
                now = time.monotonic()
                if now - Handler.denied.get(ip, -1e9) >= 3600:
                    if len(Handler.denied) > 1000:
                        Handler.denied.clear()
                    Handler.denied[ip] = now
                    say(f"Request from {ip} refused (not in BRIDGE_ALLOW)")
                return self._json(403, {"error": "forbidden"})
            path, _, raw_query = self.path.partition("?")
            try:
                query = urllib.parse.parse_qs(raw_query, max_num_fields=10)
                if path == "/api/v1/values":
                    return self._json(200, bridge.payload())
                if path == "/api/v1/status":
                    return self._json(200, bridge.status())
                if path == "/api/v1/catalog":
                    lang = self._lang(query)
                    if lang is None:
                        return self._json(400, {"error": "lang must be en or de"})
                    return self._json(200, catalog_rows(bridge.inv.serial, lang))
                if path == "/api/v1/homeassistant.yaml":
                    return self._ha_yaml(query)
                if path == "/healthz":
                    ok = bridge.ok()
                    return self._send(200 if ok else 503, b"ok\n" if ok else b"stale\n", "text/plain; charset=utf-8")
            except ValueError:
                return self._json(400, {"error": "bad request"})
            except Exception as e:  # an error in one answer must not end the service
                say(f"Error at {path}: {type(e).__name__}: {e}")
                return self._json(500, {"error": "internal"})
            return self._json(404, {"error": "not found"})

        do_HEAD = do_GET

        def _not_allowed(self):
            self._json(405, {"error": "method not allowed"})

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed

        def log_message(self, fmt, *args):  # no access log (Home Assistant asks every 10 s)
            return

    return Handler


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, address, handler):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, handler)


# ---------- Service ----------
def inverter_from_settings(s: dict) -> BridgeInverter:
    return BridgeInverter(s["host"], s["port"], s["unit"], s["serial"], s["timeout_s"])


def poll(bridge: Bridge, stop: threading.Event) -> None:
    """Reading interval: every fast_s seconds; a cycle that takes too long postpones the next one."""
    step = bridge.interval["fast"]
    next_t = time.monotonic()
    while not stop.is_set():
        try:
            bridge.cycle()
        except Exception:  # an error in the code: log it and keep reading (no crash loop)
            bridge.crashes += 1
            bridge._log_limited("crash", "Unexpected error while reading: "
                                + traceback.format_exc(limit=6).replace("\n", " | "), every_s=600)
        next_t += step
        delay = next_t - time.monotonic()
        if delay < 0:
            next_t, delay = time.monotonic(), 0
        stop.wait(delay)


def serve(settings: dict) -> int:
    global _LOG_CLOCK
    clock = _LOG_CLOCK = Clock(settings["tz"])
    inverter = inverter_from_settings(settings)
    persist = True
    try:
        os.makedirs(settings["state_dir"], exist_ok=True)
        if not os.access(settings["state_dir"], os.W_OK):
            raise PermissionError("not writable")
    except OSError as e:
        say(f"State directory {settings['state_dir']} not usable ({type(e).__name__}: {e}); the counter guards start "
            "empty after every restart")
        persist = False
    bridge = Bridge(settings, inverter, clock, persist=persist)
    minutes = round(clock.local(clock.time()).utcoffset().total_seconds() / 60)
    offset = f"{'+' if minutes >= 0 else '-'}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"
    serial = inverter.serial or "(learned at the first connection)"
    say(f"{NAME} {VERSION}: inverter {inverter.host}:{inverter.port} unit {inverter.unit} serial {serial}; intervals "
        f"{settings['fast_s']}/{settings['slow_s']}/{settings['static_s']} s; HTTP {settings['listen']}; allowed "
        f"{settings['allow']}; time zone {settings['tz']} (UTC{offset}); language {settings['lang']}"
        + (f"; {clock.zone_note}" if clock.zone_note else ""))
    try:
        httpd = Server((settings["listen_host"], settings["listen_port"]), make_handler(bridge, settings["allow_nets"]))
    except OSError as e:
        say(f"HTTP server cannot listen on {settings['listen']}: {e}")
        return 1
    stop = threading.Event()
    poller = threading.Thread(target=poll, args=(bridge, stop), name="poller", daemon=True)

    def on_signal(signum, _frame):
        say(f"Signal {signum}: stopping")
        stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    poller.start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        stop.set()
        poller.join(timeout=3 * settings["timeout_s"] + 5)  # a cycle in progress may wait for three timeouts
        bridge.save_state(force=True)
        httpd.server_close()
        say("stopped")
    return 0


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy: all of it is local


def healthcheck(settings: dict) -> int:
    host = settings["listen_host"]
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    url = f"http://{f'[{host}]' if ':' in host else host}:{settings['listen_port']}/healthz"
    try:
        with _opener().open(url, timeout=5) as r:
            return 0 if r.status == 200 else 1
    except Exception:
        return 1


def serial_from_bridge(url: str) -> str:
    """Serial number from a running bridge (its /api/v1/values)."""
    with _opener().open(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=8) as r:
        payload = json.loads(r.read(1_000_000))
    serial = (payload.get("device") or {}).get("serial") if isinstance(payload, dict) else None
    if not isinstance(serial, str) or not sungrow_modbus.SERIAL.fullmatch(serial):
        raise ValueError("the answer carries no serial number yet")
    return serial


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--version"]:
        argv = ["version"]
    elif argv[:1] == ["--ha-yaml"]:  # form of version 1.0.0
        argv = ["ha-yaml", "--url", *argv[1:2]] if len(argv) > 1 else ["ha-yaml"]
    parser = argparse.ArgumentParser(prog=NAME, description="Local, read-only bridge from a Sungrow SH-RT hybrid "
                                     "inverter (Modbus TCP) to Home Assistant (HTTP, JSON). Settings come from the "
                                     "environment; see README.md.")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the service (default)")
    sub.add_parser("once", help="read everything once and print the values and the status as JSON")
    p = sub.add_parser("ha-yaml", help="print the REST configuration for Home Assistant")
    p.add_argument("--url", required=True, help="address under which Home Assistant reaches /api/v1/values")
    p.add_argument("--serial", help="serial number (default: SUNGROW_SERIAL, else asked from the running bridge)")
    p.add_argument("--lang", choices=LANGS, help="language of the entity names (default: BRIDGE_LANG or en)")
    p = sub.add_parser("catalog", help="print all entities")
    p.add_argument("--lang", choices=LANGS, help="language of the names (default: BRIDGE_LANG or en)")
    p.add_argument("--format", choices=("json", "md"), default="json", help="md: the table in docs/entities.md")
    sub.add_parser("healthcheck", help="exit code 0 while the fast values are fresh")
    sub.add_parser("version", help="print the version")
    args = parser.parse_args(argv)
    command = args.command or "serve"
    if command == "version":
        print(f"{NAME} {VERSION}")
        return 0
    settings = settings_from_env(os.environ, need_host=command in ("serve", "once"))
    if command == "healthcheck":
        return healthcheck(settings)
    if command == "catalog":
        if args.format == "md":
            sys.stdout.write(entities_markdown())
        else:
            print(json.dumps(catalog_rows(settings["serial"], args.lang or settings["lang"]), ensure_ascii=False,
                             indent=1))
        return 0
    if command == "ha-yaml":
        if not URL.fullmatch(args.url):
            print("--url: an address like http://192.0.2.10:8080/api/v1/values", file=sys.stderr)
            return 2
        serial = (args.serial or "").strip().upper() or settings["serial"]
        if serial is None:
            try:
                serial = serial_from_bridge(args.url)
            except Exception as e:
                print(f"No serial number: pass --serial or set SUNGROW_SERIAL (asking {args.url} failed: {e})",
                      file=sys.stderr)
                return 1
        if not sungrow_modbus.SERIAL.fullmatch(serial):
            print("--serial: 6 to 20 letters and digits", file=sys.stderr)
            return 2
        sys.stdout.write(ha_yaml(args.url, serial, args.lang or settings["lang"], settings["fast_s"]))
        return 0
    if command == "once":
        clock = Clock(settings["tz"])
        bridge = Bridge(settings, inverter_from_settings(settings), clock, persist=False)
        ok = bridge.cycle()
        out = bridge.payload()
        out["status"] = bridge.status()
        print(json.dumps(out, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if ok else 1
    return serve(settings)


if __name__ == "__main__":
    sys.exit(main())
