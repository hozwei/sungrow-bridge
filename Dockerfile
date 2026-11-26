# syntax=docker/dockerfile:1
# SPDX-FileCopyrightText: 2026 The sungrow-bridge contributors
# SPDX-License-Identifier: MIT
#
# Image of sungrow-bridge: the official Python image plus two files of standard-library Python.
# No RUN in the final stage, so every platform builds without emulation. CI passes BASE_IMAGE pinned
# to a digest and BASE_DIGEST, which ends up in the label org.opencontainers.image.base.digest; the
# weekly rebuild compares it with the digest of the current base image.

ARG BASE_IMAGE=python:3.15-slim

# The program and state directories, prepared on the build machine (no emulation needed)
FROM --platform=$BUILDPLATFORM ${BASE_IMAGE} AS state
RUN mkdir -p /out/app /out/state

FROM ${BASE_IMAGE}
ARG BASE_DIGEST=""
LABEL org.opencontainers.image.title="sungrow-bridge" \
      org.opencontainers.image.description="Local, read-only bridge from a Sungrow SH-RT hybrid inverter (Modbus TCP) to Home Assistant (HTTP, JSON)" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/hozwei/sungrow-bridge" \
      org.opencontainers.image.documentation="https://github.com/hozwei/sungrow-bridge#readme" \
      org.opencontainers.image.base.name="docker.io/library/python:3.15-slim" \
      org.opencontainers.image.base.digest="${BASE_DIGEST}"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BRIDGE_STATE_DIR=/state
# /app first with 0755: a COPY --chmod into a missing directory would create it with the files' mode
COPY --from=state --chmod=0755 /out/app /app
COPY --chmod=0644 sungrow_bridge.py sungrow_modbus.py /app/
COPY --from=state --chown=10001:10001 --chmod=0700 /out/state /state
USER 10001:10001
VOLUME ["/state"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD ["python3", "-I", "/app/sungrow_bridge.py", "healthcheck"]
ENTRYPOINT ["python3", "-I", "/app/sungrow_bridge.py"]
CMD ["serve"]
