#!/usr/bin/env python3
"""ESP-NOW gateway listener for a serial-attached ESP32-C3 bridge."""

from __future__ import annotations

import argparse
import importlib.util
import itertools
import logging
import queue
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

try:
    import serial
except ModuleNotFoundError:  # pragma: no cover - depends on local environment
    serial = None

from endpoint_api import EndpointRequest, EndpointResult, GatewayConfig, error_response


ENDPOINT_NAME_RE = re.compile(r"^[a-z0-9_]+$")
ACTION_NAME_RE = re.compile(r"^[a-z0-9_]+$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")


@dataclass
class IncomingFrame:
    src: str
    payload: str


@dataclass
class OutboundFrame:
    dst: str
    payload: str


class Gateway:
    def __init__(
        self,
        serial_port: Any,
        config: GatewayConfig,
        worker_count: int,
    ) -> None:
        self.serial_port = serial_port
        self.config = config
        self.worker_count = worker_count
        self.endpoint_dir = Path(__file__).resolve().parent
        self.request_queue: queue.Queue[EndpointRequest] = queue.Queue()
        self.response_queue: queue.Queue[OutboundFrame] = queue.Queue()
        self._module_cache: dict[str, ModuleType] = {}
        self._module_lock = threading.Lock()
        self._legacy_counter = itertools.count(1)
        self._workers: list[threading.Thread] = []
        self._sender_thread: threading.Thread | None = None

    def run(self) -> None:
        self._start_background_threads()
        logging.info("Gateway listener started with %s workers", self.worker_count)

        while True:
            raw_line = self.serial_port.readline()
            if not raw_line:
                continue

            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue

            self._handle_bridge_line(line)

    def _start_background_threads(self) -> None:
        self._sender_thread = threading.Thread(
            target=self._sender_loop,
            name="gateway-sender",
            daemon=True,
        )
        self._sender_thread.start()

        for index in range(self.worker_count):
            worker = threading.Thread(
                target=self._worker_loop,
                name=f"gateway-worker-{index + 1}",
                daemon=True,
            )
            worker.start()
            self._workers.append(worker)

    def _handle_bridge_line(self, line: str) -> None:
        if line.startswith("READY|"):
            logging.info("Bridge ready: %s", line)
            return

        if line.startswith("LOG|"):
            logging.info("Bridge log: %s", line[4:])
            return

        if line.startswith("ERR|"):
            logging.error("Bridge error: %s", line[4:])
            return

        if line.startswith("SENT|"):
            logging.debug("Bridge sent: %s", line)
            return

        if line.startswith("RX|"):
            incoming = self._parse_rx_line(line)
            if incoming is None:
                return

            request, immediate_response = self._parse_request(incoming)
            if immediate_response is not None:
                self.response_queue.put(OutboundFrame(dst=incoming.src, payload=immediate_response))
                return

            if request is None:
                return

            if request.protocol == "v2":
                self.response_queue.put(OutboundFrame(dst=request.src_mac, payload=self._format_ack(request)))

            self.request_queue.put(request)
            logging.info(
                "Queued request_id=%s endpoint=%s action=%s from %s",
                request.request_id,
                request.endpoint,
                request.action,
                request.src_mac,
            )
            return

        logging.warning("Unknown bridge line: %s", line)

    def _parse_rx_line(self, line: str) -> IncomingFrame | None:
        src = self._field_value(line, "src=")
        payload = self._payload_value(line)
        if not src or payload is None:
            logging.warning("Malformed RX line: %s", line)
            return None

        logging.info("Request from %s: %s", src, payload)
        return IncomingFrame(src=src, payload=payload)

    def _field_value(self, line: str, key: str) -> str | None:
        marker = line.find(key)
        if marker < 0:
            return None

        start = marker + len(key)
        next_sep = line.find("|", start)
        if next_sep < 0:
            return line[start:]
        return line[start:next_sep]

    def _payload_value(self, line: str) -> str | None:
        key = "payload="
        marker = line.find(key)
        if marker < 0:
            return None

        return line[marker + len(key):]

    def _parse_request(self, incoming: IncomingFrame) -> tuple[EndpointRequest | None, str | None]:
        parts = incoming.payload.split("|")
        if len(parts) < 3 or parts[0] != "":
            return None, self._format_parse_error(
                request_id="none",
                protocol="v2",
                endpoint="unknown",
                action="unknown",
                code="bad_request",
                fields=("message=expected pipe-delimited format",),
            )

        if parts[1].strip().lower() == "req":
            if len(parts) < 5:
                request_id = parts[2].strip() if len(parts) > 2 else "none"
                return None, self._format_parse_error(
                    request_id=request_id or "none",
                    protocol="v2",
                    endpoint="unknown",
                    action="unknown",
                    code="bad_request",
                    fields=("message=expected |req|request_id|endpoint|action|... format",),
                )

            protocol = "v2"
            request_id = parts[2].strip()
            endpoint = parts[3].strip().lower()
            action = parts[4].strip().lower()
            args = [part.strip() for part in parts[5:] if part.strip()]
        else:
            protocol = "legacy"
            request_id = f"legacy-{next(self._legacy_counter)}"
            endpoint = parts[1].strip().lower()
            action = parts[2].strip().lower()
            args = [part.strip() for part in parts[3:] if part.strip()]

        if protocol == "v2" and not REQUEST_ID_RE.match(request_id):
            return None, self._format_parse_error(
                request_id="none",
                protocol=protocol,
                endpoint=endpoint or "unknown",
                action=action or "unknown",
                code="bad_request",
                fields=("message=invalid request_id",),
            )

        if not endpoint:
            return None, self._format_parse_error(
                request_id=request_id,
                protocol=protocol,
                endpoint="unknown",
                action=action or "unknown",
                code="bad_request",
                fields=("message=missing endpoint",),
            )

        if not ENDPOINT_NAME_RE.match(endpoint):
            return None, self._format_parse_error(
                request_id=request_id,
                protocol=protocol,
                endpoint=endpoint,
                action=action or "unknown",
                code="bad_request",
                fields=("message=invalid endpoint name",),
            )

        if not action:
            return None, self._format_parse_error(
                request_id=request_id,
                protocol=protocol,
                endpoint=endpoint,
                action="unknown",
                code="bad_request",
                fields=("message=missing action",),
            )

        if not ACTION_NAME_RE.match(action):
            return None, self._format_parse_error(
                request_id=request_id,
                protocol=protocol,
                endpoint=endpoint,
                action=action,
                code="bad_request",
                fields=("message=invalid action name",),
            )

        request = EndpointRequest(
            request_id=request_id,
            protocol=protocol,
            endpoint=endpoint,
            action=action,
            args=args,
            raw_payload=incoming.payload,
            src_mac=incoming.src,
        )
        return request, None

    def _format_parse_error(
        self,
        request_id: str,
        protocol: str,
        endpoint: str,
        action: str,
        code: str,
        fields: tuple[str, ...],
    ) -> str:
        request = EndpointRequest(
            request_id=request_id,
            protocol=protocol,
            endpoint=endpoint,
            action=action,
            args=[],
            raw_payload="",
            src_mac="",
        )
        return self._format_result(request, error_response(code, *fields))

    def _worker_loop(self) -> None:
        while True:
            request = self.request_queue.get()
            try:
                result = self._process_request(request)
                payload = self._format_result(request, result)
                self.response_queue.put(OutboundFrame(dst=request.src_mac, payload=payload))
            finally:
                self.request_queue.task_done()

    def _process_request(self, request: EndpointRequest) -> EndpointResult:
        module = self._load_endpoint_module(request.endpoint)
        if module is None:
            return error_response("unknown_endpoint", f"endpoint={request.endpoint}")

        handler = getattr(module, "handle_request", None)
        if not callable(handler):
            logging.error("Endpoint module %s.py is missing handle_request", request.endpoint)
            return error_response("endpoint_invalid", f"endpoint={request.endpoint}")

        try:
            result = handler(request, self.config)
        except Exception:
            logging.exception("Endpoint %s failed", request.endpoint)
            return error_response("endpoint_failed", f"endpoint={request.endpoint}")

        if not isinstance(result, EndpointResult):
            logging.error("Endpoint %s returned an invalid result object", request.endpoint)
            return error_response("endpoint_invalid_response", f"endpoint={request.endpoint}")

        return result

    def _load_endpoint_module(self, endpoint: str) -> ModuleType | None:
        with self._module_lock:
            cached = self._module_cache.get(endpoint)
            if cached is not None:
                return cached

            module_path = self.endpoint_dir / f"{endpoint}.py"
            if not module_path.exists():
                logging.warning("No endpoint module found for %s", endpoint)
                return None

            try:
                spec = importlib.util.spec_from_file_location(f"gateway_endpoint_{endpoint}", module_path)
                if spec is None or spec.loader is None:
                    logging.error("Failed to build import spec for endpoint %s", endpoint)
                    return None

                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            except Exception:
                logging.exception("Failed to import endpoint module %s", endpoint)
                return None

            self._module_cache[endpoint] = module
            return module

    def _format_ack(self, request: EndpointRequest) -> str:
        return (
            f"|ack|{request.request_id}|queued"
            f"|endpoint={request.endpoint}"
            f"|action={request.action}"
        )

    def _format_result(self, request: EndpointRequest, result: EndpointResult) -> str:
        safe_fields = tuple(field.replace("\n", " ").replace("\r", " ") for field in result.fields)

        if request.protocol == "legacy":
            if result.status == "ok":
                base = f"|{request.endpoint}|{request.action}|ok"
                return base if not safe_fields else f"{base}|{'|'.join(safe_fields)}"

            base = f"|error|{result.error_code or 'endpoint_error'}"
            return base if not safe_fields else f"{base}|{'|'.join(safe_fields)}"

        if result.status == "ok":
            base = f"|resp|{request.request_id}|{request.endpoint}|{request.action}|ok"
            return base if not safe_fields else f"{base}|{'|'.join(safe_fields)}"

        error_fields = (
            f"endpoint={request.endpoint}",
            f"action={request.action}",
            *safe_fields,
        )
        base = f"|resp|{request.request_id}|error|{result.error_code or 'endpoint_error'}"
        return f"{base}|{'|'.join(error_fields)}"

    def _sender_loop(self) -> None:
        while True:
            outbound = self.response_queue.get()
            try:
                self._send_response(outbound.dst, outbound.payload)
            finally:
                self.response_queue.task_done()

    def _send_response(self, dst_mac: str, payload: str) -> None:
        line = f"TX|dst={dst_mac}|payload={payload}\n"
        logging.info("Response to %s: %s", dst_mac, payload)
        self.serial_port.write(line.encode("utf-8"))
        self.serial_port.flush()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ESP-NOW Pi gateway")
    parser.add_argument("--port", required=True, help="Serial device path, for example /dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=115200, help="Serial baud rate")
    parser.add_argument("--timezone", default="local", help="Timezone for local-time endpoints, for example local, UTC, or America/Chicago")
    parser.add_argument("--workers", type=int, default=4, help="Number of endpoint worker threads")
    parser.add_argument("--data-dir", default="data", help="Folder for endpoint data such as logs")
    parser.add_argument("--log-level", default="INFO", help="Logging level")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(threadName)s %(message)s",
    )

    repo_root = Path(__file__).resolve().parent.parent
    data_dir = (repo_root / args.data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    config = GatewayConfig.from_settings(args.timezone, data_dir)

    try:
        if serial is None:
            logging.error("Missing dependency: install pyserial with pip install -r requirements.txt")
            return 1

        with serial.Serial(args.port, args.baud, timeout=1) as serial_port:
            gateway = Gateway(serial_port, config, worker_count=args.workers)
            gateway.run()
    except KeyboardInterrupt:
        logging.info("Shutting down")
        return 0
    except Exception as exc:
        if serial is not None and isinstance(exc, serial.SerialException):
            logging.error("Serial error: %s", exc)
            return 1
        raise

    return 0


if __name__ == "__main__":
    sys.exit(main())
