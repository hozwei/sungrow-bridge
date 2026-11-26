#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
# SPDX-License-Identifier: MIT
"""Tests of sungrow_bridge.py without a real inverter.

A stand-in inverter (tests/fake_inverter.py, Modbus TCP on 127.0.0.1, made-up values) answers the requests and counts
them; it accepts writes, so an attempt to write would show. A clock that the tests set checks intervals, freshness
and midnight. No test reaches a real inverter or Home Assistant.

Run from the repository root:  python3 -I -B tests/test_bridge.py [-v]
(or python3 -m unittest discover -s tests). PyYAML is optional; without it the YAML tests are skipped.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import sungrow_bridge as sb  # noqa: E402
from fake_inverter import SAMPLE, SERIAL, FakeInverter  # noqa: E402
from sungrow_modbus import REGISTERS, ModbusError  # noqa: E402

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

TZ = "Europe/Berlin"
ZONE = sb.Clock(TZ).zone
# The entity ids of version 1.0.0 with BRIDGE_LANG=de. Installations use them; they must never change.
V1_GERMAN_IDS = [
    'sensor.sungrow_pv_leistung', 'sensor.sungrow_pv_leistung_mittel_1_min',
    'sensor.sungrow_pv_leistung_mittel_5_min', 'sensor.sungrow_pv_mppt1_leistung',
    'sensor.sungrow_pv_mppt1_spannung', 'sensor.sungrow_pv_mppt1_strom', 'sensor.sungrow_pv_mppt2_leistung',
    'sensor.sungrow_pv_mppt2_spannung', 'sensor.sungrow_pv_mppt2_strom', 'sensor.sungrow_pv_ertrag_heute',
    'sensor.sungrow_pv_ertrag_gesamt', 'sensor.sungrow_pv_direkt_verbraucht_heute',
    'sensor.sungrow_pv_direkt_verbraucht_gesamt', 'sensor.sungrow_pv_eingespeist_heute',
    'sensor.sungrow_pv_eingespeist_gesamt', 'binary_sensor.sungrow_pv_erzeugt', 'sensor.sungrow_batterie_ladestand',
    'sensor.sungrow_batterie_leistung', 'sensor.sungrow_batterie_leistung_mittel_1_min',
    'sensor.sungrow_batterie_leistung_mittel_5_min', 'sensor.sungrow_batterie_ladeleistung',
    'sensor.sungrow_batterie_entladeleistung', 'sensor.sungrow_batterie_zustand',
    'binary_sensor.sungrow_batterie_ladt', 'binary_sensor.sungrow_batterie_entladt',
    'sensor.sungrow_batterie_spannung', 'sensor.sungrow_batterie_strom', 'sensor.sungrow_batterie_temperatur',
    'sensor.sungrow_batterie_gesundheit', 'sensor.sungrow_batterie_kapazitat',
    'sensor.sungrow_batterie_max_ladestrom', 'sensor.sungrow_batterie_max_entladestrom',
    'sensor.sungrow_batterie_geladen_heute', 'sensor.sungrow_batterie_geladen_gesamt',
    'sensor.sungrow_batterie_aus_pv_geladen_heute', 'sensor.sungrow_batterie_aus_pv_geladen_gesamt',
    'sensor.sungrow_batterie_entladen_heute', 'sensor.sungrow_batterie_entladen_gesamt',
    'sensor.sungrow_hausverbrauch_leistung', 'sensor.sungrow_hausverbrauch_leistung_mittel_1_min',
    'sensor.sungrow_hausverbrauch_leistung_mittel_5_min', 'sensor.sungrow_hausverbrauch_heute',
    'sensor.sungrow_hausverbrauch_gesamt', 'sensor.sungrow_eigenverbrauchsquote_heute',
    'sensor.sungrow_autarkie_heute', 'sensor.sungrow_netz_leistung', 'sensor.sungrow_netz_leistung_mittel_1_min',
    'sensor.sungrow_netz_leistung_mittel_5_min', 'sensor.sungrow_netzbezug_leistung',
    'sensor.sungrow_einspeisung_leistung', 'binary_sensor.sungrow_netzbezug_aktiv',
    'binary_sensor.sungrow_einspeisung_aktiv', 'sensor.sungrow_netz_leistung_l1', 'sensor.sungrow_netz_leistung_l2',
    'sensor.sungrow_netz_leistung_l3', 'sensor.sungrow_netz_spannung_l1', 'sensor.sungrow_netz_spannung_l2',
    'sensor.sungrow_netz_spannung_l3', 'sensor.sungrow_netz_strom_l1', 'sensor.sungrow_netz_strom_l2',
    'sensor.sungrow_netz_strom_l3', 'sensor.sungrow_netzfrequenz', 'sensor.sungrow_netzbezug_heute',
    'sensor.sungrow_netzbezug_gesamt', 'sensor.sungrow_einspeisung_heute', 'sensor.sungrow_einspeisung_gesamt',
    'sensor.sungrow_fluss_pv_haus', 'sensor.sungrow_fluss_pv_batterie', 'sensor.sungrow_fluss_pv_netz',
    'sensor.sungrow_fluss_batterie_haus', 'sensor.sungrow_fluss_batterie_netz', 'sensor.sungrow_fluss_netz_haus',
    'sensor.sungrow_fluss_netz_batterie', 'sensor.sungrow_wechselrichter_zustand',
    'sensor.sungrow_wechselrichter_wirkleistung', 'sensor.sungrow_wechselrichter_blindleistung',
    'sensor.sungrow_wechselrichter_leistungsfaktor', 'sensor.sungrow_wechselrichter_spannung_l1',
    'sensor.sungrow_wechselrichter_spannung_l2', 'sensor.sungrow_wechselrichter_spannung_l3',
    'sensor.sungrow_wechselrichter_strom_l1', 'sensor.sungrow_wechselrichter_strom_l2',
    'sensor.sungrow_wechselrichter_strom_l3', 'sensor.sungrow_wechselrichter_temperatur',
    'sensor.sungrow_erzeugung_heute', 'sensor.sungrow_erzeugung_gesamt',
    'sensor.sungrow_wechselrichter_uhr_abweichung', 'sensor.sungrow_notstrom_leistung',
    'sensor.sungrow_notstrom_leistung_l1', 'sensor.sungrow_notstrom_leistung_l2',
    'sensor.sungrow_notstrom_leistung_l3', 'binary_sensor.sungrow_notstrom_aktiv', 'sensor.sungrow_ems_modus',
    'sensor.sungrow_zwangsbetrieb', 'sensor.sungrow_zwangsbetrieb_leistung', 'sensor.sungrow_ladestand_minimum',
    'sensor.sungrow_ladestand_maximum', 'sensor.sungrow_notstrom_reserve', 'sensor.sungrow_max_ladeleistung',
    'sensor.sungrow_max_entladeleistung', 'binary_sensor.sungrow_einspeisegrenze_aktiv',
    'sensor.sungrow_einspeisegrenze', 'binary_sensor.sungrow_anbindung', 'sensor.sungrow_daten_zeitpunkt',
    'sensor.sungrow_wechselrichter_modell',
]
# The German names of version 1.0.0: Home Assistant shows them as the default names; they must not change either.
V1_GERMAN_NAMES = [
    'Sungrow PV Leistung', 'Sungrow PV Leistung Mittel 1 min', 'Sungrow PV Leistung Mittel 5 min',
    'Sungrow PV MPPT1 Leistung', 'Sungrow PV MPPT1 Spannung', 'Sungrow PV MPPT1 Strom', 'Sungrow PV MPPT2 Leistung',
    'Sungrow PV MPPT2 Spannung', 'Sungrow PV MPPT2 Strom', 'Sungrow PV Ertrag heute', 'Sungrow PV Ertrag gesamt',
    'Sungrow PV direkt verbraucht heute', 'Sungrow PV direkt verbraucht gesamt', 'Sungrow PV eingespeist heute',
    'Sungrow PV eingespeist gesamt', 'Sungrow PV erzeugt', 'Sungrow Batterie Ladestand', 'Sungrow Batterie Leistung',
    'Sungrow Batterie Leistung Mittel 1 min', 'Sungrow Batterie Leistung Mittel 5 min',
    'Sungrow Batterie Ladeleistung', 'Sungrow Batterie Entladeleistung', 'Sungrow Batterie Zustand',
    'Sungrow Batterie lädt', 'Sungrow Batterie entlädt', 'Sungrow Batterie Spannung', 'Sungrow Batterie Strom',
    'Sungrow Batterie Temperatur', 'Sungrow Batterie Gesundheit', 'Sungrow Batterie Kapazität',
    'Sungrow Batterie max. Ladestrom', 'Sungrow Batterie max. Entladestrom', 'Sungrow Batterie geladen heute',
    'Sungrow Batterie geladen gesamt', 'Sungrow Batterie aus PV geladen heute',
    'Sungrow Batterie aus PV geladen gesamt', 'Sungrow Batterie entladen heute', 'Sungrow Batterie entladen gesamt',
    'Sungrow Hausverbrauch Leistung', 'Sungrow Hausverbrauch Leistung Mittel 1 min',
    'Sungrow Hausverbrauch Leistung Mittel 5 min', 'Sungrow Hausverbrauch heute', 'Sungrow Hausverbrauch gesamt',
    'Sungrow Eigenverbrauchsquote heute', 'Sungrow Autarkie heute', 'Sungrow Netz Leistung',
    'Sungrow Netz Leistung Mittel 1 min', 'Sungrow Netz Leistung Mittel 5 min', 'Sungrow Netzbezug Leistung',
    'Sungrow Einspeisung Leistung', 'Sungrow Netzbezug aktiv', 'Sungrow Einspeisung aktiv',
    'Sungrow Netz Leistung L1', 'Sungrow Netz Leistung L2', 'Sungrow Netz Leistung L3', 'Sungrow Netz Spannung L1',
    'Sungrow Netz Spannung L2', 'Sungrow Netz Spannung L3', 'Sungrow Netz Strom L1', 'Sungrow Netz Strom L2',
    'Sungrow Netz Strom L3', 'Sungrow Netzfrequenz', 'Sungrow Netzbezug heute', 'Sungrow Netzbezug gesamt',
    'Sungrow Einspeisung heute', 'Sungrow Einspeisung gesamt', 'Sungrow Fluss PV → Haus',
    'Sungrow Fluss PV → Batterie', 'Sungrow Fluss PV → Netz', 'Sungrow Fluss Batterie → Haus',
    'Sungrow Fluss Batterie → Netz', 'Sungrow Fluss Netz → Haus', 'Sungrow Fluss Netz → Batterie',
    'Sungrow Wechselrichter Zustand', 'Sungrow Wechselrichter Wirkleistung', 'Sungrow Wechselrichter Blindleistung',
    'Sungrow Wechselrichter Leistungsfaktor', 'Sungrow Wechselrichter Spannung L1',
    'Sungrow Wechselrichter Spannung L2', 'Sungrow Wechselrichter Spannung L3', 'Sungrow Wechselrichter Strom L1',
    'Sungrow Wechselrichter Strom L2', 'Sungrow Wechselrichter Strom L3', 'Sungrow Wechselrichter Temperatur',
    'Sungrow Erzeugung heute', 'Sungrow Erzeugung gesamt', 'Sungrow Wechselrichter Uhr Abweichung',
    'Sungrow Notstrom Leistung', 'Sungrow Notstrom Leistung L1', 'Sungrow Notstrom Leistung L2',
    'Sungrow Notstrom Leistung L3', 'Sungrow Notstrom aktiv', 'Sungrow EMS-Modus', 'Sungrow Zwangsbetrieb',
    'Sungrow Zwangsbetrieb Leistung', 'Sungrow Ladestand Minimum', 'Sungrow Ladestand Maximum',
    'Sungrow Notstrom Reserve', 'Sungrow max. Ladeleistung', 'Sungrow max. Entladeleistung',
    'Sungrow Einspeisegrenze aktiv', 'Sungrow Einspeisegrenze', 'Sungrow Anbindung', 'Sungrow Daten Zeitpunkt',
    'Sungrow Wechselrichter Modell',
]
HOUSE_TOTAL = round(21456.7 + 11234.5 + 5876.5 - 7890.1 - 6543.2, 1)  # PV + import + discharge - export - charge


class FakeClock(sb.Clock):
    def __init__(self, t: float):
        super().__init__(TZ)
        self.t = t

    def time(self) -> float:
        return self.t

    def mono(self) -> float:
        return self.t


def local_ts(text: str) -> float:
    """Local time (Europe/Berlin) -> timestamp."""
    return dt.datetime.fromisoformat(text).replace(tzinfo=ZONE).timestamp()


TMP = tempfile.TemporaryDirectory(prefix="sgb-test-")


def tearDownModule():
    TMP.cleanup()


def settings(**extra) -> dict:
    env = {"BRIDGE_STATE_DIR": tempfile.mkdtemp(dir=TMP.name), "SUNGROW_TIMEOUT_S": "1", "TZ": TZ,
           "SUNGROW_SERIAL": SERIAL}
    env.update(extra)
    return sb.settings_from_env(env)


def make(fake: FakeInverter, t: float, persist=False, **extra):
    s = settings(SUNGROW_PORT=str(fake.port), SUNGROW_HOST="127.0.0.1", **extra)
    clock = FakeClock(t)
    bridge = sb.Bridge(s, sb.inverter_from_settings(s), clock, persist=persist)
    return bridge, clock


T0 = local_ts(SAMPLE["clock"])  # the stand-in's clock matches the bridge's clock


class Groups(unittest.TestCase):
    def test_every_register_in_exactly_one_group(self):
        seen = [k for keys in sb.GROUPS.values() for k in keys]
        self.assertEqual(sorted(seen), sorted(REGISTERS))
        self.assertEqual(len(seen), len(set(seen)))

    def test_counters_cover_every_energy_register(self):
        kwh = {k for k in REGISTERS if REGISTERS[k].unit == "kWh" and k != "battery_capacity_kwh"}
        self.assertTrue(kwh <= set(sb.COUNTERS))
        for k in kwh:
            self.assertEqual(sb.COUNTERS[k], "daily" if "_today_" in k else "total", k)

    def test_catalog_consistent(self):
        keys = [e.key for e in sb.CATALOG]
        self.assertEqual(len(keys), len(set(keys)), "key twice")
        for lang in sb.LANGS:
            names = [e.name(lang) for e in sb.CATALOG]
            self.assertEqual(len(names), len(set(names)), f"name twice ({lang})")
            ids = [sb.entity_id(e, lang) for e in sb.CATALOG]
            self.assertEqual(len(ids), len(set(ids)), f"entity_id twice ({lang})")
        for e in sb.CATALOG:
            if e.key not in sb.SPECIAL:
                self.assertIn(e.key, sb.KEY_GROUP, e.key)
            for lang in sb.LANGS:
                self.assertTrue(e.name(lang).startswith("Sungrow "), e.name(lang))
            self.assertTrue(sb.describe(e), f"{e.key} has no description")
            if e.device_class == "power" and e.kind == "number":
                self.assertEqual((e.unit, e.state_class), ("W", "measurement"), e.key)
            if e.device_class == "energy":
                self.assertEqual((e.unit, e.state_class), ("kWh", "total_increasing"), e.key)
                self.assertIn(e.key, sb.COUNTERS, e.key)
            if e.kind in ("text", "binary", "timestamp"):
                self.assertIsNone(e.state_class, e.key)
                self.assertIsNone(e.unit, e.key)

    def test_german_entity_ids_are_those_of_version_1(self):
        self.assertEqual([sb.entity_id(e, "de") for e in sb.CATALOG], V1_GERMAN_IDS)
        self.assertEqual([e.name("de") for e in sb.CATALOG], V1_GERMAN_NAMES)

    def test_english_entity_ids(self):
        ids = {e.key: sb.entity_id(e, "en") for e in sb.CATALOG}
        self.assertEqual(ids["dc_power_w"], "sensor.sungrow_pv_power")
        self.assertEqual(ids["battery_soc_pct"], "sensor.sungrow_battery_state_of_charge")
        self.assertEqual(ids["flow_pv_to_load_w"], "sensor.sungrow_flow_pv_house")
        self.assertEqual(ids["bridge_connected"], "binary_sensor.sungrow_bridge_connected")
        self.assertEqual(ids["import_total_kwh"], "sensor.sungrow_grid_import_total")
        self.assertTrue(all(sb.slugify(e.name("en")).isascii() for e in sb.CATALOG))

    def test_slugify_like_home_assistant(self):
        self.assertEqual(sb.slugify("Sungrow Batterie lädt"), "sungrow_batterie_ladt")
        self.assertEqual(sb.slugify("Sungrow max. Ladeleistung"), "sungrow_max_ladeleistung")
        self.assertEqual(sb.slugify("Sungrow EMS-Modus"), "sungrow_ems_modus")
        self.assertEqual(sb.slugify("Sungrow Batterie Kapazität"), "sungrow_batterie_kapazitat")
        self.assertEqual(sb.slugify("Straße Ölstand"), "strasse_olstand")
        self.assertEqual(sb.slugify("Sungrow Flow PV → Battery"), "sungrow_flow_pv_battery")

    def test_docs_entities_current(self):
        with open(os.path.join(ROOT, "docs", "entities.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), sb.entities_markdown(),
                             "regenerate: python3 sungrow_bridge.py catalog --format md > docs/entities.md")


class Cycle(unittest.TestCase):
    def setUp(self):
        self.fake = FakeInverter()

    def tearDown(self):
        self.fake.close()

    def test_reads_everything_and_derives(self):
        bridge, clock = make(self.fake, T0)
        self.assertTrue(bridge.cycle())
        p = bridge.payload()
        d = p["data"]
        self.assertTrue(p["ok"])
        for key, value in SAMPLE.items():
            self.assertEqual(d[key], value, key)
        self.assertEqual(p["device"]["serial"], SERIAL)
        self.assertEqual(p["device"]["model"], "SH10RT-V112")
        self.assertEqual(p["device"]["host"], f"127.0.0.1:{self.fake.port}")
        self.assertEqual((d["grid_import_power_w"], d["grid_export_power_w"]), (1410, 0))
        self.assertEqual((d["battery_net_power_w"], d["battery_state"]), (0, "idle"))
        self.assertEqual(d["flow_importing"], True)
        self.assertEqual(d["flow_pv"], False)
        self.assertAlmostEqual(d["house_consumption_today_kwh"], 8.8)  # 0 + 9.4 + 0 - 0 - 0.6
        self.assertAlmostEqual(d["house_consumption_total_kwh"], HOUSE_TOTAL)
        self.assertEqual(d["autarky_today_pct"], 0.0)
        self.assertIsNone(d["self_consumption_today_pct"])  # no PV today
        self.assertEqual(d["mppt1_power_w"], 62)
        self.assertEqual(d["export_limit_on"], True)
        self.assertEqual(d["backup_mode_on"], True)
        self.assertEqual(d["clock_offset_s"], 0)
        clock.t += 30  # the clock is read once a minute: the offset stays 0 although the reading is 30 s old
        bridge.cycle()
        self.assertEqual(bridge.payload()["data"]["clock_offset_s"], 0)
        for key in sb.KEY_GROUP:
            self.assertIn(key, d)
        json.dumps(p, allow_nan=False)

    def test_battery_direction_from_flow(self):
        bridge, clock = make(self.fake, T0)
        for flow, power, net, state in ((["battery_charging", "pv"], 2500, 2500, "charging"),
                                        (["battery_discharging", "load"], 1800, -1800, "discharging"),
                                        (["battery_discharging"], -900, -900, "discharging"),
                                        (["battery_charging"], -700, 700, "charging"),
                                        (["load"], 15, 0, "idle")):
            self.fake.set({"power_flow": flow, "battery_power_w": power})
            clock.t += 10
            self.assertTrue(bridge.cycle())
            d = bridge.payload()["data"]
            self.assertEqual((d["battery_net_power_w"], d["battery_state"]), (net, state), flow)
            self.assertEqual(d["battery_charge_power_w"], max(net, 0))
            self.assertEqual(d["battery_discharge_power_w"], max(-net, 0))

    def test_export_split_and_ratios(self):
        self.fake.set({"meter_power_w": -3200, "power_flow": ["pv", "exporting", "load"], "pv_today_kwh": 10.0,
                       "pv_export_today_kwh": 4.0, "export_today_kwh": 4.0, "import_today_kwh": 1.0,
                       "battery_charge_today_kwh": 2.0, "battery_discharge_today_kwh": 1.0})
        bridge, clock = make(self.fake, T0)
        self.assertTrue(bridge.cycle())
        d = bridge.payload()["data"]
        self.assertEqual((d["grid_import_power_w"], d["grid_export_power_w"]), (0, 3200))
        self.assertEqual(d["flow_exporting"], True)
        self.assertAlmostEqual(d["house_consumption_today_kwh"], 6.0)  # 10 + 1 + 1 - 4 - 2
        self.assertAlmostEqual(d["self_consumption_today_pct"], 60.0)
        self.assertAlmostEqual(d["autarky_today_pct"], round((1 - 1 / 6) * 100, 1))

    def test_never_writes(self):
        bridge, clock = make(self.fake, T0)
        for _ in range(3):
            bridge.cycle()
            clock.t += 61
        self.assertEqual(self.fake.writes(), [])
        self.assertLessEqual(self.fake.function_codes(), {3, 4})
        self.assertFalse(hasattr(bridge.inv, "change"))
        with bridge.inv.session() as s:
            self.assertFalse(any(name.startswith("write") for name in dir(s)))
            with self.assertRaises(ModbusError):
                s._request(struct.pack(">BHH", 6, 13057, 990))
        self.assertEqual(self.fake.writes(), [])

    def test_wrong_serial_gives_no_data(self):
        self.fake.set({"serial": "B99X00Z0000"})
        bridge, clock = make(self.fake, T0)
        self.assertFalse(bridge.cycle())
        p = bridge.payload()
        self.assertFalse(p["ok"])
        self.assertTrue(all(v is None for v in p["data"].values()))
        self.assertIn("is not the inverter", bridge.status()["last_error"]["text"])
        self.assertNotIn("learned automatically", bridge.status()["last_error"]["text"])

    def test_serial_learned_on_first_use(self):
        bridge, clock = make(self.fake, T0, SUNGROW_SERIAL="")
        self.assertIsNone(bridge.inv.serial)
        self.assertTrue(bridge.cycle())
        st = bridge.status()["inverter"]
        self.assertEqual((st["serial"], st["serial_source"]), (SERIAL, "learned"))
        self.fake.set({"serial": "B99X00Z0000"})  # another device at the same address
        clock.t += 10
        self.assertFalse(bridge.cycle())
        text = bridge.status()["last_error"]["text"]
        self.assertIn("is not the inverter", text)
        self.assertIn("learned automatically", text)
        clock.t += 40
        self.assertFalse(bridge.payload()["ok"])

    def test_fresh_and_stale(self):
        bridge, clock = make(self.fake, T0)
        self.assertTrue(bridge.cycle())
        self.fake.silent = True
        clock.t += 20
        self.assertFalse(bridge.cycle())
        self.assertTrue(bridge.ok())  # 20 s old: still fresh
        clock.t += 20  # 40 s without reading: fast values stale
        p = bridge.payload()
        self.assertFalse(p["ok"])
        self.assertIsNone(p["data"]["dc_power_w"])
        self.assertIsNone(p["data"]["grid_import_power_w"])
        self.assertEqual(p["data"]["battery_voltage_v"], 251.2)  # slow: up to 185 s
        clock.t += 160
        p = bridge.payload()
        self.assertIsNone(p["data"]["battery_voltage_v"])
        self.assertEqual(p["data"]["serial"], SERIAL)  # static: up to 4 h

    def test_schedule_of_groups(self):
        bridge, clock = make(self.fake, T0)
        bridge.cycle()
        first = dict(bridge.group_ok)
        clock.t += 10
        bridge.cycle()
        self.assertEqual(bridge.group_ok["slow"], first["slow"])
        self.assertEqual(bridge.group_ok["fast"], clock.t)
        clock.t += 50  # 60 s after the first: slow due again
        bridge.cycle()
        self.assertEqual(bridge.group_ok["slow"], clock.t)
        self.assertEqual(bridge.group_ok["static"], first["static"])
        clock.t += 3600
        bridge.cycle()
        self.assertEqual(bridge.group_ok["static"], clock.t)

    def test_averages(self):
        bridge, clock = make(self.fake, T0)
        values = [1000, 2000, 3000, 4000, 5000, 6000]
        for i, w in enumerate(values):
            self.fake.set({"dc_power_w": w})
            if i:
                clock.t += 10
            bridge.cycle()
            d = bridge.payload()["data"]
            if i < 3:
                self.assertIsNone(d["pv_power_avg_1m_w"], i)  # fewer than 60 % of the cycles
        self.assertEqual(d["pv_power_avg_1m_w"], round(sum(values) / 6))
        self.assertIsNone(d["pv_power_avg_5m_w"])
        for _ in range(30):
            clock.t += 10
            bridge.cycle()
        self.assertEqual(bridge.payload()["data"]["pv_power_avg_5m_w"], 6000)

    def test_silent_inverter_aborts_cycle(self):
        bridge, clock = make(self.fake, T0)
        self.fake.silent = True
        started = time.monotonic()
        self.assertFalse(bridge.cycle())
        self.assertLess(time.monotonic() - started, 8)
        self.assertEqual(bridge.status()["cycles"]["consecutive_failures"], 1)

    def test_inverter_lost_during_cycle(self):
        bridge, clock = make(self.fake, T0)
        self.fake.answer_limit = 2  # serial number and one block, then nothing
        started = time.monotonic()
        self.assertFalse(bridge.cycle())  # without the abort every register would run into the timeout (~1.5 min)
        self.assertLess(time.monotonic() - started, 8)
        self.assertIn("in a row without an answer", bridge.status()["last_error"]["text"])
        self.assertFalse(bridge.ok())

    def test_flows(self):
        f = sb.flows
        self.assertEqual(f(5000, 1200, 0, 1800, 2000, 0)["flow_pv_to_load_w"], 1200)
        self.assertEqual(f(5000, 1200, 0, 1800, 2000, 0)["flow_pv_to_battery_w"], 2000)
        self.assertEqual(f(5000, 1200, 0, 1800, 2000, 0)["flow_pv_to_grid_w"], 1800)
        r = f(0, 1500, 300, 0, 0, 1200)
        self.assertEqual((r["flow_battery_to_load_w"], r["flow_grid_to_load_w"], r["flow_battery_to_grid_w"]),
                         (1200, 300, 0))
        r = f(3000, 2000, 1500, 0, 2500, 0)  # PV not enough for house and battery: rest of the charge from the grid
        self.assertEqual((r["flow_pv_to_load_w"], r["flow_pv_to_battery_w"], r["flow_grid_to_battery_w"]),
                         (2000, 1000, 1500))
        r = f(0, 800, 1800, 0, 1000, 0)  # forced charge from the grid
        self.assertEqual((r["flow_grid_to_load_w"], r["flow_grid_to_battery_w"]), (800, 1000))
        r = f(100, 1700, 1600, 0, 0, 0)  # little PV, rest from the grid; losses stay unassigned
        self.assertEqual((r["flow_pv_to_load_w"], r["flow_grid_to_load_w"]), (100, 1600))
        r = f(0, 500, 0, 2500, 0, 3000)  # battery feeds the house and the grid (forced discharge)
        self.assertEqual((r["flow_battery_to_load_w"], r["flow_battery_to_grid_w"]), (500, 2500))
        self.assertTrue(all(v is None for v in f(None, 1, 1, 1, 1, 1).values()))
        self.assertTrue(all(v >= 0 for v in f(-50, 10, 0, 0, 0, 0).values()))
        bridge, clock = make(self.fake, T0)
        bridge.cycle()
        d = bridge.payload()["data"]
        self.assertEqual((d["flow_grid_to_load_w"], d["flow_pv_to_load_w"]), (1410, 0))

    def test_out_of_range_becomes_null(self):
        self.fake.set({"battery_temperature_c": 300.0, "grid_frequency_hz": 0.0})
        bridge, clock = make(self.fake, T0)
        bridge.cycle()
        d = bridge.payload()["data"]
        self.assertIsNone(d["battery_temperature_c"])
        self.assertIsNone(d["grid_frequency_hz"])
        self.assertIn("battery_temperature_c", bridge.status()["rejected"])


class Counters(unittest.TestCase):
    def feed(self, c, v, text, offset_s=0):
        now = local_ts(text)
        shift = dt.timedelta(seconds=offset_s)
        local_now = sb.Clock(TZ).local(now) + shift
        local_then = (sb.Clock(TZ).local(c.t) + shift) if c.t is not None else None
        return c.feed(v, now, local_now, local_then)

    def test_total(self):
        c = sb.Counter("total")
        self.assertEqual(self.feed(c, 0.0, "2026-01-15T09:00:00")[0], None)  # start at 0: a read error
        self.assertEqual(self.feed(c, 11234.5, "2026-01-15T09:00:10")[0], 11234.5)
        self.assertEqual(self.feed(c, 11234.6, "2026-01-15T09:00:20")[0], 11234.6)
        out, why, taken = self.feed(c, 0.0, "2026-01-15T09:00:30")  # outlier to 0
        self.assertEqual((out, taken), (11234.6, False))
        self.assertIn("backwards", why)
        out, why, taken = self.feed(c, 99999.0, "2026-01-15T09:00:40")  # jump up
        self.assertEqual((out, taken), (11234.6, False))
        self.assertIn("too fast", why)
        self.assertEqual(self.feed(c, 11234.7, "2026-01-15T09:00:50")[0], 11234.7)
        # after 10 h without readings: 60 kWh more is possible
        self.assertEqual(self.feed(c, 11294.7, "2026-01-15T19:00:50")[0], 11294.7)

    def test_total_restarted_meter_after_30_min(self):
        c = sb.Counter("total")
        self.feed(c, 11234.5, "2026-01-15T09:00:00")
        t = dt.datetime(2026, 1, 15, 9, 0, 10)
        out = None
        for i in range(185):  # 30 min 50 s, every 10 s, lower and rising
            out, why, taken = self.feed(c, 1.0 + i * 0.01, (t + dt.timedelta(seconds=10 * i)).isoformat())
            if taken:
                break
        self.assertTrue(taken)
        self.assertLess(out, 10)
        self.assertGreaterEqual(i, 180)

    def test_daily_midnight_reset_needs_two_readings(self):
        c = sb.Counter("daily")
        self.feed(c, 25.3, "2026-01-15T23:59:50")
        self.assertEqual(self.feed(c, 25.3, "2026-01-16T00:00:05")[0], 25.3)
        out, why, taken = self.feed(c, 0.0, "2026-01-16T00:00:15")
        self.assertEqual((out, taken), (25.3, False))
        self.assertIn("second reading", why)
        self.assertEqual(self.feed(c, 0.0, "2026-01-16T00:00:25")[0], 0.0)
        self.assertEqual(self.feed(c, 0.1, "2026-01-16T00:10:25")[0], 0.1)

    def test_daily_single_zero_at_midnight_is_ignored(self):
        c = sb.Counter("daily")
        self.feed(c, 25.3, "2026-01-15T23:50:00")
        self.assertEqual(self.feed(c, 0.0, "2026-01-15T23:50:10")[0], 25.3)
        self.assertEqual(self.feed(c, 25.3, "2026-01-15T23:50:20")[0], 25.3)
        self.assertEqual(self.feed(c, 25.4, "2026-01-15T23:58:20")[0], 25.4)

    def test_daily_glitch_during_the_day_is_held(self):
        c = sb.Counter("daily")
        self.feed(c, 12.1, "2026-01-15T09:00:00")
        for s in ("10", "20", "30"):
            out, why, taken = self.feed(c, 0.0, f"2026-01-15T09:00:{s}")
            self.assertEqual((out, taken), (12.1, False))
        self.assertEqual(self.feed(c, 12.2, "2026-01-15T09:00:40")[0], 12.2)

    def test_daily_reset_shortly_before_midnight(self):
        # the inverter resets a little before local midnight (its clock runs ahead, offset not yet measured)
        c = sb.Counter("daily")
        self.feed(c, 25.3, "2026-01-15T23:35:00")
        out, why, taken = self.feed(c, 0.0, "2026-01-15T23:35:10")
        self.assertEqual((out, taken), (25.3, False))
        self.assertEqual(self.feed(c, 0.0, "2026-01-15T23:35:20")[:3:2], (0.0, True))
        c = sb.Counter("daily")  # before 23:30 the same is a glitch
        self.feed(c, 25.3, "2026-01-15T23:25:00")
        for s in ("10", "20", "30"):
            self.assertEqual(self.feed(c, 0.0, f"2026-01-15T23:25:{s}")[0], 25.3)

    def test_daily_small_dip_near_midnight_is_held(self):
        c = sb.Counter("daily")
        self.feed(c, 25.3, "2026-01-15T23:40:00")
        for s in ("10", "20", "30"):
            out, why, taken = self.feed(c, 25.2, f"2026-01-15T23:40:{s}")
            self.assertEqual((out, taken), (25.3, False))

    def test_daily_new_day_after_restart(self):
        c = sb.Counter("daily")
        c.restore(12.0, local_ts("2026-01-15T23:00:00"))  # reading from yesterday, restart today at 14:00
        out, why, taken = self.feed(c, 9.0, "2026-01-16T14:00:00")
        self.assertFalse(taken)
        self.assertEqual(self.feed(c, 9.0, "2026-01-16T14:00:10")[0], 9.0)

    def test_daily_reset_follows_inverter_clock(self):
        # inverter clock 40 min behind: it resets at 00:40 local time
        c = sb.Counter("daily")
        self.feed(c, 25.3, "2026-01-16T00:39:50", offset_s=-2400)
        self.assertFalse(self.feed(c, 0.0, "2026-01-16T00:40:00", offset_s=-2400)[2])
        self.assertTrue(self.feed(c, 0.0, "2026-01-16T00:40:10", offset_s=-2400)[2])
        # without the offset, 00:40 would be outside the window
        c = sb.Counter("daily")
        self.feed(c, 25.3, "2026-01-16T00:39:50")
        self.feed(c, 0.0, "2026-01-16T00:40:00")
        self.assertFalse(self.feed(c, 0.0, "2026-01-16T00:40:10")[2])

    def test_daily_rate_limit(self):
        c = sb.Counter("daily")
        self.feed(c, 1.0, "2026-01-15T12:00:00")
        out, why, taken = self.feed(c, 6553.5, "2026-01-15T12:00:10")
        self.assertFalse(taken)
        self.assertEqual(self.feed(c, 1.1, "2026-01-15T12:00:20")[0], 1.1)

    def test_spike_filter(self):
        s = sb.Spike(3.0, 3.0)
        t = 1000.0
        self.assertEqual(s.feed(50.0, t)[0], 50.0)
        self.assertEqual(s.feed(0.0, t + 10)[0], 50.0)  # outlier
        self.assertEqual(s.feed(51.0, t + 20)[0], 51.0)
        for i in range(2):
            self.assertEqual(s.feed(10.0, t + 30 + 10 * i)[0], 51.0)
        self.assertEqual(s.feed(10.0, t + 50)[0], 10.0)  # third reading in a row: real
        self.assertEqual(s.feed(20.0, t + 50 + 300)[0], 20.0)  # 5 min: 3 + 15 points allowed

    def test_bridge_uses_inverter_clock_for_midnight(self):
        fake = FakeInverter({"clock": "2026-01-15T23:59:50", "pv_today_kwh": 25.3, "import_today_kwh": 3.0})
        try:
            bridge, clock = make(fake, local_ts("2026-01-16T00:39:50"))  # inverter 40 min behind
            bridge.cycle()
            self.assertEqual(bridge.payload()["data"]["clock_offset_s"], -2400)
            fake.set({"pv_today_kwh": 0.0, "import_today_kwh": 0.0, "clock": "2026-01-16T00:00:00"})
            clock.t += 10
            bridge.cycle()
            self.assertEqual(bridge.payload()["data"]["pv_today_kwh"], 25.3)  # first reading: waits
            clock.t += 10
            bridge.cycle()
            d = bridge.payload()["data"]
            self.assertEqual((d["pv_today_kwh"], d["import_today_kwh"]), (0.0, 0.0))
        finally:
            fake.close()

    def test_bridge_counter_glitch_end_to_end(self):
        fake = FakeInverter()
        try:
            bridge, clock = make(fake, T0)
            bridge.cycle()
            fake.set({"import_total_kwh": 0.0, "pv_today_kwh": 0.0, "import_today_kwh": 0.0})
            clock.t += 10
            bridge.cycle()
            d = bridge.payload()["data"]
            self.assertEqual(d["import_total_kwh"], 11234.5)
            self.assertEqual(d["import_today_kwh"], 9.4)
            self.assertEqual(d["house_consumption_total_kwh"], HOUSE_TOTAL)
            self.assertIn("import_total_kwh", bridge.status()["rejected"])
        finally:
            fake.close()


class State(unittest.TestCase):
    def setUp(self):
        self.fake = FakeInverter()

    def tearDown(self):
        self.fake.close()

    def test_save_and_restore(self):
        bridge, clock = make(self.fake, T0, persist=True)
        bridge.cycle()
        bridge.save_state(force=True)
        path = bridge.state_path
        self.assertEqual(os.path.basename(path), "counters.json")
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        self.assertEqual(state["serial"], SERIAL)
        self.assertEqual(state["counters"]["import_total_kwh"]["v"], 11234.5)
        # new start: an outlier to 0 right after the start is caught
        s2 = dict(bridge.s)
        b2 = sb.Bridge(s2, sb.inverter_from_settings(s2), FakeClock(T0 + 30), persist=True)
        self.fake.set({"import_total_kwh": 0.0})
        b2.cycle()
        self.assertEqual(b2.payload()["data"]["import_total_kwh"], 11234.5)
        # a state of another inverter is not used
        state["serial"] = "B99X00Z0000"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
        b3 = sb.Bridge(s2, sb.inverter_from_settings(s2), FakeClock(T0 + 60), persist=True)
        self.assertIsNone(b3.counters["import_total_kwh"].value)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{broken")
        b4 = sb.Bridge(s2, sb.inverter_from_settings(s2), FakeClock(T0 + 90), persist=True)
        self.assertIsNone(b4.counters["import_total_kwh"].value)

    def test_serial_pinned_from_state(self):
        bridge, clock = make(self.fake, T0, persist=True, SUNGROW_SERIAL="")
        bridge.cycle()
        self.assertEqual(bridge.serial_source, "learned")
        bridge.save_state(force=True)
        s2 = dict(bridge.s)
        b2 = sb.Bridge(s2, sb.inverter_from_settings(s2), FakeClock(T0 + 30), persist=True)
        self.assertEqual((b2.inv.serial, b2.serial_source), (SERIAL, "state"))
        self.assertEqual(b2.counters["import_total_kwh"].value, 11234.5)
        self.fake.set({"serial": "B99X00Z0000"})  # replaced, or another device at this address
        self.assertFalse(b2.cycle())
        self.assertIn("learned automatically", b2.status()["last_error"]["text"])

    def test_legacy_state_file_of_version_1(self):
        s = settings(SUNGROW_PORT=str(self.fake.port), SUNGROW_HOST="127.0.0.1")
        legacy = {"version": 1, "serial": SERIAL, "saved": "2026-01-15T08:59:00+01:00",
                  "counters": {"import_total_kwh": {"v": 11230.0, "t": T0 - 60}}}
        with open(os.path.join(s["state_dir"], "zaehler.json"), "w", encoding="utf-8") as f:
            json.dump(legacy, f)
        bridge = sb.Bridge(s, sb.inverter_from_settings(s), FakeClock(T0), persist=True)
        self.assertEqual(bridge.counters["import_total_kwh"].value, 11230.0)
        bridge.cycle()
        bridge.save_state(force=True)
        self.assertTrue(os.path.exists(os.path.join(s["state_dir"], "counters.json")))
        self.assertTrue(os.path.exists(os.path.join(s["state_dir"], "zaehler.json")))  # left alone

    def test_concurrent_saves(self):
        bridge, clock = make(self.fake, T0, persist=True)
        bridge.cycle()
        errors = []
        bridge._log_limited = lambda topic, text, every_s=3600: errors.append(text)

        def save():
            for _ in range(50):
                bridge.save_state(force=True)

        threads = [threading.Thread(target=save) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(errors, [])
        with open(bridge.state_path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["serial"], SERIAL)
        self.assertEqual([n for n in os.listdir(os.path.dirname(bridge.state_path)) if n.endswith(".tmp")], [])

    def test_no_state_without_serial(self):
        bridge, clock = make(self.fake, T0, persist=True, SUNGROW_SERIAL="")
        bridge.save_state(force=True)  # nothing read yet: no serial, nothing to save
        self.assertFalse(os.path.exists(bridge.state_path))


def outbound_ip():
    """A local address that is not loopback, or None."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # no packet is sent for UDP connect
        ip = s.getsockname()[0]
        if not ip.startswith("127."):
            return ip
    return None


