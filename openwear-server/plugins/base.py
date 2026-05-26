class Plugin:
    name: str = ""
    description: str = ""
    ctx: dict = None

    async def on_connect(self, device: dict) -> dict:
        return {}

    async def on_message(self, device: dict, msg: dict) -> dict | None:
        return None

    async def on_audio(self, device: dict, audio: bytes) -> dict | None:
        return None

    def get_routes(self) -> list:
        return []
