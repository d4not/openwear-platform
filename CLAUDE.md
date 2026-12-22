# CLAUDE.md — OpenWear

## What is this project

OpenWear is an open-source platform that turns ESP32-based wearables into intelligent devices. The watch is a dumb client — it captures input and renders output. The server is the brain — it runs AI (Claude), plugins, and all business logic. Changing what the watch does means reconfiguring the server, never reflashing firmware.

## Principles

- Make every change as simple as possible. Minimal code. If you can delete lines instead of adding them, do that.
- Find root causes. No temporary fixes. No band-aids.
- Only touch what's necessary. No side effects.
- Think in features, not functions. Implement entire flows end-to-end.
- After implementing each feature, verify it works before moving on.

## Existing codebase

The firmware (`src/main.cpp`, 833 lines) already has working: TFT display (ST7789, pins MOSI=13 SCLK=18 CS=12 DC=38 BL=45), capacitive touch (FT6336, I2C Wire1 SDA=39 SCL=40), PMU (AXP2101 via XPowersLib, ALDO2/ALDO3/BLDO2 at 3.3V), WiFi with scanner and scroll picker for password input, PDM microphone (SPM1423HM4H, SCK=44 DATA=47, 16kHz/16bit, 5s recording → WAV → HTTP POST), haptic motor (DRV2605, I2C addr 0x5A, ERM open-loop), WebSocket client (WSS via Tailscale funnel).

The server (`server/index.js`, 314 lines, Node.js) has working: HTTP endpoints (/api/ping, /api/chat, /api/audio, /api/notify, /api/command), WebSocket server (/ws/watch for device, /ws/dashboard for browser), dashboard web UI, audio recording storage.

Infrastructure: the watch needs HTTPS, so the server (localhost:9090) is reached through a TLS proxy such as Tailscale Serve.

## What needs to happen

There are 4 features to implement. Do them in order. Each one should be fully working and tested before starting the next.

---

### Feature 1: Server migration to Python FastAPI

Rewrite the server in Python with FastAPI. The server has a real plugin system where each plugin is a separate file.

**Directory structure:**
```
openwear-server/
├── main.py                  # FastAPI app, WebSocket endpoints, serves static pages
├── core/
│   ├── device_manager.py    # Load/save config/devices.json, track connected devices
│   ├── plugin_loader.py     # Auto-discover and load plugins from plugins/
│   └── transcribe.py        # Wrapper for OpenAI gpt-4o-transcribe
├── plugins/
│   ├── base.py              # Base plugin class (on_connect, on_message, on_audio, get_routes)
│   ├── assistant.py         # Claude AI voice assistant
│   └── restaurant.py        # Waiter alert system
├── web/
│   ├── dashboard.html       # Admin panel: device list, mode switcher, restaurant controls, live log
│   └── display.html         # EVA face (animated dot eyes like Wall-E's EVA) + TTS for tablet
├── config/
│   └── devices.json         # Device configs: { "watch_001": { "name": "...", "plugin": "assistant", "settings": { "language": "es" } } }
├── recordings/
├── requirements.txt         # fastapi, uvicorn[standard], websockets, anthropic, openai, python-dotenv, python-multipart
└── .env                     # ANTHROPIC_API_KEY, OPENAI_API_KEY
```

**Plugin base class interface:**
```python
class Plugin:
    name: str
    description: str
    async def on_connect(self, device: dict) -> dict          # return config to send to watch
    async def on_message(self, device: dict, msg: dict) -> dict | None  # handle watch messages
    async def on_audio(self, device: dict, audio: bytes) -> dict | None # handle audio from watch
    def get_routes(self) -> list                               # extra API routes
```

**Plugins return dicts with optional keys:** `to_watch` (sent to device via WebSocket), `to_display` (broadcast to all /display clients via WebSocket).

