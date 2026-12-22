#include <Arduino.h>
#include <SPI.h>
#include <TFT_eSPI.h>
#include <Wire.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <XPowersLib.h>
#include <ArduinoJson.h>
#include <WebSocketsClient.h>
#include <driver/i2s.h>
#include <Preferences.h>

// --- Pin definitions ---
#define PMU_SDA   10
#define PMU_SCL   11
#define PMU_IRQ   21
#define TOUCH_SDA 39
#define TOUCH_SCL 40
#define TOUCH_ADDR 0x38
#define BL_PIN    45
#define MIC_SCK   44
#define MIC_DATA  47
#define I2S_PORT  I2S_NUM_0
#define SAMPLE_RATE   16000
#define MAX_RECORD_SECS 10
#define MAX_RECORD_BYTES (SAMPLE_RATE * 2 * MAX_RECORD_SECS)
#define SENSOR_INTERVAL 10000

// --- Hardware objects ---
TFT_eSPI tft = TFT_eSPI(240, 240);
XPowersPMU pmu;
WiFiClientSecure secureClient;
WebSocketsClient webSocket;
Preferences prefs;

// --- State machine ---
enum Mode { MODE_SETUP, MODE_OPERATIONAL };
enum Screen {
    SCR_SETUP_WIFI_SCAN, SCR_SETUP_PICKER, SCR_SETUP_TESTING,
    SCR_OP_HOME, SCR_OP_RECORDING, SCR_OP_THINKING,
    SCR_OP_RESPONSE, SCR_OP_NOTIFICATION, SCR_OP_DISCONNECTED
};
Mode currentMode = MODE_SETUP;
Screen currentScreen = SCR_SETUP_WIFI_SCAN;

// --- Private defaults: copy secrets.example.h to secrets.h (gitignored) ---
#if __has_include("secrets.h")
#include "secrets.h"
#else
#include "secrets.example.h"
#endif

// --- NVS config ---
String cfgSsid = "";
String cfgPass = "";
String cfgServerUrl = DEFAULT_SERVER_URL;
String deviceId = "";

// --- Fallback WiFi networks (tried in order if saved network fails) ---
struct WifiEntry { const char* ssid; const char* pass; };
const WifiEntry hardcodedNetworks[] = { WIFI_FALLBACK_NETWORKS };
const int hardcodedCount = sizeof(hardcodedNetworks) / sizeof(hardcodedNetworks[0]);

// --- Dynamic WiFi networks from server ---
#define MAX_SERVER_NETWORKS 16
struct DynWifiEntry { char ssid[64]; char pass[64]; };
DynWifiEntry serverNetworks[MAX_SERVER_NETWORKS];
int serverNetworkCount = 0;

// --- Operational state ---
String opMode = "assistant";
String opLanguage = "es";
bool wsConnected = false;
unsigned long wsReconnectDelay = 1000;
bool configReceived = false;
bool wasWsConnected = false;
bool wifiConnected = false;

// --- Recording state ---
bool isRecording = false;
uint8_t* audioBuf = nullptr;
size_t audioPos = 0;
unsigned long recordStartMs = 0;

// --- Response/notification display ---
String lastQuestion = "";
String lastAnswer = "";
String notifTitle = "";
String notifBody = "";
String notifPriority = "low";

// --- Timers ---
unsigned long lastSensorSend = 0;
unsigned long lastAnimFrame = 0;
bool animToggle = false;

// --- Hardware state ---
bool touchReady = false;
bool micReady = false;
bool hapticReady = false;

// --- Crown button ---
volatile bool crownPressed = false;
void IRAM_ATTR onPMUIRQ() { crownPressed = true; }

struct CrownEvent { bool shortPress; bool longPress; };
CrownEvent checkCrown() {
    CrownEvent ev = {false, false};
    if (!crownPressed) return ev;
    crownPressed = false;
    pmu.getIrqStatus();
    ev.shortPress = pmu.isPekeyShortPressIrq();
    ev.longPress = pmu.isPekeyLongPressIrq();
    pmu.clearIrqStatus();
    return ev;
}

// --- WiFi scan state ---
String scannedSSIDs[16];
int scannedCount = 0;
int wifiScrollOffset = 0;
String selectedSSID = "";

// --- Picker state ---
const char* CHARSETS[] = {
    "abcdefghijklmnopqrstuvwxyz ",
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ ",
    "0123456789",
    ".,;:!?-_'\"@#$%&/\\()[]{}=+*<>~^`|"
};
const char* CHARSET_LABELS[] = {"abc", "ABC", "123", "#&+"};
const int NUM_CHARSETS = 4;
int currentCharset = 0;
int pickerIndex = 0;
String pickerText = "";
int pickerMaxLen = 64;
typedef void (*PickerCallback)(const String&);
PickerCallback pickerDone = nullptr;
const char* pickerTitle = "";

int charsetLen() { return strlen(CHARSETS[currentCharset]); }
char currentChar() { return CHARSETS[currentCharset][pickerIndex]; }
char charAtOffset(int offset) {
    int len = charsetLen();
    int idx = (pickerIndex + offset + len) % len;
    return CHARSETS[currentCharset][idx];
}

// --- Forward declarations ---
void drawHomeScreen();
void enterSetup();
void enterOperational();
void sendHello();
void sendAction(const char* action);

// =============================================
// HARDWARE INIT (unchanged)
// =============================================

#define DRV2605_ADDR 0x5A

void drvWrite(uint8_t reg, uint8_t val) {
    Wire.beginTransmission(DRV2605_ADDR);
    Wire.write(reg);
    Wire.write(val);
    Wire.endTransmission();
}

