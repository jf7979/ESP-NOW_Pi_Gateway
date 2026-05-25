"""Basic logging endpoint example."""

from __future__ import annotations

import threading
from datetime import datetime, timezone

from endpoint_api import EndpointRequest, GatewayConfig, error_response, ok_response


_log_lock = threading.Lock()


def handle_request(request: EndpointRequest, config: GatewayConfig):
    if request.action != "write":
        return error_response("unknown_action", "message=log supports only write")

    if not request.args:
        return error_response("bad_request", "message=log write requires at least one field")

    log_dir = config.data_dir / "device_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "gateway.log"

    timestamp = datetime.now(timezone.utc).astimezone(config.local_tz).isoformat()
    payload = " | ".join(request.args)
    line = f"{timestamp} src={request.src_mac} request_id={request.request_id} {payload}\n"

    with _log_lock:
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line)

    return ok_response("stored=1", f"log_file={log_path.name}")
