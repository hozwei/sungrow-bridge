#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
# SPDX-License-Identifier: MIT
"""Tests of sungrow_modbus.py: register map, decoding, request plan, read-only client, serial number check.

Run from the repository root:  python3 -I -B tests/test_modbus.py [-v]
"""
from __future__ import annotations

import ast
import os
import random
import socket
import struct
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import sungrow_modbus as sm  # noqa: E402
from fake_inverter import SAMPLE, SERIAL, FakeInverter, encode  # noqa: E402


class RegisterMap(unittest.TestCase):
    def test_every_register_sane(self):
        seen = {}
        for key, r in sm.REGISTERS.items():
            self.assertEqual(key, r.key)
            self.assertIn(r.kind, ("input", "holding"), key)
            self.assertTrue(0 <= r.addr <= 0xFFFF - r.count + 1, key)
            self.assertTrue(r.desc, key)
            for a in range(r.addr, r.addr + r.count):  # no two registers share an address
                self.assertNotIn((r.kind, a), seen, f"{key} overlaps {seen.get((r.kind, a))}")
                seen[(r.kind, a)] = key

    def test_sample_covers_the_map(self):
        self.assertEqual(set(SAMPLE), set(sm.REGISTERS))

    def test_decode_round_trip(self):
        for key, value in SAMPLE.items():
            reg = sm.REGISTERS[key]
            self.assertEqual(sm.decode(reg, encode(reg, value)), value, key)

    def test_decode_details(self):
        r = sm.REGISTERS
        self.assertIsNone(sm.decode(r["mppt3_v"], [0xFFFF]))  # not present
        self.assertIsNone(sm.decode(r["meter_phase_a_v"], [0x7FFF]))  # signed 16 bit: not present
        self.assertEqual(sm.decode(r["meter_power_w"], [0xFFFF - 99, 0xFFFF]), -100)  # s32, low word first
        self.assertEqual(sm.decode(r["pv_total_kwh"], [0x0001, 0x0001]), 6553.7)  # (1 << 16 | 1) * 0.1
        self.assertEqual(sm.decode(r["power_factor"], [0xFFFF - 4]), -0.005)
        self.assertEqual(sm.decode(r["running_state"], [0x1234]), "unknown 0x1234")
        self.assertEqual(sm.decode(r["power_flow"], [0x01 | 0x02 | 0x20]), ["pv", "battery_charging", "importing"])
        self.assertEqual(sm.decode(r["clock"], [2026, 1, 15, 9, 0, 5]), "2026-01-15T09:00:05")
        self.assertIsNone(sm.decode(r["serial"], [0] * 10))
        # control and direction characters from a device are dropped
        self.assertEqual(sm.decode(r["firmware_1"], encode(r["firmware_1"], "AB\x07CD")), "ABCD")
        self.assertEqual(sm.clean("AB‮CD\x07"), "ABCD")

    def test_plan(self):
        regs = list(sm.REGISTERS.values())
        blocks = sm.plan(regs)
        members = [m.key for b in blocks for m in b[3]]
        self.assertEqual(sorted(members), sorted(sm.REGISTERS))
        for kind, start, count, regs_in in blocks:
            self.assertLessEqual(count, sm.MAX_BLOCK)
            for r in regs_in:
                self.assertEqual(r.kind, kind)
                self.assertTrue(start <= r.addr and r.addr + r.count <= start + count)
            if any(r.typ.startswith("str") for r in regs_in):
                self.assertEqual(len(regs_in), 1, "strings are read one by one")
        # 22 requests for everything, as on the real inverter (serial number not counted)
        self.assertEqual(len(blocks), 21)

    def test_no_write_code(self):
        self.assertEqual(sm.READ_FUNCTIONS, (3, 4))
        for cls in (sm.Session, sm.Inverter):
            self.assertFalse([n for n in dir(cls) if "write" in n.lower() or n == "change"], cls)
        with open(sm.__file__, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = {n.attr if isinstance(n, ast.Attribute) else n.id
                 for n in ast.walk(tree) if isinstance(n, (ast.Name, ast.Attribute))}
        self.assertFalse({n for n in names if "write" in n.lower()})


class Client(unittest.TestCase):
    def setUp(self):
        self.fake = FakeInverter()

    def tearDown(self):
        self.fake.close()

    def inverter(self, serial=SERIAL, timeout=1):
        return sm.Inverter("127.0.0.1", self.fake.port, 1, serial, timeout)

    def test_read_everything(self):
        with self.inverter().session() as s:
            values, raws, failed = s.read(list(sm.REGISTERS.values()))
        self.assertEqual(failed, [])
        self.assertEqual(values, SAMPLE)
        self.assertEqual(self.fake.function_codes(), {3, 4})
        self.assertEqual(len(self.fake.requests), 22)  # serial number + 21 blocks

    def test_refuses_any_other_function(self):
        with self.inverter().session() as s:
            for fc in (5, 6, 15, 16, 22, 23, 43, 0):
                with self.assertRaises(sm.ModbusError):
                    s._request(struct.pack(">BHH", fc, 13057, 990))
            with self.assertRaises(sm.ModbusError):
                s._request(b"")
        self.assertEqual(self.fake.writes(), [])

    def test_serial_check(self):
        with self.inverter(serial=None).session() as s:
            self.assertEqual(s.serial, SERIAL)
        with self.assertRaises(sm.ModbusError) as ctx:
            with self.inverter(serial="B99X00Z0000").session():
                pass
        self.assertIn("is not the inverter B99X00Z0000", str(ctx.exception))
        self.fake.set({"serial": None})  # a device that returns no serial number at all
        with self.assertRaises(sm.ModbusError):
            with self.inverter(serial=None).session():
                pass

    def test_timeout(self):
        self.fake.silent = True
        started = time.monotonic()
        with self.assertRaises(sm.ModbusError) as ctx:
            with self.inverter().session():
                pass
        self.assertIn("does not answer", str(ctx.exception))
        self.assertLess(time.monotonic() - started, 5)

    def test_modbus_exception_and_unreachable(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def answer():  # answers the first request with exception 2 (illegal data address)
            conn, _ = srv.accept()
            with conn:
                head = conn.recv(7)
                tid = struct.unpack(">H", head[:2])[0]
                conn.recv(5)
                conn.sendall(struct.pack(">HHHBBB", tid, 0, 3, 1, 0x84, 2))
                time.sleep(0.2)

        threading.Thread(target=answer, daemon=True).start()
        inv = sm.Inverter("127.0.0.1", port, 1, None, 1)
        with self.assertRaises(sm.ModbusError) as ctx:
            with inv.session():
                pass
        self.assertIn("exception 2", str(ctx.exception))
        srv.close()
        with self.assertRaises(sm.ModbusError) as ctx:
            with sm.Inverter("127.0.0.1", port, 1, None, 1).session():
                pass
        self.assertIn("not reachable", str(ctx.exception))

    def test_random_words_decode_without_crash(self):
        rnd = random.Random(7)
        for _ in range(200):
            for reg in sm.REGISTERS.values():
                sm.decode(reg, [rnd.randrange(0x10000) for _ in range(reg.count)])

    def test_inverter_validation(self):
        for kwargs in ({"host": "a b"}, {"host": ""}, {"port": 0}, {"port": True}, {"unit": 248},
                       {"serial": "abc"}, {"serial": "lower123"}, {"timeout": 0}):
            args = dict(host="192.0.2.50", port=502, unit=1, serial=None, timeout=3)
            args.update(kwargs)
            with self.assertRaises(ValueError, msg=str(kwargs)):
                sm.Inverter(**args)
        sm.Inverter("fe80::1", 502, 1, None, 3)
        sm.Inverter("inverter.local", 502, 1, "A1B2C3D4E5", 3)


if __name__ == "__main__":
    unittest.main()