void vibrate(uint8_t effect = 15, uint8_t count = 1) {
    if (!hapticReady) return;
    drvWrite(0x01, 0x00);
    for (uint8_t i = 0; i < count && i < 4; i++)
        drvWrite(0x04 + i, effect);
    drvWrite(0x04 + count, 0);
    drvWrite(0x0C, 0x01);
}

void initHaptic() {
    Wire.beginTransmission(DRV2605_ADDR);
    if (Wire.endTransmission() != 0) return;
    drvWrite(0x01, 0x00);
    drvWrite(0x1A, 0x36);
    drvWrite(0x03, 0x01);
    drvWrite(0x04, 15);
    drvWrite(0x05, 0);
    hapticReady = true;
}

void initPMU() {
    Wire.begin(PMU_SDA, PMU_SCL);
    if (!pmu.begin(Wire, AXP2101_SLAVE_ADDRESS, PMU_SDA, PMU_SCL)) return;
    pmu.setALDO2Voltage(3300); pmu.enableALDO2();
    pmu.setALDO3Voltage(3300); pmu.enableALDO3();
    pmu.setBLDO2Voltage(3300); pmu.enableBLDO2();

    pmu.setPowerKeyPressOffTime(XPOWERS_POWEROFF_10S);
    pmu.disableIRQ(XPOWERS_AXP2101_ALL_IRQ);
    pmu.enableIRQ(XPOWERS_AXP2101_PKEY_SHORT_IRQ | XPOWERS_AXP2101_PKEY_LONG_IRQ);
    pmu.clearIrqStatus();

    pinMode(PMU_IRQ, INPUT_PULLUP);
    attachInterrupt(PMU_IRQ, onPMUIRQ, FALLING);
}

void initMic() {
    i2s_config_t cfg = {};
    cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX | I2S_MODE_PDM);
    cfg.sample_rate = SAMPLE_RATE;
    cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
    cfg.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT;
    cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
    cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
    cfg.dma_buf_count = 4; cfg.dma_buf_len = 1024;
    i2s_pin_config_t pins = {};
    pins.bck_io_num = I2S_PIN_NO_CHANGE;
    pins.ws_io_num = MIC_SCK;
    pins.data_in_num = MIC_DATA;
    pins.data_out_num = I2S_PIN_NO_CHANGE;
    micReady = (i2s_driver_install(I2S_PORT, &cfg, 0, NULL) == ESP_OK &&
                i2s_set_pin(I2S_PORT, &pins) == ESP_OK);
}

// =============================================
// LOW-LEVEL UTILS
// =============================================

bool readTouch(uint16_t* x, uint16_t* y) {
    if (!touchReady) return false;
    Wire1.beginTransmission(TOUCH_ADDR);
    Wire1.write(0x02);
    if (Wire1.endTransmission() != 0) return false;
    Wire1.requestFrom((uint8_t)TOUCH_ADDR, (uint8_t)5);
    if (Wire1.available() < 5) return false;
    uint8_t n = Wire1.read() & 0x0F;
    if (n == 0) return false;
    uint8_t xH = Wire1.read(), xL = Wire1.read();
    uint8_t yH = Wire1.read(), yL = Wire1.read();
    *x = ((xH & 0x0F) << 8) | xL;
    *y = ((yH & 0x0F) << 8) | yL;
    return true;
}

void waitRelease() {
    uint16_t x, y;
    while (readTouch(&x, &y)) delay(30);
    delay(80);
}

void writeWavHeader(uint8_t* buf, uint32_t dataSize) {
    uint32_t fileSize = dataSize + 36;
    uint16_t ch = 1, bps = 16, fmt = 1;
    uint32_t br = SAMPLE_RATE * 2, sr = SAMPLE_RATE, fs = 16;
    uint16_t ba = 2;
    memcpy(buf,"RIFF",4); memcpy(buf+4,&fileSize,4);
    memcpy(buf+8,"WAVE",4); memcpy(buf+12,"fmt ",4);
    memcpy(buf+16,&fs,4); memcpy(buf+20,&fmt,2);
    memcpy(buf+22,&ch,2); memcpy(buf+24,&sr,4);
    memcpy(buf+28,&br,4); memcpy(buf+32,&ba,2);
    memcpy(buf+34,&bps,2); memcpy(buf+36,"data",4);
    memcpy(buf+40,&dataSize,4);
}

void drawWrappedText(const char* text, int x, int y, int maxW, int font) {
    tft.setTextFont(font);
    int charW = (font >= 4) ? 14 : 7;
    int lineH = (font >= 4) ? 28 : 18;
    int cx = x, cy = y;
    tft.setCursor(cx, cy);
    for (int i = 0; text[i] && cy < 240 - lineH; i++) {
        if (text[i] == '\n' || cx + charW > x + maxW) {
            cx = x; cy += lineH;
            tft.setCursor(cx, cy);
            if (text[i] == '\n') continue;
        }
        tft.print(text[i]);
        cx += charW;
    }
}

// =============================================
// NVS CONFIG
// =============================================

void loadConfig() {
    prefs.begin("openwear", true);
    cfgSsid = prefs.getString("wifi_ssid", "");
    cfgPass = prefs.getString("wifi_pass", "");
    cfgServerUrl = prefs.getString("server_url", DEFAULT_SERVER_URL);
    String wifiJson = prefs.getString("wifi_nets", "[]");
    prefs.end();

    // Load server networks from NVS
    JsonDocument wdoc;
    if (!deserializeJson(wdoc, wifiJson)) {
        serverNetworkCount = 0;
        for (JsonObject n : wdoc.as<JsonArray>()) {
            if (serverNetworkCount >= MAX_SERVER_NETWORKS) break;
            strlcpy(serverNetworks[serverNetworkCount].ssid, n["ssid"] | "", 64);
            strlcpy(serverNetworks[serverNetworkCount].pass, n["pass"] | "", 64);
            serverNetworkCount++;
        }
        Serial.printf("[NVS] Loaded %d server WiFi networks\n", serverNetworkCount);
    }
}

