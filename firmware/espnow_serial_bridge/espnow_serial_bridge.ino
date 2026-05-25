#include <esp_now.h>
#include <WiFi.h>

namespace {
constexpr uint32_t kBaudRate = 115200;
constexpr size_t kMaxSerialLine = 300;
constexpr size_t kMaxPayload = ESP_NOW_MAX_DATA_LEN;

char serialLine[kMaxSerialLine];
size_t serialLineLen = 0;

String formatMac(const uint8_t *mac) {
  char buffer[18];
  snprintf(
      buffer,
      sizeof(buffer),
      "%02X:%02X:%02X:%02X:%02X:%02X",
      mac[0],
      mac[1],
      mac[2],
      mac[3],
      mac[4],
      mac[5]);
  return String(buffer);
}

bool parseMac(const String &value, uint8_t *outMac) {
  unsigned int bytes[6];
  const int matched = sscanf(
      value.c_str(),
      "%02x:%02x:%02x:%02x:%02x:%02x",
      &bytes[0],
      &bytes[1],
      &bytes[2],
      &bytes[3],
      &bytes[4],
      &bytes[5]);

  if (matched != 6) {
    return false;
  }

  for (size_t i = 0; i < 6; ++i) {
    outMac[i] = static_cast<uint8_t>(bytes[i]);
  }
  return true;
}

bool ensurePeer(const uint8_t *peerMac) {
  if (esp_now_is_peer_exist(peerMac)) {
    return true;
  }

  esp_now_peer_info_t peerInfo = {};
  memcpy(peerInfo.peer_addr, peerMac, 6);
  peerInfo.channel = 0;
  peerInfo.encrypt = false;

  return esp_now_add_peer(&peerInfo) == ESP_OK;
}

void emitLog(const String &message) {
  Serial.print("LOG|");
  Serial.println(message);
}

void emitError(const String &message) {
  Serial.print("ERR|");
  Serial.println(message);
}

void emitReady() {
  Serial.print("READY|mac=");
  Serial.print(WiFi.macAddress());
  Serial.print("|channel=");
  Serial.println(WiFi.channel());
}

void onDataSent(const uint8_t *macAddr, esp_now_send_status_t status) {
  Serial.print("SENT|dst=");
  Serial.print(formatMac(macAddr));
  Serial.print("|status=");
  Serial.println(status == ESP_NOW_SEND_SUCCESS ? "ok" : "fail");
}

void onDataRecv(const esp_now_recv_info_t *recvInfo, const uint8_t *data, int len) {
  char payload[kMaxPayload + 1];
  const size_t safeLen = len > static_cast<int>(kMaxPayload) ? kMaxPayload : static_cast<size_t>(len);
  memcpy(payload, data, safeLen);
  payload[safeLen] = '\0';

  Serial.print("RX|src=");
  Serial.print(formatMac(recvInfo->src_addr));
  Serial.print("|len=");
  Serial.print(safeLen);
  Serial.print("|payload=");
  Serial.println(payload);
}

void handleTxLine(const String &line) {
  if (!line.startsWith("TX|")) {
    emitError("unsupported command");
    return;
  }

  const int dstStart = line.indexOf("dst=");
  const int payloadStart = line.indexOf("|payload=");
  if (dstStart < 0 || payloadStart < 0 || payloadStart <= dstStart) {
    emitError("invalid TX line");
    return;
  }

  const String dstValue = line.substring(dstStart + 4, payloadStart);
  const String payloadValue = line.substring(payloadStart + 9);

  if (payloadValue.length() == 0) {
    emitError("empty payload");
    return;
  }

  if (payloadValue.length() > kMaxPayload) {
    emitError("payload too large for ESP-NOW");
    return;
  }

  uint8_t peerMac[6];
  if (!parseMac(dstValue, peerMac)) {
    emitError("invalid destination MAC");
    return;
  }

  if (!ensurePeer(peerMac)) {
    emitError("failed to add peer");
    return;
  }

  const esp_err_t result = esp_now_send(peerMac, reinterpret_cast<const uint8_t *>(payloadValue.c_str()), payloadValue.length());
  if (result != ESP_OK) {
    emitError("esp_now_send failed");
  }
}

void pollSerial() {
  while (Serial.available() > 0) {
    const char incoming = static_cast<char>(Serial.read());

    if (incoming == '\r') {
      continue;
    }

    if (incoming == '\n') {
      serialLine[serialLineLen] = '\0';
      const String line(serialLine);
      serialLineLen = 0;
      if (line.length() > 0) {
        handleTxLine(line);
      }
      continue;
    }

    if (serialLineLen + 1 >= kMaxSerialLine) {
      serialLineLen = 0;
      emitError("serial line too long");
      continue;
    }

    serialLine[serialLineLen++] = incoming;
  }
}
}  // namespace

void setup() {
  Serial.begin(kBaudRate);
  delay(1000);

  WiFi.mode(WIFI_STA);
  WiFi.disconnect();

  if (esp_now_init() != ESP_OK) {
    emitError("esp_now_init failed");
    return;
  }

  esp_now_register_send_cb(onDataSent);
  esp_now_register_recv_cb(onDataRecv);

  emitReady();
}

void loop() {
  pollSerial();
  delay(2);
}
