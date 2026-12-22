import json
from pathlib import Path

CONFIG_PATH = Path(__file__).parent.parent / "config" / "devices.json"


class DeviceManager:
    def __init__(self):
        self.devices: dict = {}
        self.connections: dict = {}
        self.load()

    def load(self):
        if CONFIG_PATH.exists():
            self.devices = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    def save(self):
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(self.devices, indent=2), encoding="utf-8")

    def get_device(self, device_id: str) -> dict:
        if device_id not in self.devices:
            self.devices[device_id] = {
                "name": device_id,
                "plugin": "assistant",
                "settings": {"language": "es"},
            }
            self.save()
        return self.devices[device_id]

    def set_mode(self, device_id: str, plugin: str):
        self.get_device(device_id)["plugin"] = plugin
        self.save()

    def update_settings(self, device_id: str, settings: dict):
        device = self.get_device(device_id)
        device.setdefault("settings", {}).update(settings)
        self.save()

    def connect(self, device_id: str, ws):
        self.connections[device_id] = ws

    def disconnect(self, device_id: str):
        self.connections.pop(device_id, None)

    def get_ws(self, device_id: str):
        return self.connections.get(device_id)

    def is_connected(self, device_id: str) -> bool:
        return device_id in self.connections