**Server endpoints:**
- `WS /ws/watch` — device connection. On hello message, look up device in devices.json, load its plugin, call on_connect, send config back.
- `WS /ws/display` — display page connection (receive-only, gets broadcast messages).
- `WS /ws/dashboard` — dashboard connection (receives live log of all events).
- `POST /api/audio/{device_id}` — receives WAV file, routes to device's plugin on_audio.
- `POST /api/devices/{device_id}/mode` — changes device plugin, saves to devices.json, pushes new config to watch immediately via WebSocket.
- `GET /` — serves dashboard.html
- `GET /display` — serves display.html
- Plugin-registered routes (e.g. `POST /api/restaurant/alert`)

**Assistant plugin flow:** receive audio → call gpt-4o-transcribe (language="es") → call Claude claude-sonnet-4-20250514 (system prompt: "You are OpenWear, a smartwatch AI assistant. Respond in 20 words or less. Language: Spanish. Be concise. User context: battery, steps, time.") → return response to watch + display.

**Restaurant plugin flow:** dashboard POSTs /api/restaurant/alert with {table, alert_type, device_id} → plugin builds notification JSON → sends to watch via WebSocket. Watch sends action "accept" → plugin sends home screen back. Alert types: order_ready (high priority), check (medium), presence (low).

**Verify:** Start the server. Connect to /ws/watch from browser devtools with `new WebSocket("ws://localhost:9090/ws/watch")` and send `{"type":"hello","device_id":"watch_001","firmware":"1.0.0","battery":80}`. Confirm you get a config response back. Test /api/audio endpoint with a sample WAV file using curl.

---

### Feature 2: Firmware restructure

Restructure main.cpp into two modes. Keep ALL existing hardware init code — it works. Only reorganize the flow.

**Boot flow:**
1. Init hardware (display, touch, PMU, haptic, mic — keep existing code)
2. Load NVS config (wifi_ssid, wifi_pass, server_url) using ESP32 Preferences library
3. If saved WiFi exists → try connect (10s timeout) → if connected, try WebSocket connect → if connected, send hello, receive config → enter OPERATIONAL mode
4. If anything fails or no saved config → enter SETUP mode
5. Long-press crown for 3 seconds from operational mode → switch to SETUP mode

**Setup mode** reuses existing screens: WiFi scanner, scroll picker for password, now also scroll picker for server URL, plus a new status/connection-test screen. On successful connection: save config to NVS.

**Operational mode — the watch does 3 things:**
1. Captures input and sends it to server: crown tap toggles audio recording (tap to start, tap to stop, NOT long-press because that powers off), touch events sent as `{"type":"action","action":"<id>"}`, sensor data sent every 10s.
2. Renders what the server tells it: pre-compiled screens for each mode.
3. Keeps WebSocket alive and reconnects if dropped.

**Pre-compiled screens (in firmware, filled with server data):**

Assistant mode:
- Home: time + "Tap to talk" + mic icon
- Recording: "Listening..." + pulsing red dot (shown while recording)
- Thinking: "Processing..." + loading animation (shown after sending audio, waiting for response)
- Response: user's question (small gray text top) + Claude's answer (large white text center) + two buttons [Again] [Home]

Restaurant mode:
- Home: time + "READY" + "Waiting for alerts..."
- Alert: color-coded background by priority (green/yellow/red) + title + body + [GOT IT] button

Shared:
- Notification: generic title + body + action buttons (from JSON actions array)
- Connection lost: "Reconnecting..." with auto-retry

**Message protocol — watch sends:**
```json
{"type":"hello","device_id":"watch_001","firmware":"1.0.0","battery":80}
{"type":"action","action":"accept"}
{"type":"action","action":"record_again"}
{"type":"action","action":"home"}
{"type":"sensors","battery":78,"steps":4521,"accel":{"x":0.1,"y":9.8,"z":0.3}}
```
Audio goes via HTTP POST to /api/audio/{device_id} (keep existing approach).

