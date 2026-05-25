"""Shared request, response, and config types for gateway endpoint modules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class EndpointRequest:
    request_id: str
    protocol: str
    endpoint: str
    action: str
    args: list[str]
    raw_payload: str
    src_mac: str


@dataclass(frozen=True)
class EndpointResult:
    status: str
    fields: tuple[str, ...]
    error_code: str | None = None


@dataclass(frozen=True)
class GatewayConfig:
    local_tz: tzinfo
    data_dir: Path

    @classmethod
    def from_settings(cls, tz_name: str, data_dir: Path) -> "GatewayConfig":
        if tz_name.lower() == "local":
            local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        elif tz_name.upper() == "UTC":
            local_tz = timezone.utc
        else:
            try:
                local_tz = ZoneInfo(tz_name)
            except ZoneInfoNotFoundError as exc:
                raise SystemExit(f"Unknown timezone: {tz_name}") from exc

        return cls(local_tz=local_tz, data_dir=data_dir)


def ok_response(*fields: str) -> EndpointResult:
    return EndpointResult(status="ok", fields=tuple(fields))


def error_response(code: str, *fields: str) -> EndpointResult:
    return EndpointResult(status="error", error_code=code, fields=tuple(fields))