void saveConfig() {
    prefs.begin("openwear", false);
    prefs.putString("wifi_ssid", cfgSsid);
    prefs.putString("wifi_pass", cfgPass);
    prefs.putString("server_url", cfgServerUrl);
    prefs.end();
}

String generateDeviceId() {
    uint8_t mac[6];
    WiFi.macAddress(mac);
    char id[16];
    snprintf(id, sizeof(id), "watch_%02X%02X%02X", mac[3], mac[4], mac[5]);
    return String(id);
}

// =============================================
// PICKER (reused from original)
// =============================================

void drawPickerWheel() {
    tft.fillRect(0, 44, 240, 148, TFT_BLACK);
    char buf[2] = {0, 0};
    buf[0] = charAtOffset(-2);
    tft.setTextColor(0x2104, TFT_BLACK);
    tft.drawCentreString(buf, 120, 50, 2);
    buf[0] = charAtOffset(-1);
    tft.setTextColor(0x6B4D, TFT_BLACK);
    tft.drawCentreString(buf, 120, 68, 4);
    buf[0] = currentChar();
    tft.setTextSize(3);
    tft.setTextColor(TFT_GREEN);
    tft.drawCentreString(buf, 120, 99, 2);
    tft.setTextSize(1);
    buf[0] = charAtOffset(1);
    tft.setTextColor(0x6B4D, TFT_BLACK);
    tft.drawCentreString(buf, 120, 148, 4);
    buf[0] = charAtOffset(2);
    tft.setTextColor(0x2104, TFT_BLACK);
    tft.drawCentreString(buf, 120, 170, 2);
}

void drawPickerText() {
    tft.fillRect(0, 20, 240, 22, 0x0841);
    tft.setTextFont(2);
    tft.setTextColor(TFT_WHITE, 0x0841);
    tft.setCursor(5, 22);
    String d = pickerText + "_";
    if (d.length() > 28) d = "..." + d.substring(d.length() - 25);
    tft.print(d);
}

void drawPickerButtons() {
    int y = 192;
    tft.fillRoundRect(5, y, 50, 44, 4, TFT_DARKGREY);
    tft.setTextColor(TFT_WHITE, TFT_DARKGREY);
    tft.drawCentreString("Back", 30, y + 14, 2);

    tft.fillRoundRect(60, y, 50, 44, 4, TFT_NAVY);
    tft.setTextColor(TFT_CYAN, TFT_NAVY);
    tft.drawCentreString(CHARSET_LABELS[currentCharset], 85, y + 14, 2);

    tft.fillRoundRect(115, y, 55, 44, 4, TFT_RED);
    tft.setTextColor(TFT_WHITE, TFT_RED);
    tft.drawCentreString("Del", 142, y + 14, 2);

    tft.fillRoundRect(175, y, 60, 44, 4, TFT_DARKGREEN);
    tft.setTextColor(TFT_WHITE, TFT_DARKGREEN);
    tft.drawCentreString("Enviar", 205, y + 8, 2);
}

void drawPicker() {
    tft.fillScreen(TFT_BLACK);
    tft.setTextFont(2);
    tft.setTextColor(TFT_CYAN, TFT_BLACK);
    tft.setCursor(5, 2);
    tft.print(pickerTitle);
    drawPickerText();
    drawPickerWheel();
    drawPickerButtons();
}

void openPicker(const char* title, PickerCallback callback, int maxLen = 64, const String& prefill = "") {
    pickerTitle = title;
    pickerDone = callback;
    pickerMaxLen = maxLen;
    pickerText = prefill;
    pickerIndex = 0;
    currentCharset = 0;
    currentScreen = SCR_SETUP_PICKER;
    drawPicker();
}

void handlePicker(uint16_t tx, uint16_t ty) {
    if (ty >= 190) {
        if (tx < 55) {
            enterSetup();
        } else if (tx < 112) {
            currentCharset = (currentCharset + 1) % NUM_CHARSETS;
            pickerIndex = 0;
            drawPickerWheel();
            drawPickerButtons();
        } else if (tx < 172) {
            if (pickerText.length() > 0) {
                pickerText.remove(pickerText.length() - 1);
                drawPickerText();
            }
        } else {
            if (pickerDone && pickerText.length() > 0) {
                pickerDone(pickerText);
            }
        }
        return;
    }
    if (ty >= 44 && ty < 190) {
        if (ty < 115) {
            pickerIndex = (pickerIndex - 1 + charsetLen()) % charsetLen();
        } else {
            pickerIndex = (pickerIndex + 1) % charsetLen();
        }
        drawPickerWheel();
    }
}

void handlePickerCrown() {
    if ((int)pickerText.length() < pickerMaxLen) {
        pickerText += currentChar();
        drawPickerText();
    }
}

// =============================================
// WIFI SCANNER (reused, modified callbacks)
// =============================================

void onSetupWifiPassword(const String& password);

