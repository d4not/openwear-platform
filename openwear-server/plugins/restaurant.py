from fastapi import APIRouter, Request

from plugins.base import Plugin

ALERT_CONFIG = {
    "order_ready": {"title": "ORDER READY", "priority": "high"},
    "check": {"title": "CHECK REQUESTED", "priority": "medium"},
    "presence": {"title": "PRESENCE NEEDED", "priority": "low"},
}


class RestaurantPlugin(Plugin):
    name = "restaurant"
    description = "Waiter alert system"

    async def on_connect(self, device: dict) -> dict:
        return {
            "to_watch": {
                "type": "config",
                "mode": "restaurant",
                "settings": device.get("settings", {}),
            }
        }

    async def on_message(self, device: dict, msg: dict) -> dict | None:
        if msg.get("action") == "accept":
            return await self.on_connect(device)
        return None

    async def on_audio(self, device: dict, audio: bytes) -> dict | None:
        return None

    def get_routes(self) -> list:
        router = APIRouter()
        plugin = self

        @router.post("/api/restaurant/alert")
        async def restaurant_alert(request: Request):
            data = await request.json()
            table = data["table"]
            alert_type = data["alert_type"]
            device_id = data["device_id"]

            cfg = ALERT_CONFIG.get(alert_type, ALERT_CONFIG["presence"])
            notification = {
                "type": "notification",
                "title": cfg["title"],
                "body": f"Table {table}",
                "priority": cfg["priority"],
                "vibrate": True,
                "actions": ["accept", "dismiss"],
            }

            await plugin.ctx["send_to_watch"](device_id, notification)
            await plugin.ctx["broadcast_display"](
                {"type": "restaurant_alert", "table": table, "alert_type": alert_type}
            )
            return {"status": "ok"}

        return [router]
