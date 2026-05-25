# ESP-NOW Pi Gateway

This project is a starting point for an `ESP-NOW <-> Raspberry Pi` gateway that is designed to stay small at the center and grow outward through separate endpoint files.

The core idea is:

- A `XIAO ESP32-C3` is plugged into the Pi over USB.
- The attached ESP handles all ESP-NOW radio traffic.
- A Python gateway on the Pi handles only transport, parsing, queueing, and dispatch.
- Endpoint logic lives in separate Python files like `ntp.py`, `ping.py`, and `log.py`.
- Remote ESP devices send requests such as `|req|abc123|ntp|now`.

## Why This Architecture

The Pi does not speak ESP-NOW directly in this design.

The split is:

- `ESP32-C3`: radio bridge
- `gateway.py`: serial ingest, request parsing, queueing, worker dispatch, responses
- `*.py endpoint files`: actual service logic

That keeps the gateway from turning into one huge script with dozens of `if endpoint == ...` branches.

## Hardware

Planned hosts:

- Raspberry Pi Zero W
- Raspberry Pi Zero 2 W
- Orange Pi 3

Radio bridge:

- Seeed XIAO ESP32-C3

Remote clients:

- ESP32-family devices using the same ESP-NOW payload format

## Repo Layout

Put the files in this structure:

```text
ESP-NOW_Pi_Gateway/
  firmware/
    espnow_serial_bridge/
      espnow_serial_bridge.ino
  python/
    endpoint_api.py
    gateway.py
    log.py
    ntp.py
    ping.py
  data/
    .gitkeep
  requirements.txt
  README.md
```

What each folder is for:

- `firmware/`: the Arduino sketch for the ESP attached to the Pi
- `python/`: the gateway plus one file per endpoint
- `data/`: runtime-created files like log output

## High-Level Flow

```text
[Remote ESP]
    |
    |  ESP-NOW request
    v
[Pi-attached XIAO ESP32-C3]
    |
    |  USB serial line: RX|src=...|payload=...
    v
[gateway.py]
    |
    |  parse -> ack -> queue
    v
[worker thread]
    |
    |  load endpoint module and run handle_request(...)
    v
[response queue]
    |
    |  USB serial line: TX|dst=...|payload=...
    v
[Pi-attached XIAO ESP32-C3]
    |
    |  ESP-NOW response
    v
[Remote ESP]
```

Queueing model:

```text
serial reader --> request queue --> worker 1 --> response queue --> sender
                              \--> worker 2
                              \--> worker 3
                              \--> worker 4
```

This matters because the serial reader can keep ingesting packets quickly instead of blocking on a slow endpoint.

## Python Endpoint Model

The gateway is intentionally not a monolith.

It only does these jobs:

- read requests from the attached ESP over serial
- parse the request format
- validate request IDs, endpoint names, and action names
- send a quick queue acknowledgement for modern requests
- place valid work on a queue
- load the matching endpoint module in `python/`
- send the endpoint result back to the requesting device

Endpoint naming rule:

- `|req|abc123|ntp|now` -> `python/ntp.py`
- `|req|q55|ping|now` -> `python/ping.py`
- `|req|l900|log|write|temp=72.1|battery=3.98` -> `python/log.py`

If the endpoint file does not exist, the gateway returns an error like:

```text
|resp|abc123|error|unknown_endpoint|endpoint=sql|action=query
```

Each endpoint module should expose:

```python
def handle_request(request, config):
    ...
```

The gateway passes:

- `request.request_id`
- `request.protocol`
- `request.endpoint`
- `request.action`
- `request.args`
- `request.raw_payload`
- `request.src_mac`

`config` currently provides:

- `config.local_tz`
- `config.data_dir`

## Protocol

### Recommended Request Format

Use request IDs for anything new:

```text
|req|request_id|endpoint|action|arg1|arg2|...
```

Example:

```text
|req|abc123|ntp|now
```

Another example:

```text
|req|log42|log|write|temp=72.4|humidity=48.0
```

### Queue ACK

When the gateway accepts a valid modern request, it sends an immediate acknowledgement:

```text
|ack|abc123|queued|endpoint=ntp|action=now
```

This only means the gateway accepted and queued the request.
It does not mean the endpoint finished yet.

### Success Response

Example `ntp` response:

```text
|resp|abc123|ntp|now|ok|unix=1779734096|unix_ms=1779734096123|iso_local=2026-05-25T07:34:56-05:00
```

Example `ping` response:

```text
|resp|q55|ping|now|ok|pong=1|gateway_epoch_ms=1779734096123
```

### Error Response

Examples:

```text
|resp|abc123|error|unknown_endpoint|endpoint=sql|action=query
|resp|abc123|error|bad_request|endpoint=ntp|action=now|message=ntp now takes no arguments
|resp|abc123|error|endpoint_failed|endpoint=sql|action=query
```

### Legacy Compatibility

The gateway still accepts the old format:

```text
|ntp|now
```

But legacy requests do not get the immediate `|ack|...|queued` reply, and the response format is older and less robust.
For new devices, use the `|req|request_id|...` format.

## Serial Protocol Between Pi And Attached ESP

The attached ESP and Python exchange line-based messages over USB serial.