void drawWifiScan() {
    tft.fillScreen(TFT_BLACK);
    tft.setTextFont(2);
    tft.setTextColor(TFT_CYAN, TFT_BLACK);
    tft.setCursor(5, 5);
    tft.printf("WiFi (%d)", scannedCount);

    int maxVis = 5;
    for (int i = 0; i < maxVis && (i + wifiScrollOffset) < scannedCount; i++) {
        int idx = i + wifiScrollOffset;
        int y = 28 + i * 36;
        int32_t rssi = WiFi.RSSI(idx);
        uint16_t color = rssi > -60 ? TFT_DARKGREEN : (rssi > -75 ? 0x4208 : TFT_DARKGREY);
        tft.fillRoundRect(5, y, 230, 32, 4, color);
        tft.setTextColor(TFT_WHITE, color);
        tft.setTextFont(2);
        tft.setCursor(10, y + 4);
        String name = scannedSSIDs[idx];
        if (name.length() > 20) name = name.substring(0, 17) + "...";
        tft.print(name);
        tft.setCursor(10, y + 18);
        tft.setTextColor(0xBDF7, color);
        tft.printf("%ddBm %s", rssi, WiFi.encryptionType(idx) == WIFI_AUTH_OPEN ? "open" : "lock");
    }

    int navY = 214;
    tft.fillRoundRect(5, navY, 55, 24, 4, TFT_DARKGREY);
    tft.setTextColor(TFT_WHITE, TFT_DARKGREY);
    tft.drawCentreString("Back", 32, navY + 5, 2);

    if (wifiScrollOffset > 0) {
        tft.fillRoundRect(70, navY, 50, 24, 4, TFT_BLUE);
        tft.setTextColor(TFT_WHITE, TFT_BLUE);
        tft.drawCentreString("Up", 95, navY + 5, 2);
    }
    if (wifiScrollOffset + maxVis < scannedCount) {
        tft.fillRoundRect(130, navY, 55, 24, 4, TFT_BLUE);
        tft.setTextColor(TFT_WHITE, TFT_BLUE);
        tft.drawCentreString("Down", 157, navY + 5, 2);
    }
    tft.fillRoundRect(190, navY, 45, 24, 4, TFT_PURPLE);
    tft.setTextColor(TFT_WHITE, TFT_PURPLE);
    tft.drawCentreString("Re", 212, navY + 5, 2);
}

void handleWifiScan(uint16_t tx, uint16_t ty) {
    int navY = 214;
    if (ty >= navY) {
        if (tx < 62) {
            // Back does nothing in setup — we're already at the start
        }
        else if (tx < 125 && wifiScrollOffset > 0) { wifiScrollOffset--; drawWifiScan(); }
        else if (tx < 185 && wifiScrollOffset + 5 < scannedCount) { wifiScrollOffset++; drawWifiScan(); }
        else if (tx >= 185) {
            tft.fillScreen(TFT_BLACK);
            tft.setTextColor(TFT_YELLOW, TFT_BLACK);
            tft.setCursor(5, 110); tft.print("Scanning...");
            int n = WiFi.scanNetworks();
            scannedCount = min(n, 16);
            for (int i = 0; i < scannedCount; i++) scannedSSIDs[i] = WiFi.SSID(i);
            wifiScrollOffset = 0;
            drawWifiScan();
        }
        return;
    }
    for (int i = 0; i < 5; i++) {
        int idx = i + wifiScrollOffset;
        if (idx >= scannedCount) break;
        int y = 28 + i * 36;
        if (ty >= y && ty < y + 32) {
            selectedSSID = scannedSSIDs[idx];
            if (WiFi.encryptionType(idx) == WIFI_AUTH_OPEN) {
                onSetupWifiPassword("");
            } else {
                // Check if we already have the password
                String knownPass = "";
                for (int k = 0; k < serverNetworkCount && knownPass.isEmpty(); k++)
                    if (selectedSSID == serverNetworks[k].ssid) knownPass = serverNetworks[k].pass;
                for (int k = 0; k < hardcodedCount && knownPass.isEmpty(); k++)
                    if (selectedSSID == hardcodedNetworks[k].ssid) knownPass = hardcodedNetworks[k].pass;
                if (knownPass.length() > 0)
                    onSetupWifiPassword(knownPass);
                else
                    openPicker("Password:", onSetupWifiPassword, 63);
            }
            return;
        }
    }
}

// =============================================
// SETUP MODE
// =============================================

void onSetupServerUrl(const String& url);

void onSetupWifiPassword(const String& password) {
    cfgSsid = selectedSSID;
    cfgPass = password;
    openPicker("Server:", onSetupServerUrl, 128, cfgServerUrl);
}

void onSetupServerUrl(const String& url) {
    cfgServerUrl = url;
    currentScreen = SCR_SETUP_TESTING;

    tft.fillScreen(TFT_BLACK);
    tft.setTextFont(2);
    tft.setTextColor(TFT_YELLOW, TFT_BLACK);
    tft.drawCentreString("Connecting...", 120, 60, 2);
    tft.setTextColor(0x6B4D, TFT_BLACK);
    tft.drawCentreString(cfgSsid.c_str(), 120, 90, 2);

    WiFi.disconnect(); delay(100);
    if (cfgPass.length() > 0)
        WiFi.begin(cfgSsid.c_str(), cfgPass.c_str());
    else
        WiFi.begin(cfgSsid.c_str());

    for (int i = 0; i < 20; i++) {
        if (WiFi.status() == WL_CONNECTED) break;
        delay(500);
    }
    wifiConnected = (WiFi.status() == WL_CONNECTED);

    if (!wifiConnected) {
        tft.fillScreen(TFT_BLACK);
        tft.setTextColor(TFT_RED, TFT_BLACK);
        tft.drawCentreString("WiFi failed", 120, 80, 4);
        tft.setTextColor(0x6B4D, TFT_BLACK);
        tft.drawCentreString("Tap to retry", 120, 140, 2);
        return;
    }

    tft.setTextColor(TFT_GREEN, TFT_BLACK);
    tft.drawCentreString("WiFi OK", 120, 120, 2);
    tft.setTextColor(TFT_YELLOW, TFT_BLACK);
    tft.drawCentreString("WebSocket...", 120, 150, 2);

    webSocket.beginSSL(cfgServerUrl.c_str(), 443, "/ws/watch");
    webSocket.onEvent([](WStype_t type, uint8_t* payload, size_t length) {
        // Handled by main onWebSocketEvent after setup
        if (type == WStype_CONNECTED) wsConnected = true;
        if (type == WStype_DISCONNECTED) wsConnected = false;
    });
    webSocket.setReconnectInterval(wsReconnectDelay);
    webSocket.enableHeartbeat(30000, 10000, 2);

    unsigned long wsStart = millis();
    while (!wsConnected && millis() - wsStart < 5000) {
        webSocket.loop();
        delay(50);
    }

    if (wsConnected) {
        saveConfig();
        tft.setTextColor(TFT_GREEN, TFT_BLACK);
        tft.drawCentreString("Connected!", 120, 180, 2);
        delay(800);
        enterOperational();
    } else {
        tft.fillScreen(TFT_BLACK);
        tft.setTextColor(TFT_RED, TFT_BLACK);
        tft.drawCentreString("WS failed", 120, 80, 4);
        tft.setTextColor(0x6B4D, TFT_BLACK);
        tft.drawCentreString(cfgServerUrl.c_str(), 120, 120, 2);
        tft.drawCentreString("Tap to retry", 120, 160, 2);
    }
}