class Http(unittest.TestCase):
    def setUp(self):
        self.fake = FakeInverter()
        self.bridge, self.clock = make(self.fake, time.time())
        self.clock.t = time.time()

    def tearDown(self):
        self.fake.close()

    def serve(self, allow, host="127.0.0.1", bridge=None):
        nets = sb.settings_from_env({"BRIDGE_ALLOW": allow})["allow_nets"]
        server = sb.Server((host, 0), sb.make_handler(bridge or self.bridge, nets))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://{host}:{server.server_address[1]}"

    def get(self, url, method="GET", headers=None):
        req = urllib.request.Request(url, method=method, headers=headers or {})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_endpoints(self):
        base = self.serve("192.0.2.123/32")  # loopback is always allowed
        code, _, body = self.get(base + "/healthz")
        self.assertEqual((code, body), (503, b"stale\n"))  # nothing read yet
        self.assertTrue(self.bridge.cycle())
        code, headers, body = self.get(base + "/healthz")
        self.assertEqual((code, body), (200, b"ok\n"))
        code, headers, body = self.get(base + "/api/v1/values")
        self.assertEqual(code, 200)
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "no-store")
        p = json.loads(body)
        self.assertTrue(p["ok"])
        self.assertEqual(p["data"]["import_total_kwh"], 11234.5)
        self.assertEqual(set(p), {"ok", "updated", "age_s", "bridge", "device", "data"})  # v1
        code, _, body = self.get(base + "/api/v1/status")
        st = json.loads(body)
        self.assertEqual(st["cycles"]["ok"], 1)
        self.assertEqual(st["inverter"]["serial_source"], "configured")
        code, _, body = self.get(base + "/api/v1/catalog")
        rows = json.loads(body)
        self.assertEqual(len(rows), len(sb.CATALOG))
        self.assertEqual(rows[0]["entity_id"], "sensor.sungrow_pv_power")
        self.assertEqual(rows[0]["unique_id"], f"sungrow_{SERIAL.lower()}_dc_power_w")
        code, _, body = self.get(base + "/api/v1/catalog?lang=de")
        self.assertEqual(json.loads(body)[0]["entity_id"], "sensor.sungrow_pv_leistung")
        self.assertEqual(self.get(base + "/api/v1/catalog?lang=fr")[0], 400)
        self.assertEqual(self.get(base + "/nothing")[0], 404)
        self.assertEqual(self.get(base + "/api/v1/values", "POST")[0], 405)
        code, _, body = self.get(base + "/api/v1/values", "HEAD")
        self.assertEqual((code, body), (200, b""))

    def test_homeassistant_yaml(self):
        base = self.serve("127.0.0.1/32")
        self.bridge.cycle()
        code, headers, body = self.get(base + "/api/v1/homeassistant.yaml")
        self.assertEqual(code, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        text = body.decode("utf-8")
        self.assertEqual(text, sb.ha_yaml(base + "/api/v1/values", SERIAL, "en"))
        code, _, body = self.get(base + "/api/v1/homeassistant.yaml?lang=de&url=http://192.0.2.10:8080/api/v1/values")
        self.assertEqual(body.decode(), sb.ha_yaml("http://192.0.2.10:8080/api/v1/values", SERIAL, "de"))
        self.assertEqual(self.get(base + "/api/v1/homeassistant.yaml?lang=xx")[0], 400)
        self.assertEqual(self.get(base + "/api/v1/homeassistant.yaml?url=javascript:alert(1)")[0], 400)
        self.assertEqual(self.get(base + "/api/v1/homeassistant.yaml", headers={"Host": "a b"})[0], 400)
        self.assertEqual(self.get(base + "/api/v1/homeassistant.yaml?" + "&".join(f"x{i}=1" for i in range(20)))[0],
                         400)

    def test_homeassistant_yaml_before_the_serial_is_known(self):
        bridge, clock = make(self.fake, time.time(), SUNGROW_SERIAL="")
        base = self.serve("127.0.0.1/32", bridge=bridge)
        self.assertEqual(self.get(base + "/api/v1/homeassistant.yaml")[0], 503)
        code, _, body = self.get(base + "/api/v1/catalog")
        self.assertIsNone(json.loads(body)[0]["unique_id"])
        clock.t = time.time()
        bridge.cycle()
        self.assertEqual(self.get(base + "/api/v1/homeassistant.yaml")[0], 200)

    def test_allow_list(self):
        nets = sb.settings_from_env({"BRIDGE_ALLOW": "192.0.2.123/32,fe80::/10"})["allow_nets"]
        handler = sb.make_handler(self.bridge, nets)
        check = handler.__new__(handler)
        for ip, allowed in (("192.0.2.123", True), ("192.0.2.124", False), ("::ffff:192.0.2.123", True),
                            ("127.0.0.1", True), ("::1", True), ("fe80::1%eth0", True), ("2001:db8::1", False),
                            ("garbage", False)):
            check.client_address = (ip, 1234)
            self.assertEqual(check._allowed(), allowed, ip)

    def test_not_allowed_end_to_end(self):
        ip = outbound_ip()
        if ip is None:
            self.skipTest("no local address besides loopback")
        try:
            base = self.serve("192.0.2.123/32", host=ip)
        except OSError:
            self.skipTest(f"cannot listen on {ip}")
        self.bridge.cycle()
        code, _, body = self.get(base + "/api/v1/values")
        self.assertEqual(code, 403)
        self.assertNotIn(b"11234", body)
        self.assertEqual(self.get(base + "/api/v1/homeassistant.yaml")[0], 403)


@unittest.skipIf(yaml is None, "PyYAML missing")
class HaYaml(unittest.TestCase):
    URL = "http://192.0.2.10:8080/api/v1/values"

    def test_structure(self):
        for lang in sb.LANGS:
            text = sb.ha_yaml(self.URL, SERIAL, lang)
            doc = yaml.safe_load(text)
            self.assertIsInstance(doc, list)
            self.assertEqual(len(doc), 1)
            r = doc[0]
            self.assertEqual((r["resource"], r["method"], r["scan_interval"], r["timeout"]),
                             (self.URL, "GET", 10, 8))
            sensors, binaries = r["sensor"], r["binary_sensor"]
            self.assertEqual(len(sensors) + len(binaries), len(sb.CATALOG))
            ids = [x["unique_id"] for x in sensors + binaries]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertTrue(all(i.startswith(f"sungrow_{SERIAL.lower()}_") for i in ids))
            names = {x["name"] for x in sensors + binaries}
            self.assertEqual(names, {e.name(lang) for e in sb.CATALOG})
            allowed = {"name", "unique_id", "value_template", "availability", "device_class", "state_class",
                       "unit_of_measurement", "json_attributes", "json_attributes_path"}
            for x in sensors + binaries:
                self.assertLessEqual(set(x), allowed, x["name"])
                self.assertTrue(x["availability"].startswith("{{ value_json is defined and value_json is mapping"))
                self.assertNotIn("value_json.values", x["value_template"] + x["availability"])
                self.assertNotIn(".data", x["value_template"] + x["availability"])
            for x in binaries:
                self.assertNotIn("state_class", x)
                self.assertNotIn("unit_of_measurement", x)

    def test_languages_differ_only_in_names(self):
        en = yaml.safe_load(sb.ha_yaml(self.URL, SERIAL, "en"))[0]
        de = yaml.safe_load(sb.ha_yaml(self.URL, SERIAL, "de"))[0]
        for part in ("sensor", "binary_sensor"):
            for a, b in zip(en[part], de[part], strict=True):
                self.assertEqual({k: v for k, v in a.items() if k != "name"}, {k: v for k, v in b.items() if k != "name"})

    def test_scan_interval_follows_fast_interval(self):
        self.assertEqual(yaml.safe_load(sb.ha_yaml(self.URL, SERIAL, "en", 30))[0]["scan_interval"], 30)

    def test_templates_match_payload(self):
        """The templates evaluated by hand (the fixed forms of templates()): available exactly when ok and the value
        has the right type; the value is data[key]."""
        fake = FakeInverter()
        try:
            bridge, clock = make(fake, T0)
            bridge.cycle()
            p = json.loads(json.dumps(bridge.payload()))
        finally:
            fake.close()
        types = {"number": (int, float), "text": (str,), "binary": (bool,)}
        for e in sb.CATALOG:
            value, avail = sb.templates(e)
            if e.key in sb.SPECIAL:
                continue
            self.assertEqual(value, "{{ value_json['data']['%s'] }}" % e.key)
            self.assertIn("value_json['data'].get('%s') is " % e.key, avail)
            v = p["data"][e.key]
            ok = p["ok"] is True and isinstance(v, types[e.kind]) and not (e.kind == "number" and isinstance(v, bool))
            expected_available = e.key not in ("self_consumption_today_pct",) and not e.key.endswith("_avg_1m_w") \
                and not e.key.endswith("_avg_5m_w")
            self.assertEqual(ok, expected_available, e.key)


class ClockAndSettings(unittest.TestCase):
    def test_clock_zone(self):
        c = sb.Clock(TZ)
        self.assertEqual(c.zone_note, "")
        winter = dt.datetime(2026, 1, 15, 8, 0, tzinfo=dt.UTC).timestamp()
        summer = dt.datetime(2026, 7, 15, 8, 0, tzinfo=dt.UTC).timestamp()
        self.assertEqual((c.local(winter).hour, c.local(summer).hour), (9, 10))

    def test_clock_falls_back_to_utc(self):
        for tz in ("No/Such_Zone", "../etc/passwd", "a b"):
            c = sb.Clock(tz)
            self.assertIn("using UTC", c.zone_note, tz)
            winter = dt.datetime(2026, 1, 15, 8, 0, tzinfo=dt.UTC).timestamp()
            self.assertEqual(c.local(winter).hour, 8)
        self.assertEqual(sb.Clock().zone_note, "")

    def test_defaults_without_site_data(self):
        s = sb.settings_from_env({})
        self.assertIsNone(s["host"])
        self.assertIsNone(s["serial"])
        self.assertEqual((s["port"], s["unit"], s["listen_port"], s["lang"], s["tz"], s["state_dir"]),
                         (502, 1, 8080, "en", "UTC", "/state"))
        self.assertEqual([str(n) for n in s["allow_nets"]],
                         ["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
                          "fe80::/10"])
        with self.assertRaises(SystemExit):
            sb.settings_from_env({}, need_host=True)

    def test_settings(self):
        s = sb.settings_from_env({"SUNGROW_HOST": "inverter.local", "SUNGROW_SERIAL": " test1234567 ",
                                  "BRIDGE_LANG": "de", "BRIDGE_LISTEN": "[::]:8080", "SUNGROW_PORT": ""},
                                 need_host=True)
        self.assertEqual((s["host"], s["serial"], s["lang"], s["listen_host"], s["port"]),
                         ("inverter.local", "TEST1234567", "de", "::", 502))
        for bad in ({"SUNGROW_PORT": "0"}, {"BRIDGE_FAST_S": "1"}, {"BRIDGE_ALLOW": "x"}, {"BRIDGE_LISTEN": "8080"},
                    {"BRIDGE_SLOW_S": "20", "BRIDGE_FAST_S": "30"}, {"BRIDGE_STATE_DIR": "rel"},
                    {"BRIDGE_LANG": "fr"}, {"SUNGROW_SERIAL": "x"}, {"SUNGROW_HOST": "a b"},
                    {"SUNGROW_HOST": "host;rm"}):
            with self.assertRaises(SystemExit, msg=str(bad)):
                sb.settings_from_env(bad)


class Cli(unittest.TestCase):
    def run_main(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        old = dict(os.environ)
        os.environ.clear()
        os.environ.update(env or {})
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = sb.main(list(argv))
                except SystemExit as e:
                    code = e.code
        finally:
            os.environ.clear()
            os.environ.update(old)
        return code, out.getvalue(), err.getvalue()

    def test_version(self):
        self.assertEqual(self.run_main("version")[:2], (0, f"sungrow-bridge {sb.VERSION}\n"))
        self.assertEqual(self.run_main("--version")[:2], (0, f"sungrow-bridge {sb.VERSION}\n"))

    def test_serve_needs_host(self):
        code, _, _ = self.run_main("serve")
        self.assertIn("SUNGROW_HOST", str(code))

    def test_ha_yaml(self):
        url = "http://192.0.2.10:8080/api/v1/values"
        code, out, _ = self.run_main("ha-yaml", "--url", url, "--serial", SERIAL, "--lang", "de")
        self.assertEqual((code, out), (0, sb.ha_yaml(url, SERIAL, "de")))
        code, out, _ = self.run_main("--ha-yaml", url, env={"SUNGROW_SERIAL": SERIAL, "BRIDGE_LANG": "de"})
        self.assertEqual((code, out), (0, sb.ha_yaml(url, SERIAL, "de")))
        self.assertEqual(self.run_main("ha-yaml", "--url", "ftp://x", "--serial", SERIAL)[0], 2)

    def test_ha_yaml_asks_the_running_bridge(self):
        fake = FakeInverter()
        try:
            bridge, clock = make(fake, time.time(), SUNGROW_SERIAL="")
            clock.t = time.time()
            bridge.cycle()
            server = sb.Server(("127.0.0.1", 0), sb.make_handler(bridge, bridge.s["allow_nets"]))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                url = f"http://127.0.0.1:{server.server_address[1]}/api/v1/values"
                code, out, _ = self.run_main("ha-yaml", "--url", url)
                self.assertEqual((code, out), (0, sb.ha_yaml(url, SERIAL, "en")))
            finally:
                server.shutdown()
                server.server_close()
        finally:
            fake.close()
        code, _, err = self.run_main("ha-yaml", "--url", url)  # nobody answers there any more
        self.assertEqual(code, 1)
        self.assertIn("--serial", err)

    def test_catalog(self):
        code, out, _ = self.run_main("catalog", "--format", "md")
        self.assertEqual((code, out), (0, sb.entities_markdown()))
        code, out, _ = self.run_main("catalog", "--lang", "de", env={"SUNGROW_SERIAL": SERIAL})
        rows = json.loads(out)
        self.assertEqual(rows[0]["unique_id"], f"sungrow_{SERIAL.lower()}_dc_power_w")
        self.assertEqual([r["entity_id"] for r in rows], V1_GERMAN_IDS)

    def test_healthcheck(self):
        fake = FakeInverter()
        try:
            bridge, clock = make(fake, time.time())
            server = sb.Server(("127.0.0.1", 0), sb.make_handler(bridge, bridge.s["allow_nets"]))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            env = {"BRIDGE_LISTEN": f"0.0.0.0:{server.server_address[1]}"}
            try:
                self.assertEqual(self.run_main("healthcheck", env=env)[0], 1)  # nothing read yet
                clock.t = time.time()
                bridge.cycle()
                self.assertEqual(self.run_main("healthcheck", env=env)[0], 0)
            finally:
                server.shutdown()
                server.server_close()
        finally:
            fake.close()
        self.assertEqual(self.run_main("healthcheck", env=env)[0], 1)  # nobody listens

    def test_once(self):
        fake = FakeInverter()
        try:
            code, out, _ = self.run_main("once", env={"SUNGROW_HOST": "127.0.0.1", "SUNGROW_PORT": str(fake.port),
                                                      "SUNGROW_TIMEOUT_S": "1"})
        finally:
            fake.close()
        self.assertEqual(code, 0)
        p = json.loads(out)
        self.assertTrue(p["ok"])
        self.assertEqual(p["status"]["inverter"]["serial_source"], "learned")
        self.assertEqual(p["data"]["battery_soc_pct"], 4.6)


if __name__ == "__main__":
    unittest.main()
