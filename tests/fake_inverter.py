#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
# SPDX-License-Identifier: MIT
"""A stand-in for a Sungrow SH-RT inverter: Modbus TCP on a local port, answering from the register map.

Function codes 3 and 4 are answered from two register tables (unknown addresses read 0xFFFF, as gaps do on a real
inverter). Any other function code is answered with an echo, as a real inverter confirms a write, and is counted, so
a test notices any attempt to write. silent: accepts connections but never answers. answer_limit: stops answering
after that many answers (inverter lost in the middle of a cycle).

The sample values are made up (a morning without sun: house load from the grid, battery nearly empty).

Run on its own (for the container test in CI):
  python3 tests/fake_inverter.py [--host 127.0.0.1] [--port 1502] [--serial TEST1234567]
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import signal
import socketserver
import struct
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from sungrow_modbus import FLOW, NAN, REGISTERS  # noqa: E402

SERIAL = "TEST1234567"
SAMPLE = {
    "firmware_1": "SAPPHIRE-H_01011.90.01", "firmware_2": "SAPPHIRE-H_03011.90.01",
    "firmware_3": "SUBCTL-S_04011.01.00", "firmware_battery": "SBRBCU-S_22011.01.20",
    "protocol_version": 16781568, "arm_software": "ARM_SAPPHIRE-H_V11_V01_A",
    "dsp_software": "MDSP_SAPPHIRE-H_V11_V01_A", "serial": SERIAL, "device_type": "SH10RT-V112",
    "rated_power_w": 10000, "inverter_temperature_c": 31.5, "running_state": "Running",
    "power_flow": ["load", "importing"], "clock": "2026-01-15T09:00:00", "mppt1_v": 312.4, "mppt1_a": 0.2,
    "mppt2_v": 298.1, "mppt2_a": 0.1, "mppt3_v": None, "mppt3_a": None, "mppt4_v": None, "mppt4_a": None,
    "dc_power_w": 0, "pv_today_kwh": 0.0, "pv_total_kwh": 21456.7, "pv_export_today_kwh": 0.0,
    "pv_export_total_kwh": 8123.4, "output_today_kwh": 0.0, "output_total_kwh": 20987.6, "active_power_w": 64,
    "reactive_power_var": -3, "power_factor": 1.0, "phase_a_v": 230.4, "phase_b_v": 231.9, "phase_c_v": 229.6,
    "phase_a_a": 0.3, "phase_b_a": 0.4, "phase_c_a": 0.4, "grid_frequency_hz": 50.01, "load_power_w": 1630,
    "meter_power_w": 1410, "meter_phase_a_w": 512, "meter_phase_b_w": 601, "meter_phase_c_w": 297,
    "meter_phase_a_v": 228.7, "meter_phase_b_v": 229.3, "meter_phase_c_v": 230.0, "meter_phase_a_a": 2.98,
    "meter_phase_b_a": 2.87, "meter_phase_c_a": 1.82, "export_power_w": -1410, "import_today_kwh": 9.4,
    "import_total_kwh": 11234.5, "export_today_kwh": 0.0, "export_total_kwh": 7890.1,
    "direct_consumption_today_kwh": 0.0, "direct_consumption_total_kwh": 8765.4, "export_limit_min_w": 0,
    "export_limit_max_w": 10200, "backup_power_w": -60, "backup_phase_a_w": -20, "backup_phase_b_w": -19,
    "backup_phase_c_w": -21, "battery_soc_pct": 4.6, "battery_soh_pct": 97.0, "battery_power_w": 0,
    "battery_voltage_v": 251.2, "battery_current_a": 0.0, "battery_temperature_c": 18.5,
    "battery_capacity_kwh": 9.6, "bdc_rated_power_w": 10000, "bms_max_charge_a": 25, "bms_max_discharge_a": 25,
    "battery_charge_today_kwh": 0.6, "battery_charge_total_kwh": 6543.2, "battery_charge_pv_today_kwh": 0.0,
    "battery_charge_pv_total_kwh": 6321.0, "battery_discharge_today_kwh": 0.0,
    "battery_discharge_total_kwh": 5876.5, "ems_mode": "self_consumption", "forced_cmd": "stop",
    "forced_power_w": 0, "soc_max_pct": 100.0, "soc_min_pct": 5.0, "reserve_soc_pct": 0,
    "max_charge_power_w": 10600, "max_discharge_power_w": 10600, "charge_start_power_w": 0,
    "discharge_start_power_w": 0, "load_adjustment": "off", "load_adjustment_mode": "disabled",
    "export_limit": "on", "export_limit_w": 6000, "active_power_limit": None, "active_power_limit_pct": None,
    "backup_mode": "on", "start_stop": "start", "apl_shutdown_at_zero": None}


def encode(reg, value) -> list:
    """Value in units -> words as the inverter sends them (the reverse of sungrow_modbus.decode)."""
    if reg.typ.startswith("str"):
        data = (value or "").encode("latin-1").ljust(2 * reg.count, b"\0")
        return list(struct.unpack(f">{reg.count}H", data))
    if reg.typ == "clock":
        d = dt.datetime.fromisoformat(value)
        return [d.year, d.month, d.day, d.hour, d.minute, d.second]
    if value is None:
        raw = NAN[reg.typ]
    elif reg.key == "power_flow":
        raw = sum(bit for bit, name in FLOW.items() if name in value)
    elif reg.enum is not None:
        raw = next(r for r, name in reg.enum.items() if name == value)
    else:
        raw = round(value / reg.scale)
        if raw < 0:
            raw += 1 << (16 * reg.count)
    return [raw] if reg.count == 1 else [raw & 0xFFFF, raw >> 16]


class FakeInverter:
    """Modbus TCP server on host:port (port 0: any free port, see .port)."""

    def __init__(self, values=None, serial=SERIAL, host="127.0.0.1", port=0):
        self.input, self.holding = {}, {}
        self.requests = []
        self.silent = False
        self.answer_limit = None  # stop answering after this many answers
        self.lock = threading.Lock()
        self.set(dict(SAMPLE, **(values or {})))
        if serial != SERIAL:
            self.set({"serial": serial})
        fake = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                sock = self.request
                while True:
                    head = self._exact(sock, 7)
                    if head is None:
                        return
                    tid, _proto, length, unit = struct.unpack(">HHHB", head)
                    pdu = self._exact(sock, length - 1)
                    if pdu is None or len(pdu) < 5:
                        return
                    fc, addr, arg = struct.unpack(">BHH", pdu[:5])
                    with fake.lock:
                        fake.requests.append((fc, addr, arg))
                        silent = fake.silent
                        if fake.answer_limit is not None:
                            silent = silent or fake.answer_limit <= 0
                            fake.answer_limit -= 1
                        if fc in (3, 4):
                            table = fake.input if fc == 4 else fake.holding
                            words = [table.get(a, 0xFFFF) for a in range(addr, addr + arg)]
                            body = struct.pack(">BB", fc, 2 * arg) + struct.pack(f">{arg}H", *words)
                        else:
                            body = pdu
                    if silent:
                        continue
                    sock.sendall(struct.pack(">HHHB", tid, 0, len(body) + 1, unit) + body)

            @staticmethod
            def _exact(sock, n):
                data = b""
                while len(data) < n:
                    try:
                        part = sock.recv(n - len(data))
                    except OSError:
                        return None
                    if not part:
                        return None
                    data += part
                return data

        class TCPServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.server = TCPServer((host, port), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def set(self, values: dict) -> None:
        with self.lock:
            for key, value in values.items():
                reg = REGISTERS[key]
                table = self.input if reg.kind == "input" else self.holding
                for i, w in enumerate(encode(reg, value)):
                    table[reg.addr + i] = w

    def function_codes(self) -> set:
        with self.lock:
            return {r[0] for r in self.requests}

    def writes(self) -> list:
        with self.lock:
            return [r for r in self.requests if r[0] not in (3, 4)]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def main() -> int:
    p = argparse.ArgumentParser(description="Stand-in for a Sungrow SH-RT inverter (Modbus TCP, made-up values)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=1502)
    p.add_argument("--serial", default=SERIAL)
    args = p.parse_args()
    fake = FakeInverter(serial=args.serial, host=args.host, port=args.port)
    print(f"fake inverter {args.serial} listening on {args.host}:{fake.port}", flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    stop.wait()
    fake.close()
    print(f"requests: {len(fake.requests)}; function codes: {sorted(fake.function_codes())}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
