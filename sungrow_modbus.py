# SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
# SPDX-License-Identifier: MIT
"""Read-only Modbus TCP client and register map for Sungrow SH-RT hybrid inverters.

The client only reads. It sends function codes 3 (read holding registers) and 4 (read input
registers) and refuses everything else; there is no code to write. Every connection first reads
the serial number (input registers 4989 ff.) and stops if it is not the expected one.

Addresses are protocol addresses (zero based), as in the community register list
https://github.com/mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant; Sungrow's protocol document
counts one higher. 32-bit values come low word first. Observed on an SH10RT (LAN port; the WiNet-S
dongle answers the same way): every register below answers within a few milliseconds; 0xFFFF
(0x7FFF for signed values) means "not present on this model"; unknown addresses and requests for
more than 125 registers get no answer at all (timeout, no Modbus exception), and neither do the
firmware strings from 13249 on, which is why they are not in the map.

Standard library only (Python 3.11 or newer).
"""
from __future__ import annotations

import random
import re
import socket
import struct

HOST = re.compile(r"[A-Za-z0-9.:-]{1,253}")
SERIAL = re.compile(r"[A-Z0-9]{6,20}")
MAX_BLOCK = 100  # registers per request (the inverter accepts up to 125)
GAP = 16  # gap a request reads across (gaps read as 0xFFFF)
READ_FUNCTIONS = (3, 4)  # the only function codes this client sends

EXCEPTIONS = {1: "illegal function", 2: "illegal data address", 3: "illegal data value", 4: "device failure",
              6: "device busy", 10: "gateway path unavailable", 11: "gateway target failed to respond"}

ONOFF = {0xAA: "on", 0x55: "off"}
EMS = {0: "self_consumption", 2: "forced", 3: "external_ems", 4: "vpp", 8: "microgrid"}
FORCED = {0xCC: "stop", 0xAA: "charge", 0xBB: "discharge"}
LOAD_MODES = {0: "timing", 1: "on_off", 2: "power_optimization", 3: "disabled"}
START_STOP = {0xCF: "start", 0xCE: "stop"}
RUNNING = {0x0000: "Running", 0x0001: "Stop", 0x0002: "Key stop", 0x0004: "Emergency Stop", 0x0008: "Standby",
           0x0010: "Initial standby", 0x0014: "Microgrid Operation", 0x0020: "Starting", 0x0040: "Running",
           0x0041: "Off-grid Charge", 0x0080: "Derating Running", 0x0100: "Fault", 0x0200: "Update Failed",
           0x0400: "Running in maintain mode", 0x0800: "Running in forced mode", 0x1000: "Running (off-grid)",
           0x1111: "Uninitialized", 0x1200: "Initial standby", 0x1300: "Key stop", 0x1400: "Standby",
           0x1500: "Emergency Stop", 0x1600: "Starting", 0x1700: "AFCI self-test shutdown",
           0x1800: "Intelligent Station Building Status", 0x1900: "Safe Mode", 0x2000: "Open loop",
           0x2500: "Communicate fault", 0x2501: "Restarting", 0x4000: "Running in External EMS mode",
           0x4001: "Emergency Charging Operation", 0x5500: "Fault", 0x8000: "Stop", 0x8100: "Derating Running",
           0x8200: "Dispatch Running", 0x9100: "Warn Running"}
DEVICE_TYPES = {0x0E00: "SH5.0RT", 0x0E01: "SH6.0RT", 0x0E02: "SH8.0RT", 0x0E03: "SH10RT", 0x0E08: "SH5.0RT-V122",
                0x0E09: "SH6.0RT-V122", 0x0E0A: "SH8.0RT-V122", 0x0E0B: "SH10RT-V122", 0x0E0C: "SH5.0RT-V112",
                0x0E0D: "SH6.0RT-V112", 0x0E0E: "SH8.0RT-V112", 0x0E0F: "SH10RT-V112", 0x0E10: "SH5.0RT-20",
                0x0E11: "SH6.0RT-20", 0x0E12: "SH8.0RT-20", 0x0E13: "SH10RT-20"}
