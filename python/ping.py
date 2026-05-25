"""Simple health-check endpoint."""

from __future__ import annotations

import time

from endpoint_api import EndpointRequest, GatewayConfig, error_response, ok_response


def handle_request(request: EndpointRequest, config: GatewayConfig):
    if request.action != "now":
        return error_response("unknown_action", "message=ping supports only now")

    if request.args:
        return error_response("bad_request", "message=ping now takes no arguments")

    return ok_response(
        "pong=1",
        f"gateway_epoch_ms={int(time.time() * 1000)}",
    )