**Message protocol — server sends:**
```json
{"type":"config","mode":"assistant","settings":{"language":"es"}}
{"type":"response","question":"¿Qué hora es?","answer":"Son las 3:45 PM"}
{"type":"notification","title":"ORDER READY","body":"Table 7","priority":"high","vibrate":true,"actions":["accept","dismiss"]}
{"type":"vibrate","pattern":"short"}
{"type":"record","duration":10}
```

**Verify:** Flash firmware. Watch should boot → connect to saved WiFi → connect to FastAPI server → receive config → show assistant home screen. Tap crown → "Listening..." → tap again → audio uploads → server transcribes → Claude responds → response appears on watch screen.

---

### Feature 3: Dashboard

Enhance dashboard.html served at `/`. It connects via WebSocket to /ws/dashboard.

**Three panels:**

1. **Devices panel** — Shows all devices from devices.json with live status (green dot = connected via WebSocket, gray = offline). Shows battery %, current mode. Each device has a dropdown to switch plugin (assistant/restaurant). Changing it calls POST /api/devices/{id}/mode → watch UI updates instantly.

2. **Restaurant panel** — Grid of numbered table buttons (1-12). Click a table → choose alert type (Order Ready / Check / Presence). Sends POST /api/restaurant/alert → target device vibrates and shows alert.

3. **Live log panel** — Scrolling log of all WebSocket messages in real time. Shows direction (watch→server, server→watch, server→display) with timestamps. Useful for debugging and impresses judges.

**Verify:** Open dashboard. See device listed. Change mode from assistant to restaurant — watch should switch UI. Click table 7 → Order Ready — watch should vibrate and show alert.

---

### Feature 4: Display page (EVA face)

Create display.html served at `/display`. Full-screen dark background. Designed for a tablet on the expo table.

**The face:** Two large circular eyes made of simple shapes (circles/dots), inspired by EVA from Wall-E. White or light blue on black background. Clean, minimal, futuristic. Use Canvas or SVG.

**Face states with smooth transitions:**
- **Idle** — Eyes open, occasional random blink (close and open over 200ms), subtle gentle floating animation
- **Listening** — Eyes widen slightly, soft pulsing glow around eyes, maybe small waveform visualization below
- **Thinking** — Eyes narrow or look to the side, animated dots below ("...")
- **Speaking** — Eyes brighten, answer text fades in below the face, browser TTS speaks aloud using `SpeechSynthesisUtterance` with `lang='es-MX'`

**WebSocket:** Connects to /ws/display. Receives events:
- `{"type":"listening"}` → transition to listening state
- `{"type":"thinking"}` → transition to thinking state  
- `{"type":"ai_response","question":"...","answer":"...","speak":true}` → transition to speaking state, show text, TTS
- `{"type":"restaurant_alert","table":7,"alert_type":"order_ready"}` → brief alert expression, show table info
- `{"type":"idle"}` → return to idle

The server should broadcast these state changes at the right moments: when audio recording starts (listening), when audio is received and being processed (thinking), when response is ready (ai_response).

**Verify:** Open /display on a tablet or second screen. Do a voice query from the watch. EVA face should transition: idle → listening → thinking → speaking (with voice). Text appears below the face.

---

## Important constraints

- The server runs on the developer's laptop, exposed via Tailscale funnel. Not cloud-deployed.
- The watch WiFi connects to a phone hotspot at the expo. Always have a hotspot ready.
- Crown long-press is hardcoded to power off the watch. Push-to-talk must use single taps (toggle), NOT hold.
- Watch screen is 240x240 pixels. Claude responses must be ≤20 words. Set this in the system prompt.
- Audio is recorded at 16kHz/16bit mono WAV via PDM mic. Keep existing recording code.
- Keep all existing PlatformIO dependencies. Only add `Preferences.h` (built-in, no install needed).
- Server env vars: ANTHROPIC_API_KEY and OPENAI_API_KEY in .env file.
- Use gpt-4o-transcribe (not mini, not whisper) with language="es" for best Spanish accuracy.
- Use claude-sonnet-4-20250514 for Claude responses.