FLOW = {0x01: "pv", 0x02: "battery_charging", 0x04: "battery_discharging", 0x08: "load", 0x10: "exporting",
        0x20: "importing", 0x80: "load_negative"}
WIDTH = {"u16": 1, "s16": 1, "u32": 2, "s32": 2, "clock": 6}
NAN = {"u16": 0xFFFF, "s16": 0x7FFF, "u32": 0xFFFFFFFF, "s32": 0x7FFFFFFF}

_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁦-⁩﻿]")


def clean(value, limit: int = 300) -> str:
    """Text from a device: without control and direction characters, shortened."""
    text = _CONTROL.sub("", str(value if value is not None else "")).strip()
    return text if len(text) <= limit else text[:limit] + "…"


class ModbusError(Exception):
    """The inverter did not answer, answered wrongly, or is not the expected one."""


class Reg:
    """One register: kind (input or holding), protocol address, type, scale, unit, meaning, value names."""

    def __init__(self, key, kind, addr, typ, scale=1, unit="", desc="", enum=None):
        self.key, self.kind, self.addr, self.typ, self.scale, self.unit = key, kind, addr, typ, scale, unit
        self.desc, self.enum = desc, enum
        self.count = int(typ[3:]) if typ.startswith("str") else WIDTH[typ]


_W = "W"
_NA = " (not present on the tested SH10RT)"
REGISTERS = {r.key: r for r in [
    # Device
    Reg("firmware_1", "input", 2581, "str11", desc="Firmware version 1"),
    Reg("firmware_2", "input", 2596, "str11", desc="Firmware version 2"),
    Reg("firmware_3", "input", 2612, "str11", desc="Firmware version 3 (control board)"),
    Reg("firmware_battery", "input", 2628, "str11", desc="Battery firmware version"),
    Reg("protocol_version", "input", 4951, "u32", desc="Modbus protocol version"),
    Reg("arm_software", "input", 4953, "str15", desc="ARM software version"),
    Reg("dsp_software", "input", 4968, "str15", desc="DSP software version"),
    Reg("serial", "input", 4989, "str10", desc="Serial number of the inverter"),
    Reg("device_type", "input", 4999, "u16", desc="Device type", enum=DEVICE_TYPES),
    Reg("rated_power_w", "input", 5000, "u16", 100, _W, "Rated output power"),
    Reg("inverter_temperature_c", "input", 5007, "s16", 0.1, "°C", "Temperature inside the inverter"),
    Reg("running_state", "input", 12999, "u16", desc="Running state", enum=RUNNING),
    Reg("power_flow", "input", 13000, "u16", desc="Energy flow (bits: pv, battery_charging, battery_discharging, "
                                                   "load, exporting, importing)"),
    Reg("clock", "holding", 4999, "clock", desc="Inverter clock (local time, usually set through the WiNet-S)"),
    # PV
    Reg("mppt1_v", "input", 5010, "u16", 0.1, "V", "MPPT 1 voltage"),
    Reg("mppt1_a", "input", 5011, "u16", 0.1, "A", "MPPT 1 current"),
    Reg("mppt2_v", "input", 5012, "u16", 0.1, "V", "MPPT 2 voltage"),
    Reg("mppt2_a", "input", 5013, "u16", 0.1, "A", "MPPT 2 current"),
    Reg("mppt3_v", "input", 5014, "u16", 0.1, "V", "MPPT 3 voltage" + _NA),
    Reg("mppt3_a", "input", 5015, "u16", 0.1, "A", "MPPT 3 current" + _NA),
    Reg("mppt4_v", "input", 5114, "u16", 0.1, "V", "MPPT 4 voltage" + _NA),
    Reg("mppt4_a", "input", 5115, "u16", 0.1, "A", "MPPT 4 current" + _NA),
    Reg("dc_power_w", "input", 5016, "u32", 1, _W, "PV power (DC, all MPPTs)"),
    Reg("pv_today_kwh", "input", 13001, "u16", 0.1, "kWh", "PV yield today"),
    Reg("pv_total_kwh", "input", 13002, "u32", 0.1, "kWh", "PV yield total"),
    Reg("pv_export_today_kwh", "input", 13004, "u16", 0.1, "kWh", "PV energy exported today"),
    Reg("pv_export_total_kwh", "input", 13005, "u32", 0.1, "kWh", "PV energy exported total"),
    Reg("output_today_kwh", "input", 5002, "u16", 0.1, "kWh", "Output energy today (PV and battery discharge)"),
    Reg("output_total_kwh", "input", 5003, "u32", 0.1, "kWh", "Output energy total (PV and battery discharge)"),
    # Inverter AC side
    Reg("active_power_w", "input", 13033, "s32", 1, _W, "Active power of the inverter (AC)"),
    Reg("reactive_power_var", "input", 5032, "s32", 1, "var", "Reactive power"),
    Reg("power_factor", "input", 5034, "s16", 0.001, "", "Power factor"),
    Reg("phase_a_v", "input", 5018, "u16", 0.1, "V", "Phase A voltage (inverter)"),
    Reg("phase_b_v", "input", 5019, "u16", 0.1, "V", "Phase B voltage (inverter)"),
    Reg("phase_c_v", "input", 5020, "u16", 0.1, "V", "Phase C voltage (inverter)"),
    Reg("phase_a_a", "input", 13030, "s16", 0.1, "A", "Phase A current (inverter)"),
    Reg("phase_b_a", "input", 13031, "s16", 0.1, "A", "Phase B current (inverter)"),
    Reg("phase_c_a", "input", 13032, "s16", 0.1, "A", "Phase C current (inverter)"),
    Reg("grid_frequency_hz", "input", 5241, "u16", 0.01, "Hz", "Grid frequency"),
    # House and grid (meter)
    Reg("load_power_w", "input", 13007, "s32", 1, _W, "House load"),
    Reg("meter_power_w", "input", 5600, "s32", 1, _W, "Grid at the meter: + import, − export"),
    Reg("meter_phase_a_w", "input", 5602, "s32", 1, _W, "Grid phase A at the meter: + import, − export"),
    Reg("meter_phase_b_w", "input", 5604, "s32", 1, _W, "Grid phase B at the meter: + import, − export"),
    Reg("meter_phase_c_w", "input", 5606, "s32", 1, _W, "Grid phase C at the meter: + import, − export"),
    Reg("meter_phase_a_v", "input", 5740, "s16", 0.1, "V", "Phase A voltage at the meter"),
    Reg("meter_phase_b_v", "input", 5741, "s16", 0.1, "V", "Phase B voltage at the meter"),
    Reg("meter_phase_c_v", "input", 5742, "s16", 0.1, "V", "Phase C voltage at the meter"),
    Reg("meter_phase_a_a", "input", 5743, "u16", 0.01, "A", "Phase A current at the meter"),
    Reg("meter_phase_b_a", "input", 5744, "u16", 0.01, "A", "Phase B current at the meter"),
    Reg("meter_phase_c_a", "input", 5745, "u16", 0.01, "A", "Phase C current at the meter"),
    Reg("export_power_w", "input", 13009, "s32", 1, _W, "Export power: + export, − import"),
    Reg("import_today_kwh", "input", 13035, "u16", 0.1, "kWh", "Grid import today"),
    Reg("import_total_kwh", "input", 13036, "u32", 0.1, "kWh", "Grid import total"),
    Reg("export_today_kwh", "input", 13044, "u16", 0.1, "kWh", "Grid export today"),
    Reg("export_total_kwh", "input", 13045, "u32", 0.1, "kWh", "Grid export total"),
    Reg("direct_consumption_today_kwh", "input", 13016, "u16", 0.1, "kWh", "PV consumed directly today"),
    Reg("direct_consumption_total_kwh", "input", 13017, "u32", 0.1, "kWh", "PV consumed directly total"),
    Reg("export_limit_min_w", "input", 5621, "u16", 10, _W, "Smallest settable export limit"),
    Reg("export_limit_max_w", "input", 5622, "u16", 10, _W, "Largest settable export limit"),
    # Backup output
    Reg("backup_power_w", "input", 5725, "s32", 1, _W, "Power at the backup output"),
    Reg("backup_phase_a_w", "input", 5722, "s16", 1, _W, "Backup output phase A"),
    Reg("backup_phase_b_w", "input", 5723, "s16", 1, _W, "Backup output phase B"),
    Reg("backup_phase_c_w", "input", 5724, "s16", 1, _W, "Backup output phase C"),
    # Battery
    Reg("battery_soc_pct", "input", 13022, "u16", 0.1, "%", "Battery state of charge"),
    Reg("battery_soh_pct", "input", 13023, "u16", 0.1, "%", "Battery state of health"),
    Reg("battery_power_w", "input", 5213, "s32", 1, _W, "Battery power (direction: see power_flow)"),
    Reg("battery_voltage_v", "input", 13019, "u16", 0.1, "V", "Battery voltage"),
    Reg("battery_current_a", "input", 5630, "s16", 0.1, "A", "Battery current"),
    Reg("battery_temperature_c", "input", 13024, "s16", 0.1, "°C", "Battery temperature"),
    Reg("battery_capacity_kwh", "input", 5638, "u16", 0.01, "kWh", "Battery capacity"),
    Reg("bdc_rated_power_w", "input", 5627, "u16", 100, _W, "Rated power of the battery converter"),
    Reg("bms_max_charge_a", "input", 5634, "u16", 1, "A", "Highest charge current the battery allows"),
    Reg("bms_max_discharge_a", "input", 5635, "u16", 1, "A", "Highest discharge current the battery allows"),
    Reg("battery_charge_today_kwh", "input", 13039, "u16", 0.1, "kWh", "Battery charged today"),
    Reg("battery_charge_total_kwh", "input", 13040, "u32", 0.1, "kWh", "Battery charged total"),
    Reg("battery_charge_pv_today_kwh", "input", 13011, "u16", 0.1, "kWh", "Battery charged from PV today"),
    Reg("battery_charge_pv_total_kwh", "input", 13012, "u32", 0.1, "kWh", "Battery charged from PV total"),
    Reg("battery_discharge_today_kwh", "input", 13025, "u16", 0.1, "kWh", "Battery discharged today"),
    Reg("battery_discharge_total_kwh", "input", 13026, "u32", 0.1, "kWh", "Battery discharged total"),
    # Settings (holding registers; this client only reads them)
    Reg("ems_mode", "holding", 13049, "u16", desc="EMS mode: self_consumption (normal operation), forced (forced "
        "charge or discharge as set in forced_cmd), external_ems, vpp, microgrid", enum=EMS),
    Reg("forced_cmd", "holding", 13050, "u16", desc="Forced battery command (applies in EMS mode forced): charge "
        "(also from the grid), discharge or stop", enum=FORCED),
    Reg("forced_power_w", "holding", 13051, "u16", 1, _W, "Power for forced charge or discharge"),
    Reg("soc_max_pct", "holding", 13057, "u16", 0.1, "%", "Highest state of charge"),
    Reg("soc_min_pct", "holding", 13058, "u16", 0.1, "%", "Lowest state of charge (discharge limit)"),
    Reg("reserve_soc_pct", "holding", 13099, "u16", 1, "%", "Reserve for the backup output"),
    Reg("max_charge_power_w", "holding", 33046, "u16", 10, _W, "Highest charging power"),
    Reg("max_discharge_power_w", "holding", 33047, "u16", 10, _W, "Highest discharging power"),
    Reg("charge_start_power_w", "holding", 33148, "u16", 10, _W, "Charging starts above this surplus "
        "(undocumented)"),
    Reg("discharge_start_power_w", "holding", 33149, "u16", 10, _W, "Discharging starts above this demand "
        "(undocumented)"),
    Reg("load_adjustment", "holding", 13010, "u16", desc="Load control through the relay output (DO) on or off",
        enum=ONOFF),
    Reg("load_adjustment_mode", "holding", 13001, "u16", desc="Load control mode", enum=LOAD_MODES),
    Reg("export_limit", "holding", 13086, "u16", desc="Export limit on or off", enum=ONOFF),
    Reg("export_limit_w", "holding", 13073, "u16", 1, _W, "Export limit"),
    Reg("active_power_limit", "holding", 13088, "u16", desc="Active power limitation on or off" + _NA, enum=ONOFF),
    Reg("active_power_limit_pct", "holding", 13089, "u16", 0.1, "%", "Active power limitation" + _NA),
    Reg("backup_mode", "holding", 13074, "u16", desc="Backup (off-grid) function on or off", enum=ONOFF),
    Reg("start_stop", "holding", 12999, "u16", desc="Start or stop command (shows the last command)",
        enum=START_STOP),
    Reg("apl_shutdown_at_zero", "holding", 31212, "u16", desc="Shutdown when limited to zero (undocumented, values "
        "unknown)" + _NA),
]}


