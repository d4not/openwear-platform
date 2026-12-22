import asyncio
import json
import os
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from core.access import AccessGuard, enabled
from core.device_manager import DeviceManager
from core.plugin_loader import load_plugins

device_manager = DeviceManager()
display_clients: set[WebSocket] = set()
dashboard_clients: set[WebSocket] = set()

HEARTBEAT_INTERVAL = 30
HEARTBEAT_TIMEOUT = 15
_pong_received: dict[str, float] = {}


async def _connection_sweeper():
    while True:
        await asyncio.sleep(60)
        for did in list(device_manager.connections):
            ws = device_manager.connections.get(did)
            if not ws:
                continue
            try:
                if ws.client_state.name != "CONNECTED":
                    device_manager.disconnect(did)
                    await broadcast_dashboard({"type": "device_update"})
            except Exception:
                device_manager.disconnect(did)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(_connection_sweeper())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan)
app.add_middleware(AccessGuard)

RECORDINGS_DIR = Path(__file__).parent / "recordings"
RECORDINGS_DIR.mkdir(exist_ok=True)
WEB_DIR = Path(__file__).parent / "web"
WIFI_NETWORKS_PATH = Path(__file__).parent / "config" / "wifi_networks.json"
WIFI_NETWORKS_PATH.parent.mkdir(exist_ok=True)


def _load_wifi_networks() -> dict:
    if WIFI_NETWORKS_PATH.exists():
        return json.loads(WIFI_NETWORKS_PATH.read_text(encoding="utf-8"))
    return {}


def _save_wifi_networks(networks: dict):
    WIFI_NETWORKS_PATH.write_text(json.dumps(networks, indent=2, ensure_ascii=False), encoding="utf-8")


def _merge_scanned_networks(scanned: list):
    networks = _load_wifi_networks()
    changed = False
    for net in scanned:
        ssid = net.get("ssid", "").strip()
        if not ssid:
            continue
        if ssid not in networks:
            networks[ssid] = {"password": "", "open": net.get("open", False), "rssi": net.get("rssi", 0)}
            changed = True
        else:
            networks[ssid]["rssi"] = net.get("rssi", networks[ssid].get("rssi", 0))
            changed = True
    if changed:
        _save_wifi_networks(networks)
    return networks
ENV_PATH = Path(__file__).parent / ".env"
MANAGED_KEYS = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"]


def _read_env_keys() -> dict[str, str]:
    result = {k: "" for k in MANAGED_KEYS}
    if not ENV_PATH.exists():
        return result
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        if key in MANAGED_KEYS:
            result[key] = value.strip()
    return result


def _mask_key(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return "***"
    return value[:4] + "***" + value[-4:]


def _write_env_keys(updates: dict[str, str]):
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    updated_keys = set()
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, _, _ = stripped.partition("=")
            key = key.strip()
            if key in updates:
                new_lines.append(f"{key}={updates[key]}")
                updated_keys.add(key)
                continue
        new_lines.append(line)
    for key, value in updates.items():
        if key not in updated_keys:
            new_lines.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    for key, value in updates.items():
        os.environ[key] = value


async def broadcast_display(msg: dict):
    text = json.dumps(msg)
    for ws in list(display_clients):
        try:
            await ws.send_text(text)
        except Exception:
            display_clients.discard(ws)
    if msg.get("type") == "ai_response_chunk":
        return
    log_data = {k: v for k, v in msg.items() if k != "audio"}
    if "audio" in msg and msg["audio"]:
        log_data["audio"] = f"[{len(msg['audio'])} chars base64]"
    await broadcast_dashboard(
        {"type": "log", "direction": "server→display", "data": log_data}
    )


async def broadcast_dashboard(msg: dict):
    if "timestamp" not in msg:
        msg["timestamp"] = datetime.now().isoformat()
    text = json.dumps(msg)
    for ws in list(dashboard_clients):
        try:
            await ws.send_text(text)
        except Exception:
            dashboard_clients.discard(ws)


async def send_to_watch(device_id: str, msg: dict):
    ws = device_manager.get_ws(device_id)
    if not ws:
        return
    try:
        await ws.send_json(msg)
    except Exception:
        return
    await broadcast_dashboard(
        {"type": "log", "direction": "server→watch", "device_id": device_id, "data": msg}
    )


async def handle_result(result: dict | None, device_id: str):
    if not result:
        return
    if "to_watch" in result:
        await send_to_watch(device_id, result["to_watch"])
    if "to_display" in result:
        await broadcast_display(result["to_display"])


# Load plugins, inject context, register routes
plugins = load_plugins()
ctx = {
    "send_to_watch": send_to_watch,
    "broadcast_display": broadcast_display,
    "broadcast_dashboard": broadcast_dashboard,
    "device_manager": device_manager,
}
for p in plugins.values():
    p.ctx = ctx
    for router in p.get_routes():
        app.include_router(router)

print(f"Loaded plugins: {', '.join(plugins.keys())}")


# --- WebSocket endpoints ---


async def _heartbeat(ws: WebSocket, device_id_ref: list):
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL)
        did = device_id_ref[0]
        if not did:
            continue
        try:
            await ws.send_json({"type": "ping"})
            _pong_received[did] = 0
            await asyncio.sleep(HEARTBEAT_TIMEOUT)
            if _pong_received.get(did, 0) == 0:
                print(f"[HB] {did} pong timeout")
                await broadcast_dashboard({
                    "type": "log", "direction": "server",
                    "data": {"type": "heartbeat_timeout", "device_id": did},
                })
                await ws.close()
                return
        except Exception:
            return