void doWifiScan() {
    tft.fillScreen(TFT_BLACK);
    tft.setTextFont(2);
    tft.setTextColor(TFT_YELLOW, TFT_BLACK);
    tft.setCursor(5, 110); tft.print("Scanning WiFi...");
    int n = WiFi.scanNetworks();
    scannedCount = min(n, 16);
    for (int i = 0; i < scannedCount; i++) scannedSSIDs[i] = WiFi.SSID(i);
    wifiScrollOffset = 0;
    currentScreen = SCR_SETUP_WIFI_SCAN;
    drawWifiScan();
}

void enterSetup() {
    currentMode = MODE_SETUP;
    isRecording = false;
    WiFi.disconnect();
    wsConnected = false;
    wasWsConnected = false;
    wifiConnected = false;
    doWifiScan();
}

void loopSetup() {
    CrownEvent ce = checkCrown();
    if (ce.shortPress && currentScreen == SCR_SETUP_PICKER) {
        handlePickerCrown();
    }

    uint16_t tx, ty;
    if (readTouch(&tx, &ty)) {
        switch (currentScreen) {
            case SCR_SETUP_WIFI_SCAN:
                handleWifiScan(tx, ty);
                break;
            case SCR_SETUP_PICKER:
                handlePicker(tx, ty);
                break;
            case SCR_SETUP_TESTING:
                // Tap to retry
                enterSetup();
                break;
            default: break;
        }
        waitRelease();
    }
}

// =============================================
// OPERATIONAL MODE SCREENS
// =============================================

void drawAssistantHome() {
    tft.fillScreen(TFT_BLACK);

    // Time
    unsigned long secs = millis() / 1000;
    int h = (secs / 3600) % 24;
    int m = (secs / 60) % 60;
    char timeStr[6];
    snprintf(timeStr, sizeof(timeStr), "%02d:%02d", h, m);
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    tft.drawCentreString(timeStr, 120, 25, 7);

    // Mic icon
    tft.fillRoundRect(108, 110, 24, 35, 12, 0x4208);
    tft.drawCircle(120, 145, 20, 0x4208);
    tft.drawFastVLine(120, 165, 12, 0x4208);
    tft.drawFastHLine(110, 177, 20, 0x4208);

    // "Tap to talk"
    tft.setTextColor(0x6B4D, TFT_BLACK);
    tft.drawCentreString("Tap to talk", 120, 200, 2);
}

void drawRestaurantHome() {
    tft.fillScreen(TFT_BLACK);

    unsigned long secs = millis() / 1000;
    int h = (secs / 3600) % 24;
    int m = (secs / 60) % 60;
    char timeStr[6];
    snprintf(timeStr, sizeof(timeStr), "%02d:%02d", h, m);
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    tft.drawCentreString(timeStr, 120, 25, 7);

    tft.setTextColor(TFT_GREEN, TFT_BLACK);
    tft.drawCentreString("READY", 120, 110, 4);

    tft.setTextColor(0x6B4D, TFT_BLACK);
    tft.drawCentreString("Waiting for alerts...", 120, 170, 2);
}

void drawHomeScreen() {
    currentScreen = SCR_OP_HOME;
    if (opMode == "restaurant") {
        drawRestaurantHome();
    } else {
        drawAssistantHome();
    }
}

void drawRecordingScreen() {
    currentScreen = SCR_OP_RECORDING;
    tft.fillScreen(TFT_BLACK);
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    tft.drawCentreString("Listening...", 120, 90, 4);
    tft.fillCircle(120, 150, 15, TFT_RED);
    animToggle = true;
}

void drawThinkingScreen() {
    currentScreen = SCR_OP_THINKING;
    tft.fillScreen(TFT_BLACK);
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    tft.drawCentreString("Processing...", 120, 100, 4);
    animToggle = false;
}

void drawResponseScreen() {
    currentScreen = SCR_OP_RESPONSE;
    tft.fillScreen(TFT_BLACK);

    // Question (small gray)
    tft.setTextColor(0x6B4D, TFT_BLACK);
    drawWrappedText(lastQuestion.c_str(), 10, 10, 220, 2);

    // Answer (large white)
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    drawWrappedText(lastAnswer.c_str(), 10, 55, 220, 4);

    // Buttons: [Again] [Home]
    tft.fillRoundRect(15, 200, 100, 36, 6, TFT_BLUE);
    tft.setTextColor(TFT_WHITE, TFT_BLUE);
    tft.drawCentreString("Again", 65, 210, 2);
    tft.fillRoundRect(125, 200, 100, 36, 6, TFT_DARKGREEN);
    tft.setTextColor(TFT_WHITE, TFT_DARKGREEN);
    tft.drawCentreString("Home", 175, 210, 2);
}

