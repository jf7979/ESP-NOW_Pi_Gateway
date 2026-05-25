"""Local time endpoint for the ESP-NOW gateway."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from endpoint_api import EndpointRequest, GatewayConfig, error_response, ok_response


def handle_request(request: EndpointRequest, config: GatewayConfig):
    if request.action != "now":
        return error_response("unknown_action", "message=ntp supports only now")

    if request.args:
        return error_response("bad_request", "message=ntp now takes no arguments")

    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(config.local_tz)
    unix_seconds = int(now_local.timestamp())
    unix_millis = int(time.time() * 1000)

    return ok_response(
        f"unix={unix_seconds}",
        f"unix_ms={unix_millis}",
        f"iso_local={now_local.isoformat()}",
    )
