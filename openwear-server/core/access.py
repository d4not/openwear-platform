"""Who may use the server.

The dashboard and its API manage keys and WiFi passwords and have no login, so they only
answer to a browser on this computer. Wearables and displays may connect from elsewhere.
"""
import os
from urllib.parse import urlsplit

from starlette.responses import PlainTextResponse

DEVICE_PATHS = ("/ws/watch", "/ws/display", "/display", "/api/audio/", "/api/face-debug", "/api/tts/")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def enabled(name: str) -> bool:
    return os.getenv(name, "").strip() == "1"


def _headers(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}


def is_local(scope) -> bool:
    """True only for direct requests from this computer, not ones relayed by a proxy or tunnel."""
    headers = _headers(scope)
    client = scope.get("client")
    return (
        bool(client)
        and client[0] in LOCAL_HOSTS
        and urlsplit("//" + headers.get("host", "")).hostname in LOCAL_HOSTS
        and not any(h in headers for h in ("x-forwarded-for", "x-forwarded-host", "forwarded"))
    )


def is_allowed(scope) -> bool:
    headers = _headers(scope)
    origin = headers.get("origin", "")
    # Another website open in the browser must not be able to talk to this server.
    if origin == "null" or (origin.startswith(("http://", "https://")) and urlsplit(origin).netloc != headers.get("host")):
        return False
    path = scope["path"]
    is_device = any(path.startswith(p) if p.endswith("/") else path == p for p in DEVICE_PATHS)
    return is_device or is_local(scope) or enabled("OPENWEAR_REMOTE_ADMIN")


class AccessGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or is_allowed(scope):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        await PlainTextResponse("Only available on the computer running OpenWear.", status_code=403)(scope, receive, send)
