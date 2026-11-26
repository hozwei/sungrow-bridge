<!--
  - SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
  - SPDX-License-Identifier: MIT
-->
# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). The HTTP API is versioned separately in its path (`/api/v1/`).

## [Unreleased]

## [1.1.0] - unreleased

First public release. The HTTP API (`/api/v1/`), the keys in `data`, the unique ids and the structure of the Home
Assistant configuration are the same as in 1.0.0.

### Added

- Container image `ghcr.io/hozwei/sungrow-bridge` for linux/amd64, linux/arm64 and linux/arm/v7, running as user
  10001 with a health check, SBOM, build provenance and a GitHub attestation; rebuilt weekly when the official base
  image `python:3.15-slim` changes.
- English entity names (default) next to the German ones (`BRIDGE_LANG=de`, the names of 1.0.0).
- `GET /api/v1/homeassistant.yaml`: the ready-made REST configuration, with `?lang=` and `?url=`.
- `?lang=` for `GET /api/v1/catalog`; `serial_source` and `language` in `GET /api/v1/status`.
- `SUNGROW_SERIAL` is optional: without it the serial number of the first connection is kept in the counter state
  and checked from then on.
- Commands `serve`, `once`, `ha-yaml`, `catalog` (also as the Markdown table in `docs/entities.md`), `healthcheck`,
  `version`; installable with pipx.

### Changed

- No built-in defaults for the inverter's address and serial number; `SUNGROW_HOST` is required.
- `BRIDGE_ALLOW` defaults to loopback and the private networks; loopback is always allowed.
- The counter state is kept in `counters.json`; a `zaehler.json` written by 1.0.0 is read once if `counters.json`
  does not exist yet.
- `TZ` defaults to UTC; a time zone that cannot be loaded falls back to UTC (with a note in the log and in the status)
  instead of a fixed Central European rule.
- Log and status texts are in English. `--ha-yaml URL` and `--version` still work.
- The Modbus client has no write code at all and refuses every function code other than 3 and 4.

## [1.0.0] - 2026-11-26

First version, used privately and not published.

[Unreleased]: https://github.com/hozwei/sungrow-bridge/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/hozwei/sungrow-bridge/releases/tag/v1.1.0