void drawNotificationScreen() {
    currentScreen = SCR_OP_NOTIFICATION;

    uint16_t bgColor = TFT_RED;
    if (notifPriority == "medium") bgColor = 0xFE60;
    if (notifPriority == "low") bgColor = TFT_DARKGREEN;

    tft.fillScreen(bgColor);
    tft.setTextColor(TFT_WHITE, bgColor);
    tft.drawCentreString(notifTitle.c_str(), 120, 40, 4);
    drawWrappedText(notifBody.c_str(), 20, 90, 200, 2);

    // GOT IT button
    tft.fillRoundRect(50, 190, 140, 40, 8, TFT_BLACK);
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    tft.drawCentreString("GOT IT", 120, 202, 2);
}

void drawDisconnectedScreen() {
    currentScreen = SCR_OP_DISCONNECTED;
    tft.fillScreen(TFT_BLACK);
    tft.setTextColor(TFT_YELLOW, TFT_BLACK);
    tft.drawCentreString("Reconnecting...", 120, 110, 2);
}

// =============================================
// RECORDING (variable-length, non-blocking)
// =============================================

void startRecording() {
    if (!micReady || !audioBuf) return;
    isRecording = true;
    audioPos = 0;
    recordStartMs = millis();
    drawRecordingScreen();
    if (wsConnected) {
        sendAction("recording_start");
    }
}

void stopRecording() {
    if (!isRecording) return;
    isRecording = false;

    if (audioPos < 1600) {
        drawHomeScreen();
        return;
    }

    drawThinkingScreen();
    writeWavHeader(audioBuf, audioPos);

    HTTPClient http;
    String url = "https://" + cfgServerUrl + "/api/audio/" + deviceId;
    http.begin(secureClient, url);
    http.addHeader("Content-Type", "audio/wav");
    http.setTimeout(30000);
    int httpCode = http.POST(audioBuf, audioPos + 44);
    http.end();

    if (httpCode < 0) {
        tft.fillScreen(TFT_BLACK);
        tft.setTextColor(TFT_RED, TFT_BLACK);
        tft.drawCentreString("Sin conexion", 120, 100, 4);
        tft.setTextColor(TFT_DARKGREY, TFT_BLACK);
        tft.drawCentreString("Toca para volver", 120, 140, 2);
        currentScreen = SCR_OP_NOTIFICATION;
    } else if (httpCode >= 400) {
        tft.fillScreen(TFT_BLACK);
        tft.setTextColor(TFT_ORANGE, TFT_BLACK);
        tft.drawCentreString("Error del servidor", 120, 100, 4);
        tft.setTextColor(TFT_DARKGREY, TFT_BLACK);
        tft.drawCentreString("Toca para volver", 120, 140, 2);
        currentScreen = SCR_OP_NOTIFICATION;
    }
}

void recordingTick() {
    if (!isRecording) return;

    if (millis() - recordStartMs >= MAX_RECORD_SECS * 1000) {
        stopRecording();
        return;
    }

    size_t remaining = MAX_RECORD_BYTES - audioPos;
    if (remaining == 0) { stopRecording(); return; }
    size_t toRead = min((size_t)1024, remaining);
    size_t bytesRead = 0;
    i2s_read(I2S_PORT, audioBuf + 44 + audioPos, toRead, &bytesRead, 10 / portTICK_PERIOD_MS);
    audioPos += bytesRead;
}

// =============================================
// WEBSOCKET HANDLER
// =============================================

void sendHello() {
    JsonDocument doc;
    doc["type"] = "hello";
    doc["device_id"] = deviceId;
    doc["firmware"] = "1.0.0";
    doc["battery"] = pmu.isBatteryConnect() ? pmu.getBatteryPercent() : -1;
    char buf[192];
    serializeJson(doc, buf, sizeof(buf));
    webSocket.sendTXT(buf);
}

void sendAction(const char* action) {
    JsonDocument doc;
    doc["type"] = "action";
    doc["action"] = action;
    char buf[64];
    serializeJson(doc, buf, sizeof(buf));
    webSocket.sendTXT(buf);
}

void sendSensorData() {
    if (!wsConnected) return;
    JsonDocument doc;
    doc["type"] = "sensors";
    doc["battery"] = pmu.isBatteryConnect() ? pmu.getBatteryPercent() : -1;
    doc["steps"] = 0;
    doc["rssi"] = WiFi.RSSI();
    char buf[160];
    serializeJson(doc, buf, sizeof(buf));
    webSocket.sendTXT(buf);
}

void handleWsMessage(uint8_t* payload, size_t length) {
    JsonDocument doc;
    if (deserializeJson(doc, payload, length)) return;
    const char* msgType = doc["type"];
    if (!msgType) return;

    if (strcmp(msgType, "ping") == 0) {
        webSocket.sendTXT("{\"type\":\"pong\"}");
        return;
    }

    if (strcmp(msgType, "config") == 0) {
        configReceived = true;
        opMode = doc["mode"].as<String>();
        if (doc["settings"]["language"])
            opLanguage = doc["settings"]["language"].as<String>();
        if (currentMode == MODE_OPERATIONAL && !isRecording)
            drawHomeScreen();
    }
    else if (strcmp(msgType, "response") == 0) {
        lastQuestion = doc["question"].as<String>();
        lastAnswer = doc["answer"].as<String>();
        drawResponseScreen();
    }
    else if (strcmp(msgType, "notification") == 0) {
        notifTitle = doc["title"].as<String>();
        notifBody = doc["body"].as<String>();
        notifPriority = doc["priority"] | "low";
        if (doc["vibrate"] | false) vibrate(15, 2);
        drawNotificationScreen();
    }
    else if (strcmp(msgType, "vibrate") == 0) {
        const char* pattern = doc["pattern"] | "short";
        if (strcmp(pattern, "short") == 0) vibrate(15, 1);
        else vibrate(15, 3);
    }
    else if (strcmp(msgType, "record") == 0) {
        if (!isRecording && currentMode == MODE_OPERATIONAL) {
            startRecording();
        }
    }
    else if (strcmp(msgType, "enter_setup") == 0) {
        enterSetup();
    }
    else if (strcmp(msgType, "wifi_networks") == 0) {
        JsonArray nets = doc["networks"];
        serverNetworkCount = 0;
        for (JsonObject n : nets) {
            if (serverNetworkCount >= MAX_SERVER_NETWORKS) break;
            strlcpy(serverNetworks[serverNetworkCount].ssid, n["ssid"] | "", 64);
            strlcpy(serverNetworks[serverNetworkCount].pass, n["pass"] | "", 64);
            serverNetworkCount++;
        }
        // Save to NVS so they survive reboot
        prefs.begin("openwear", false);
        String wifiJson;
        serializeJson(nets, wifiJson);
        prefs.putString("wifi_nets", wifiJson);
        prefs.end();
        Serial.printf("[WS] Received %d WiFi networks from server\n", serverNetworkCount);
    }
}