@app.websocket("/ws/watch")
async def ws_watch(ws: WebSocket):
    await ws.accept()
    device_id = None
    device_id_ref = [None]
    hb_task = asyncio.create_task(_heartbeat(ws, device_id_ref))
    try:
        while True:
            data = await ws.receive_json()

            if data.get("type") == "pong":
                if device_id:
                    _pong_received[device_id] = time.time()
                continue

            await broadcast_dashboard(
                {
                    "type": "log",
                    "direction": "watch→server",
                    "device_id": device_id or "unknown",
                    "data": data,
                }
            )

            if data.get("type") == "hello":
                device_id = data["device_id"]
                device_id_ref[0] = device_id
                device = device_manager.get_device(device_id)
                device["battery"] = data.get("battery")
                device["firmware"] = data.get("firmware")
                device_manager.connect(device_id, ws)

                plugin = plugins.get(device.get("plugin", "assistant"))
                if plugin:
                    result = await plugin.on_connect(device)
                    await handle_result(result, device_id)

                await broadcast_dashboard({"type": "device_update"})

                # Send saved WiFi networks to watch. Opt-in: anyone who reaches /ws/watch would get them.
                networks = _load_wifi_networks() if enabled("OPENWEAR_SHARE_WIFI") else {}
                if networks:
                    wifi_list = [{"ssid": ssid, "pass": info.get("password", "")} for ssid, info in networks.items() if info.get("password") or info.get("open")]
                    if wifi_list:
                        await send_to_watch(device_id, {"type": "wifi_networks", "networks": wifi_list})

            elif data.get("type") == "wifi_scan" and device_id:
                networks = _merge_scanned_networks(data.get("networks", []))
                await broadcast_dashboard({"type": "wifi_networks", "networks": networks})

            elif device_id:
                device = device_manager.get_device(device_id)
                if data.get("type") == "sensors":
                    device["battery"] = data.get("battery", device.get("battery"))
                    device["steps"] = data.get("steps", device.get("steps"))

                device["_id"] = device_id
                plugin = plugins.get(device.get("plugin", "assistant"))
                if plugin:
                    result = await plugin.on_message(device, data)
                    await handle_result(result, device_id)

    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"[WS] Watch error: {e}")
    finally:
        hb_task.cancel()
        _pong_received.pop(device_id, None)
        if device_id:
            device_manager.disconnect(device_id)
            await broadcast_dashboard({"type": "device_update"})


@app.websocket("/ws/display")
async def ws_display(ws: WebSocket):
    await ws.accept()
    display_clients.add(ws)
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
                if msg.get("type") == "face_debug":
                    global _last_face_debug_broadcast
                    now = time.time()
                    if now - _last_face_debug_broadcast >= 0.4:
                        _last_face_debug_broadcast = now
                        await broadcast_dashboard(msg)
                elif msg.get("type") == "clear_history":
                    from plugins.assistant import clear_all_histories
                    clear_all_histories()
                    await broadcast_dashboard(
                        {"type": "log", "direction": "display→server", "data": {"type": "history_cleared"}}
                    )
            except (json.JSONDecodeError, ValueError):
                pass
    except WebSocketDisconnect:
        pass
    finally:
        display_clients.discard(ws)