ESP -> Pi:

```text
READY|mac=AA:BB:CC:DD:EE:FF|channel=1
RX|src=AA:BB:CC:DD:EE:FF|len=21|payload=|req|abc123|ntp|now
LOG|message text
ERR|message text
```

Pi -> ESP:

```text
TX|dst=AA:BB:CC:DD:EE:FF|payload=|ack|abc123|queued|endpoint=ntp|action=now
TX|dst=AA:BB:CC:DD:EE:FF|payload=|resp|abc123|ntp|now|ok|unix=1779734096|unix_ms=1779734096123|iso_local=2026-05-25T07:34:56-05:00
```

## Example Request Walkthrough

Here is the flow for:

```text
|req|abc123|ntp|now
```

1. A remote ESP sends the request over ESP-NOW.
2. The attached XIAO ESP32-C3 receives it and forwards it to the Pi over serial:

```text
RX|src=24:6F:28:12:34:56|len=21|payload=|req|abc123|ntp|now
```

3. `gateway.py` parses the request and validates:

- request ID: `abc123`
- endpoint: `ntp`
- action: `now`

4. The gateway immediately responds with:

```text
|ack|abc123|queued|endpoint=ntp|action=now
```

5. The gateway places the work on the request queue.
6. A worker thread loads `python/ntp.py`.
7. The worker calls `handle_request(request, config)`.
8. `ntp.py` creates a structured success result.
9. The gateway formats that result into:

```text
|resp|abc123|ntp|now|ok|unix=1779734096|unix_ms=1779734096123|iso_local=2026-05-25T07:34:56-05:00
```

10. The sender thread writes that response back to the bridge ESP over serial.
11. The bridge ESP sends it back to the requesting ESP over ESP-NOW.

## Built-In Example Endpoints

### `ntp.py`

Current action:

- `now`

Example request:

```text
|req|abc123|ntp|now
```

### `ping.py`

Current action:

- `now`

Example request:

```text
|req|q55|ping|now
```

### `log.py`

Current action:

- `write`

Example request:

```text
|req|log42|log|write|temp=72.4|humidity=48.0
```

This appends a line to:

```text
data/device_logs/gateway.log
```

## Adding A New Endpoint

To add something like `sql`, create:

```text
python/sql.py
```

Minimal example:

```python
from endpoint_api import error_response, ok_response


def handle_request(request, config):
    if request.action != "query":
        return error_response("unknown_action", "message=sql supports only query")

    if not request.args:
        return error_response("bad_request", "message=missing query")

    return ok_response("rows=0")
```

Then a device request like:

```text
|req|sql1|sql|query|select * from test
```

will be routed to that file automatically.

## Installation

### 1. Flash the Pi-attached ESP32-C3

Open:

- [firmware/espnow_serial_bridge/espnow_serial_bridge.ino](/Users/jonfrench/Library/Mobile%20Documents/com~apple~CloudDocs/Documents/CodingProjects/ESP-NOW_Pi_Gateway/firmware/espnow_serial_bridge/espnow_serial_bridge.ino)

Suggested Arduino IDE settings:

- Board: `XIAO_ESP32C3`
- USB CDC On Boot: `Enabled` if available
- Upload speed: default is fine

The sketch prints a `READY|...` line when it boots.

### 2. Put the files in the right folders

Make sure the repo looks like this:

```bash
mkdir -p firmware/espnow_serial_bridge python data
```

The Python endpoint files belong in `python/`.
The Arduino sketch belongs in `firmware/espnow_serial_bridge/`.

### 3. Create the Python environment

From the repo root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 4. Find the serial device

Examples:

- Raspberry Pi / Linux: `/dev/ttyACM0`
- Raspberry Pi / Linux: `/dev/ttyUSB0`
- macOS during development: `/dev/cu.usbmodem...`

### 5. Run the gateway

Basic:

```bash
python3 python/gateway.py --port /dev/ttyACM0
```

With explicit worker count and timezone:

```bash
python3 python/gateway.py --port /dev/ttyACM0 --baud 115200 --workers 4 --timezone local --data-dir data
```

Useful debug mode:

```bash
python3 python/gateway.py --port /dev/ttyACM0 --log-level DEBUG
```

## Robustness Notes

This version is stronger than the first draft because it now has:

- request IDs
- immediate queue acknowledgements for modern requests
- a request queue
- worker threads
- a separate sender path
- a shared endpoint contract
- structured success and error responses

It still has limits:

- ESP-NOW can still lose packets at the radio layer
- the bridge ESP still has finite RAM and one radio
- worker threads help with I/O and modest concurrency, but CPU-heavy Python endpoints can still become a bottleneck
- endpoint modules are cached after first load, so changing an endpoint file requires a gateway restart

## Recommendations

My recommendation for the next phase is:

1. Build the remote ESP client around the `|req|request_id|endpoint|action|...` format.
2. Treat `|ack|...|queued` as transport acceptance, not completion.
3. Wait for the later `|resp|...` packet to know the request actually finished.
4. Keep endpoint responses short enough to fit inside ESP-NOW safely.
5. Use `log.py` for fire-and-forget logging patterns and keep expensive work out of the request path when possible.