def decode(reg: Reg, words: list):
    """Value in units (number, name or text), or None (0xFFFF: not present on this model)."""
    if reg.typ.startswith("str"):
        text = b"".join(struct.pack(">H", w) for w in words).split(b"\0")[0].decode("latin-1")
        return clean(text, 40) or None
    if reg.typ == "clock":
        y, mo, d, h, mi, s = words
        return f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{s:02d}"
    raw = words[0] if reg.count == 1 else (words[1] << 16) | words[0]
    if raw == NAN[reg.typ]:
        return None
    if reg.typ.startswith("s") and raw >= 1 << (16 * reg.count - 1):
        raw -= 1 << (16 * reg.count)
    if reg.enum is not None:
        return reg.enum.get(raw, f"unknown 0x{raw:04X}")
    if reg.key == "power_flow":
        return [name for bit, name in FLOW.items() if raw & bit]
    if reg.scale >= 1:
        return raw * reg.scale
    return round(raw * reg.scale, -int(f"{reg.scale:e}".split("e")[1]))


def plan(regs: list) -> list:
    """Requests [(kind, start, count, [registers])]: numbers close together share a request; strings are read one
    by one (inside a block the inverter returned the firmware strings shifted by one word)."""
    blocks = []
    for r in sorted(regs, key=lambda r: (r.kind, r.addr)):
        b = blocks[-1] if blocks else None
        if b and b[0] == r.kind and r.addr - (b[1] + b[2]) <= GAP and r.addr + r.count - b[1] <= MAX_BLOCK and \
                not r.typ.startswith("str") and not b[3][0].typ.startswith("str"):
            b[2] = max(b[2], r.addr + r.count - b[1])
            b[3].append(r)
        else:
            blocks.append([r.kind, r.addr, r.count, [r]])
    return blocks