void onWebSocketEvent(WStype_t type, uint8_t* payload, size_t length) {
    switch (type) {
        case WStype_CONNECTED:
            wsConnected = true;
            wsReconnectDelay = 1000;
            webSocket.setReconnectInterval(wsReconnectDelay);
            Serial.println("[WS] Connected");
            break;
        case WStype_DISCONNECTED:
            wsConnected = false;
            wsReconnectDelay = min(wsReconnectDelay * 2, 30000UL);
            webSocket.setReconnectInterval(wsReconnectDelay);
            Serial.printf("[WS] Disconnected, next retry in %lums\n", wsReconnectDelay);
            break;
        case WStype_TEXT:
            handleWsMessage(payload, length);
            break;
        default: break;
    }
}

// =============================================
// OPERATIONAL MODE
// =============================================

void enterOperational() {
    currentMode = MODE_OPERATIONAL;
    wasWsConnected = wsConnected;

    webSocket.disconnect();
    webSocket.beginSSL(cfgServerUrl.c_str(), 443, "/ws/watch");
    webSocket.onEvent(onWebSocketEvent);
    webSocket.setReconnectInterval(wsReconnectDelay);
    webSocket.enableHeartbeat(30000, 10000, 2);

    unsigned long start = millis();
    while (!wsConnected && millis() - start < 3000) {
        webSocket.loop();
        delay(50);
    }

    if (wsConnected) {
        configReceived = false;
        sendHello();
        unsigned long cfgWait = millis();
        while (!configReceived && millis() - cfgWait < 1000) {
            webSocket.loop();
            delay(50);
        }
    }

    drawHomeScreen();
}

void handleOperationalTouch(uint16_t tx, uint16_t ty) {
    switch (currentScreen) {
        case SCR_OP_RESPONSE:
            if (ty >= 200) {
                if (tx < 120) {
                    sendAction("record_again");
                    startRecording();
                } else {
                    sendAction("home");
                    drawHomeScreen();
                }
            }
            break;
        case SCR_OP_NOTIFICATION:
            if (ty >= 190) {
                sendAction("accept");
                drawHomeScreen();
            }
            break;
        case SCR_OP_DISCONNECTED:
            break;
        default:
            break;
    }
}

void animationTick() {
    if (currentScreen == SCR_OP_RECORDING) {
        animToggle = !animToggle;
        tft.fillCircle(120, 150, 15, animToggle ? TFT_RED : TFT_BLACK);
    } else if (currentScreen == SCR_OP_THINKING) {
        animToggle = !animToggle;
        tft.setTextColor(animToggle ? TFT_WHITE : 0x4208, TFT_BLACK);
        tft.drawCentreString("...", 120, 140, 4);
    }
}

void loopOperational() {
    recordingTick();

    CrownEvent ce = checkCrown();
    if (ce.longPress) {
        isRecording = false;
        enterSetup();
        return;
    }
    if (ce.shortPress) {
        if (isRecording) {
            stopRecording();
        } else if (currentScreen == SCR_OP_HOME || currentScreen == SCR_OP_RESPONSE) {
            startRecording();
        } else if (currentScreen == SCR_OP_NOTIFICATION) {
            sendAction("accept");
            drawHomeScreen();
        }
    }

    uint16_t tx, ty;
    if (readTouch(&tx, &ty)) {
        handleOperationalTouch(tx, ty);
        waitRelease();
    }

    if (millis() - lastSensorSend >= SENSOR_INTERVAL) {
        lastSensorSend = millis();
        sendSensorData();
    }

    if (millis() - lastAnimFrame >= 500) {
        lastAnimFrame = millis();
        animationTick();
    }

    // Connection state transitions
    if (wsConnected && !wasWsConnected) {
        wasWsConnected = true;
        sendHello();
        if (currentScreen == SCR_OP_DISCONNECTED) {
            drawHomeScreen();
        }
    }
    if (!wsConnected && wasWsConnected) {
        wasWsConnected = false;
        if (currentScreen == SCR_OP_HOME) {
            drawDisconnectedScreen();
        }
    }
}

// =============================================
// SETUP & LOOP
// =============================================