@app.websocket("/ws/dashboard")
async def ws_dashboard(ws: WebSocket):
    await ws.accept()
    dashboard_clients.add(ws)
    try:
        await ws.send_json(
            {
                "type": "devices",
                "devices": {
                    did: {**info, "connected": device_manager.is_connected(did)}
                    for did, info in device_manager.devices.items()
                },
            }
        )
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        dashboard_clients.discard(ws)


# --- HTTP endpoints ---


@app.post("/api/audio/{device_id}")
async def upload_audio(device_id: str, request: Request):
    audio_bytes = await request.body()

    filename = f"recording_{int(datetime.now().timestamp() * 1000)}.wav"
    (RECORDINGS_DIR / filename).write_bytes(audio_bytes)
    print(f"  Audio saved: {filename} ({len(audio_bytes) / 1024:.1f} KB)")

    await broadcast_dashboard(
        {
            "type": "log",
            "direction": "watch→server",
            "device_id": device_id,
            "data": {"type": "audio", "filename": filename, "size": len(audio_bytes)},
        }
    )
    await broadcast_display({"type": "thinking"})

    device = device_manager.get_device(device_id)
    device["_id"] = device_id
    plugin = plugins.get(device.get("plugin", "assistant"))
    if plugin:
        result = await plugin.on_audio(device, audio_bytes)
        await handle_result(result, device_id)

    return {"status": "ok", "filename": filename, "size": len(audio_bytes)}


@app.post("/api/text/{device_id}")
async def send_text(device_id: str, request: Request):
    """Same as /api/audio but with typed text, for testing without a microphone."""
    text = str((await request.json()).get("text", "")).strip()[:1000]
    if not text:
        return {"status": "error", "error": "Text required"}
    await broadcast_display({"type": "thinking"})
    device = device_manager.get_device(device_id)
    device["_id"] = device_id
    await handle_result(await plugins["assistant"].on_text(device, text), device_id)
    return {"status": "ok"}


@app.post("/api/devices/{device_id}/mode")
async def set_device_mode(device_id: str, request: Request):
    data = await request.json()
    new_mode = data["mode"]

    device_manager.set_mode(device_id, new_mode)
    device = device_manager.get_device(device_id)

    plugin = plugins.get(new_mode)
    if plugin:
        result = await plugin.on_connect(device)
        await handle_result(result, device_id)

    await broadcast_dashboard({"type": "device_update"})
    return {"status": "ok", "device_id": device_id, "mode": new_mode}


@app.post("/api/devices/{device_id}/settings")
async def update_device_settings(device_id: str, request: Request):
    data = await request.json()
    device_manager.update_settings(device_id, data)
    await broadcast_dashboard({"type": "device_update"})
    return {"status": "ok", "device_id": device_id, "settings": device_manager.get_device(device_id)["settings"]}


@app.post("/api/devices/{device_id}/enter_setup")
async def enter_setup(device_id: str):
    await send_to_watch(device_id, {"type": "enter_setup"})
    return {"status": "ok"}


@app.get("/api/wifi/networks")
async def get_wifi_networks():
    return _load_wifi_networks()


@app.post("/api/wifi/networks")
async def save_wifi_network(request: Request):
    data = await request.json()
    ssid = data.get("ssid", "").strip()
    if not ssid:
        return {"status": "error", "error": "SSID required"}
    networks = _load_wifi_networks()
    networks[ssid] = {"password": data.get("password", ""), "open": data.get("open", False), "rssi": networks.get(ssid, {}).get("rssi", 0)}
    _save_wifi_networks(networks)
    await broadcast_dashboard({"type": "wifi_networks", "networks": networks})
    return {"status": "ok"}


@app.delete("/api/wifi/networks/{ssid}")
async def delete_wifi_network(ssid: str):
    networks = _load_wifi_networks()
    networks.pop(ssid, None)
    _save_wifi_networks(networks)
    await broadcast_dashboard({"type": "wifi_networks", "networks": networks})
    return {"status": "ok"}


