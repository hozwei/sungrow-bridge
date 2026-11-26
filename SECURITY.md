<!--
  - SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
  - SPDX-License-Identifier: MIT
-->
# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's private vulnerability reporting: open the repository's
**Security** tab and choose **Report a vulnerability**
([direct link](https://github.com/hozwei/sungrow-bridge/security/advisories/new)). Do not open a public issue for a
vulnerability.

Please include what is affected and the version or image tag, the steps to reproduce, and what an attacker gains.
You will get a confirmation, updates on the fix, and credit in the advisory unless you prefer otherwise.

## Scope

In scope: `sungrow_bridge.py`, `sungrow_modbus.py`, the container image and the workflows in `.github/workflows/`
that build and publish it, the example `compose.yaml` and the documentation. Especially welcome: any way to make the
bridge write to an inverter, to get past `BRIDGE_ALLOW`, or to make the Home Assistant configuration it generates do
something else than read the values.

Out of scope, please report to the respective project: vulnerabilities in the inverter, its firmware or the WiNet-S
dongle (Sungrow), in Home Assistant, in Python or in the official Python image; and the configuration of a particular
installation, for example a bridge whose port is forwarded to the internet.

## What the bridge does and does not protect

- It only reads: the Modbus client sends function codes 3 and 4 and nothing else.
- It has no login. Who can reach the port and is in `BRIDGE_ALLOW` can read all values; that is the design for a home
  network. Do not expose it to the internet.
- Modbus TCP itself has no authentication. Anyone in your network can talk to the inverter directly; the bridge does
  not change that.

## Supported versions

Only the newest release (image tag `1`) and the `main` branch are supported. Fixes come out in the next release, and
the weekly rebuild picks up fixes of the base image.