void setup() {
    Serial.begin(115200);

    // Hardware init
    initPMU();
    delay(100);
    initHaptic();

    SPI.begin(18, -1, 13, 12);
    tft.init();
    tft.setRotation(2);
    tft.invertDisplay(true);
    pinMode(BL_PIN, OUTPUT);
    digitalWrite(BL_PIN, HIGH);

    Wire1.begin(TOUCH_SDA, TOUCH_SCL, 100000);
    delay(200);
    Wire1.beginTransmission(TOUCH_ADDR);
    touchReady = (Wire1.endTransmission() == 0);

    initMic();
    secureClient.setInsecure();

    // Audio buffer from PSRAM
    audioBuf = (uint8_t*)ps_malloc(MAX_RECORD_BYTES + 44);

    // Device ID from MAC
    deviceId = generateDeviceId();

    // Load saved config
    loadConfig();

    // Boot splash
    tft.fillScreen(TFT_BLACK);
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    tft.drawCentreString("OpenWear", 120, 90, 4);
    tft.setTextColor(0x6B4D, TFT_BLACK);
    tft.drawCentreString(deviceId.c_str(), 120, 130, 2);
    delay(800);

    // Scan visible networks, match against known, sort by signal strength
    tft.fillScreen(TFT_BLACK);
    tft.setTextColor(TFT_YELLOW, TFT_BLACK);
    tft.drawCentreString("Scanning WiFi...", 120, 100, 2);
    int scanCount = WiFi.scanNetworks();

    struct Candidate { char ssid[64]; char pass[64]; int32_t rssi; };
    Candidate candidates[20];
    int candCount = 0;

    auto addCandidate = [&](const char* ssid, const char* pass, int32_t rssi) {
        for (int i = 0; i < candCount; i++)
            if (strcmp(candidates[i].ssid, ssid) == 0) return;
        if (candCount >= 20) return;
        strlcpy(candidates[candCount].ssid, ssid, 64);
        strlcpy(candidates[candCount].pass, pass, 64);
        candidates[candCount].rssi = rssi;
        candCount++;
    };

    for (int i = 0; i < scanCount && i < 30; i++) {
        String ssid = WiFi.SSID(i);
        int32_t rssi = WiFi.RSSI(i);
        if (ssid.isEmpty()) continue;  // hidden network
        bool open = WiFi.encryptionType(i) == WIFI_AUTH_OPEN;
        // Match against saved config
        if (ssid == cfgSsid) { addCandidate(ssid.c_str(), cfgPass.c_str(), rssi); continue; }
        // Match against server networks
        for (int k = 0; k < serverNetworkCount; k++)
            if (ssid == serverNetworks[k].ssid) { addCandidate(ssid.c_str(), serverNetworks[k].pass, rssi); break; }
        // Match against hardcoded
        for (int k = 0; k < hardcodedCount; k++)
            if (ssid == hardcodedNetworks[k].ssid) { addCandidate(ssid.c_str(), hardcodedNetworks[k].pass, rssi); break; }
        if (open) addCandidate(ssid.c_str(), "", rssi);
    }
    WiFi.scanDelete();

    // Sort by RSSI descending (best signal first)
    for (int i = 0; i < candCount - 1; i++)
        for (int j = i + 1; j < candCount; j++)
            if (candidates[j].rssi > candidates[i].rssi) {
                Candidate tmp = candidates[i]; candidates[i] = candidates[j]; candidates[j] = tmp;
            }

    for (int i = 0; i < candCount && !wifiConnected; i++) {
        tft.fillScreen(TFT_BLACK);
        tft.setTextColor(TFT_YELLOW, TFT_BLACK);
        tft.drawCentreString("Connecting...", 120, 80, 2);
        tft.setTextColor(0x6B4D, TFT_BLACK);
        tft.drawCentreString(candidates[i].ssid, 120, 105, 2);
        char rssiStr[16]; snprintf(rssiStr, 16, "%ddBm", candidates[i].rssi);
        tft.drawCentreString(rssiStr, 120, 130, 2);
        WiFi.disconnect(); delay(100);
        if (strlen(candidates[i].pass) > 0) WiFi.begin(candidates[i].ssid, candidates[i].pass);
        else WiFi.begin(candidates[i].ssid);
        for (int t = 0; t < 20; t++) {
            if (WiFi.status() == WL_CONNECTED) { wifiConnected = true; break; }
            delay(500);
        }
    }

        if (wifiConnected) {
            tft.setTextColor(TFT_GREEN, TFT_BLACK);
            tft.drawCentreString("WiFi OK", 120, 145, 2);

            webSocket.beginSSL(cfgServerUrl.c_str(), 443, "/ws/watch");
            webSocket.onEvent(onWebSocketEvent);
            webSocket.setReconnectInterval(wsReconnectDelay);
            webSocket.enableHeartbeat(30000, 10000, 2);

            // Try WebSocket briefly, but enter operational regardless
            unsigned long wsStart = millis();
            while (!wsConnected && millis() - wsStart < 5000) {
                webSocket.loop();
                delay(50);
            }

            if (wsConnected) {
                sendHello();
                // Scan and send nearby WiFi networks to dashboard
                int n = WiFi.scanNetworks();
                String wifiJson = "{\"type\":\"wifi_scan\",\"networks\":[";
                for (int i = 0; i < n && i < 20; i++) {
                    if (i > 0) wifiJson += ",";
                    String ssid = WiFi.SSID(i);
                    ssid.replace("\"", "\\\"");
                    wifiJson += "{\"ssid\":\"" + ssid + "\",\"rssi\":" + WiFi.RSSI(i) + ",\"open\":" + (WiFi.encryptionType(i) == WIFI_AUTH_OPEN ? "true" : "false") + "}";
                }
                wifiJson += "]}";
                webSocket.sendTXT(wifiJson.c_str());
                WiFi.scanDelete();

                unsigned long cfgWait = millis();
                while (millis() - cfgWait < 2000) {
                    webSocket.loop();
                    delay(50);
                }
            }

            currentMode = MODE_OPERATIONAL;
            wasWsConnected = wsConnected;
            drawHomeScreen();
            return;
        }

    enterSetup();
}

void loop() {
    webSocket.loop();

    switch (currentMode) {
        case MODE_SETUP:      loopSetup(); break;
        case MODE_OPERATIONAL: loopOperational(); break;
    }
    delay(10);
}