@app.get("/api/devices")
async def list_devices():
    return {
        did: {**info, "connected": device_manager.is_connected(did)}
        for did, info in device_manager.devices.items()
    }


@app.get("/api/plugins")
async def list_plugins():
    return {name: p.description for name, p in plugins.items()}


@app.get("/api/settings/keys")
async def get_api_keys():
    return {k: _mask_key(v) for k, v in _read_env_keys().items()}


@app.post("/api/settings/keys")
async def set_api_keys(request: Request):
    data = await request.json()
    updates = {k: v for k, v in data.items() if k in MANAGED_KEYS and v}
    if not updates:
        return {"status": "ok", "updated": []}
    _write_env_keys(updates)
    from core.transcribe import reset_client as _reset_transcribe
    from core.tts import reset_client as _reset_tts
    from plugins.assistant import reset_clients as _reset_assistant
    _reset_transcribe()
    _reset_tts()
    _reset_assistant()
    await broadcast_dashboard({
        "type": "log", "direction": "dashboard",
        "data": {"type": "keys_updated", "keys": list(updates.keys())},
    })
    return {"status": "ok", "updated": list(updates.keys())}


@app.get("/api/tts/voices")
async def get_tts_voices():
    from core.tts import VOICES, get_voice
    return {"voices": VOICES, "current": get_voice()}


@app.post("/api/tts/voice")
async def set_tts_voice(request: Request):
    from core.tts import VOICES, get_voice, set_voice
    data = await request.json()
    voice = data.get("voice", "")
    valid = {v["id"] for v in VOICES}
    if voice not in valid:
        return {"status": "error", "error": f"Unknown voice: {voice}"}
    set_voice(voice)
    return {"status": "ok", "voice": get_voice()}


@app.post("/api/test/tts")
async def test_tts(request: Request):
    import base64
    from core.tts import text_to_speech

    data = await request.json()
    text = data.get("text", "Hola, soy OpenWear. ¡Todo funciona perfecto!")
    try:
        audio_bytes = await text_to_speech(text)
        audio_b64 = base64.b64encode(audio_bytes).decode()
    except Exception as e:
        return {"status": "error", "error": str(e)}
    msg = {"type": "ai_response", "question": "", "answer": text, "speak": True, "audio": audio_b64}
    await broadcast_display(msg)
    return {"status": "ok", "audio_bytes": len(audio_bytes), "display_clients": len(display_clients)}


_last_face_debug_broadcast = 0.0


@app.post("/api/face-debug")
async def face_debug(request: Request):
    global _last_face_debug_broadcast
    now = time.time()
    if now - _last_face_debug_broadcast < 0.4:
        return {"status": "throttled"}
    _last_face_debug_broadcast = now
    data = await request.json()
    await broadcast_dashboard({
        "type": "face_debug",
        "image": data.get("image", ""),
        "metrics": data.get("metrics", {}),
    })
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def dashboard_page():
    return (WEB_DIR / "dashboard.html").read_text(encoding="utf-8")


@app.get("/display", response_class=HTMLResponse)
async def display_page():
    return (WEB_DIR / "display.html").read_text(encoding="utf-8")


@app.get("/demo", response_class=HTMLResponse)
async def demo_page():
    return (WEB_DIR / "demo.html").read_text(encoding="utf-8")


if __name__ == "__main__":
    import socket
    import threading
    import webbrowser

    import uvicorn

    host = os.getenv("OPENWEAR_HOST", "127.0.0.1")
    port = int(os.getenv("OPENWEAR_PORT", "9090"))
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            sys.exit(f"Port {port} is already in use. Close the other program or set OPENWEAR_PORT.")

    url = f"http://localhost:{port}"
    ai = [k for k in MANAGED_KEYS if os.getenv(k)]
    print(f"\n  Demo:      {url}/demo\n  Dashboard: {url}\n  Display:   {url}/display")
    print(f"  AI:        {', '.join(ai) if ai else 'demo answers (no API keys)'}\n  Stop with Ctrl+C\n")
    if enabled("OPENWEAR_OPEN"):
        threading.Timer(1.5, webbrowser.open, [f"{url}/demo"]).start()
    uvicorn.run(app, host=host, port=port)