class Session:
    """One connection to the inverter (use it as a with block). Opening it reads the serial number: with an
    expected serial set on the inverter, any other device is refused. The serial read is kept in self.serial."""

    def __init__(self, inverter):
        self.inv = inverter
        self.sock = None
        self.serial = None
        self.tid = random.randrange(1, 0xFFFF)

    def __enter__(self):
        try:
            serial = decode(REGISTERS["serial"], self.read_words("input", 4989, 10))
        except BaseException:
            self.close()
            raise
        if not isinstance(serial, str) or not SERIAL.fullmatch(serial):
            self.close()
            raise ModbusError(f"The device at {self.inv.host} returned no valid serial number ({clean(serial, 20)!r}); "
                              "nothing read.")
        if self.inv.serial is not None and serial != self.inv.serial:
            self.close()
            raise ModbusError(f"The device at {self.inv.host} is not the inverter {self.inv.serial} (serial number "
                              f"{serial}); nothing read. Check the address and SUNGROW_SERIAL.")
        self.serial = serial
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def _exact(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            part = self.sock.recv(n - len(data))
            if not part:
                raise ConnectionError("connection closed")
            data += part
        return data

    def _request(self, pdu: bytes) -> bytes:
        """Send a PDU and return the answer PDU (checked: transaction id, protocol, unit, function)."""
        if not pdu or pdu[0] not in READ_FUNCTIONS:
            raise ModbusError(f"Refusing function code {pdu[0] if pdu else None}: this client only reads.")
        inv = self.inv
        try:
            if self.sock is None:
                self.sock = socket.create_connection((inv.host, inv.port), timeout=inv.timeout)
            self.tid = self.tid % 0xFFFF + 1
            self.sock.sendall(struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, inv.unit) + pdu)
            for _ in range(5):  # skip late answers to earlier requests
                tid, proto, length, unit = struct.unpack(">HHHB", self._exact(7))
                if proto != 0 or not 2 <= length <= 254:
                    raise ConnectionError("not a Modbus answer")
                body = self._exact(length - 1)
                if tid == self.tid:
                    break
            else:
                raise ConnectionError("answers do not match the requests")
        except TimeoutError:
            self.close()
            raise ModbusError(f"Inverter at {inv.host} does not answer (timeout after {inv.timeout} s; it reacts the "
                              "same way to addresses it does not know).") from None
        except (OSError, ConnectionError) as e:
            self.close()
            raise ModbusError(f"Inverter at {inv.host}:{inv.port} not reachable: {type(e).__name__}: {e}") from None
        if unit != inv.unit or body[0] & 0x7F != pdu[0]:
            self.close()
            raise ModbusError("Inverter: the answer does not match the request.")
        if body[0] & 0x80:
            code = body[1] if len(body) > 1 else 0
            raise ModbusError(f"Inverter refused: Modbus exception {code} ({EXCEPTIONS.get(code, 'unknown')}).")
        return body

    def read_words(self, kind: str, addr: int, count: int) -> list:
        if not 1 <= count <= 125 or not 0 <= addr <= 0xFFFF - count + 1:
            raise ModbusError("Modbus: 1 to 125 registers from address 0 to 65535.")
        body = self._request(struct.pack(">BHH", 4 if kind == "input" else 3, addr, count))
        # The byte count counts; some answers carry padding behind it (seen from address 2612 on)
        if len(body) < 2 + 2 * count or body[1] != 2 * count:
            self.close()
            raise ModbusError("Inverter: the answer has the wrong length.")
        return list(struct.unpack(f">{count}H", body[2:2 + 2 * count]))

    def read(self, regs: list) -> tuple:
        """({key: value}, {key: raw words}, [unreadable keys]); one request per block, one by one after an error."""
        values, raws, failed = {}, {}, []
        for kind, start, count, members in plan(regs):
            try:
                words = self.read_words(kind, start, count)
            except ModbusError:
                words = None
            for r in members:
                try:
                    part = words[r.addr - start:r.addr - start + r.count] if words else \
                        self.read_words(r.kind, r.addr, r.count)
                except ModbusError:
                    failed.append(r.key)
                    continue
                raws[r.key] = part
                values[r.key] = decode(r, part)
        return values, raws, failed


class Inverter:
    """Where the inverter is and which one it must be. serial None: any serial is accepted (the caller may pin the
    first one it sees by setting .serial)."""

    def __init__(self, host: str, port: int = 502, unit: int = 1, serial: str | None = None, timeout: int = 3):
        if not isinstance(host, str) or not HOST.fullmatch(host):
            raise ValueError("host: host name or IP address of the inverter")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("port must be a whole number from 1 to 65535")
        if isinstance(unit, bool) or not isinstance(unit, int) or not 0 <= unit <= 247:
            raise ValueError("unit must be a whole number from 0 to 247")
        if serial is not None and (not isinstance(serial, str) or not SERIAL.fullmatch(serial)):
            raise ValueError("serial: serial number of the inverter (6 to 20 capital letters and digits)")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 30:
            raise ValueError("timeout must be a whole number of seconds from 1 to 30")
        self.host, self.port, self.unit, self.serial, self.timeout = host, port, unit, serial, timeout

    def session(self) -> Session:
        return Session(self)
