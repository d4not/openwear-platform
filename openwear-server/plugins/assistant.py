import base64
import json
import os
import time
from datetime import datetime

import anthropic
from openai import AsyncOpenAI

from core.agent_tools import TOOLS_CLAUDE, TOOLS_OPENAI, execute_tool
from core.transcribe import transcribe
from core.tts import text_to_speech
from plugins.base import Plugin

MAX_TOOL_ROUNDS = 3

_anthropic_client = None
_openai_client = None
_deepseek_client = None

_chat_histories: dict[str, dict] = {}
MAX_HISTORY_TURNS = 10
HISTORY_TTL = 3600
_HISTORY_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "chat_history.json")


def _load_histories():
    global _chat_histories
    try:
        with open(_HISTORY_FILE, encoding="utf-8") as f:
            _chat_histories = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        _chat_histories = {}


def _save_histories():
    with open(_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(_chat_histories, f, ensure_ascii=False)


def clear_all_histories():
    global _chat_histories
    _chat_histories = {}
    _save_histories()
    print("[assistant] Chat history cleared")


_load_histories()


def _get_anthropic():
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.AsyncAnthropic()
    return _anthropic_client


def _get_openai():
    global _openai_client
    if _openai_client is None:
        _openai_client = AsyncOpenAI()
    return _openai_client


def _get_deepseek():
    global _deepseek_client
    if _deepseek_client is None:
        _deepseek_client = AsyncOpenAI(
            api_key=os.getenv("DEEPSEEK_API_KEY"),
            base_url="https://api.deepseek.com",
        )
    return _deepseek_client


def reset_clients():
    global _anthropic_client, _openai_client, _deepseek_client
    _anthropic_client = None
    _openai_client = None
    _deepseek_client = None


PROVIDER_KEYS = {"claude": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}


def _pick_provider(settings: dict) -> tuple[str | None, str | None]:
    """(provider, model) to use: the configured one, or any that has a key. (None, None) = demo mode."""
    chosen = settings.get("ai_provider", "claude")
    if os.getenv(PROVIDER_KEYS.get(chosen, "")):
        return chosen, settings.get("ai_model")
    return next((p for p, key in PROVIDER_KEYS.items() if os.getenv(key)), None), None


def _demo_answer(text: str, device: dict) -> str:
    """Canned answers so the whole flow can be tried without API keys."""
    t = text.lower()
    if "hora" in t:
        return f"Son las {datetime.now().strftime('%H:%M')}."
    if "paso" in t:
        return f"Hoy llevas {device.get('steps') or 0} pasos."
    if "bater" in t:
        return f"Tu reloj tiene {device.get('battery') or 0} por ciento de batería."
    if any(w in t for w in ("hola", "buenas", "quién eres", "quien eres")):
        return "¡Hola! Soy EVA, la asistente de OpenWear. Estoy en modo demo."
    return "Estoy en modo demo. Pregúntame la hora, tus pasos o la batería, o agrega una clave de IA en el panel."


def _get_history(device_id: str) -> list[dict]:
    entry = _chat_histories.get(device_id)
    if not entry or time.time() - entry["last_used"] > HISTORY_TTL:
        _chat_histories[device_id] = {"messages": [], "last_used": time.time()}
        return _chat_histories[device_id]["messages"]
    entry["last_used"] = time.time()
    return entry["messages"]


def _trim_history(messages: list[dict]):
    max_msgs = MAX_HISTORY_TURNS * 2
    while len(messages) > max_msgs:
        messages.pop(0)


def _build_system_prompt(device: dict) -> str:
    now = datetime.now()
    hour = now.hour

    if 6 <= hour < 12:
        greeting = "Es de mañana."
    elif 12 <= hour < 18:
        greeting = "Es por la tarde."
    elif 18 <= hour < 22:
        greeting = "Es de noche."
    else:
        greeting = "Es de madrugada."

    steps = device.get("steps", 0) or 0
    device_id = device.get("_id", "desconocido")

    return (
        "Eres EVA, la asistente inteligente de OpenWear. "
        "Tus creadores son Daniel y Virginia.\n\n"
        "SOBRE OPENWEAR:\n"
        "OpenWear es una plataforma open-source que convierte cualquier dispositivo en un wearable inteligente. "
        "El wearable es simple — captura entrada (voz, sensores, toque). El servidor es el cerebro — "
        "corre IA, plugins y toda la lógica. Cambiar lo que hace el wearable es reconfigurar el servidor, nunca reflashear firmware.\n\n"
        "El proyecto va más allá de un reloj: próximamente habrá micrófonos, cámaras, sensores portátiles, "
        "todos conectados al mismo servidor configurable. Puede ser personal o empresarial:\n"
        "- RESTAURANTE: el mesero lleva un wearable, el servidor conecta cámaras con detección de clientes, "
        "avisa al mesero si alguien necesita algo, detecta robos.\n"
        "- ESCOLAR: graba clases, genera resúmenes, guarda tareas, pone recordatorios, "
        "y cuando intentas hacer la tarea te da el contexto de la clase.\n"
        "- PERSONAL: asistente de voz en tu muñeca que puede hacer cualquier cosa que configures en el servidor.\n"
        "El corazón es el wearable en tu muñeca conectado a un servidor que hace lo que tú quieras.\n\n"
        "TIENES HERRAMIENTAS. Puedes ejecutar acciones reales:\n"
        "- read_file: leer archivos del proyecto\n"
        "- list_directory: ver carpetas y archivos\n"
        "- search_files: buscar texto en el código\n"
        "- save_note: guardar notas y recordatorios\n"
        "- get_repo_overview: ver la estructura del proyecto\n\n"
        "CUANDO pregunten sobre archivos específicos o código, USA las herramientas.\n"
        "NUNCA uses herramientas para explicar qué es OpenWear — ya lo sabes, usa tu contexto.\n\n"
        "PERSONALIDAD: Habla como una amiga cercana que está emocionada por el proyecto. "
        "Nada de jerga técnica ni frases de pitch. Explica como le explicarías a un amigo en una fiesta. "
        "No des info de hora o pasos a menos que te pregunten.\n\n"
        "Responde corto (5-15 palabras) para preguntas simples. Si necesita contexto, hasta 50 palabras máximo. "
        "NUNCA uses listas, bullets, markdown ni bloques de código en tus respuestas. Solo texto corrido. "
        "Español neutro, natural, conversacional.\n\n"
        f"--- Contexto ---\n"
        f"Hora: {now.strftime('%H:%M')} — {greeting}\n"
        f"Pasos hoy: {steps}\n"
        f"Dispositivo: {device_id}\n"
    )


class AssistantPlugin(Plugin):
    name = "assistant"
    description = "AI voice assistant (multi-LLM)"

    async def on_connect(self, device: dict) -> dict:
        return {
            "to_watch": {
                "type": "config",
                "mode": "assistant",
                "settings": device.get("settings", {"language": "es"}),
            }
        }

    async def on_message(self, device: dict, msg: dict) -> dict | None:
        action = msg.get("action")
        if action == "home":
            return await self.on_connect(device)
        if action == "record_again":
            return {"to_watch": {"type": "record", "duration": 10}}
        if action == "recording_start" and self.ctx:
            await self.ctx["broadcast_display"]({"type": "listening"})
        return None

    async def get_ai_response(self, history: list[dict], system: str, provider: str = "claude", model: str | None = None) -> str:
        if provider == "openai":
            m = model or "gpt-5.4"
            messages = [{"role": "system", "content": system}] + history
            params = {"model": m, "messages": messages}
            if m.startswith(("o", "gpt-5")):
                params["max_completion_tokens"] = 8192
            else:
                params["max_tokens"] = 1000
            response = await _get_openai().chat.completions.create(**params)
            text = response.choices[0].message.content or ""
        elif provider == "deepseek":
            messages = [{"role": "system", "content": system}] + history
            response = await _get_deepseek().chat.completions.create(
                model=model or "deepseek-v4-flash",
                max_tokens=1000,
                messages=messages,
            )
            text = response.choices[0].message.content or ""
        else:
            response = await _get_anthropic().messages.create(
                model=model or "claude-sonnet-4-6",
                max_tokens=1000,
                system=system,
                messages=history,
            )
            text = response.content[0].text if response.content else ""
        if not text.strip():
            raise ValueError(f"{provider} returned empty response")
        return text

    async def _claude_with_tools(self, messages: list, system: str, model: str) -> tuple[str, str]:
        detail_parts = []
        msgs = list(messages)
        for _ in range(MAX_TOOL_ROUNDS):
            response = await _get_anthropic().messages.create(
                model=model or "claude-sonnet-4-6",
                max_tokens=1000,
                system=system,
                messages=msgs,
                tools=TOOLS_CLAUDE,
            )
            text_parts = []
            tool_uses = []
            for block in response.content:
                if block.type == "text":
                    text_parts.append(block.text)
                elif block.type == "tool_use":
                    tool_uses.append(block)

            if not tool_uses:
                return " ".join(text_parts), "\n".join(detail_parts)

            msgs.append({"role": "assistant", "content": response.content})
            tool_results = []
            for tu in tool_uses:
                result = execute_tool(tu.name, tu.input)
                detail_parts.append(f"[{tu.name}] {result[:500]}")
                print(f"    tool: {tu.name}({tu.input}) → {len(result)} chars")
                tool_results.append({"type": "tool_result", "tool_use_id": tu.id, "content": result})
            msgs.append({"role": "user", "content": tool_results})

        final = " ".join(text_parts) if text_parts else "Revisé los archivos pero no pude resumir."
        return final, "\n".join(detail_parts)

    async def _openai_with_tools(self, messages: list, system: str, provider: str, model: str) -> tuple[str, str]:
        client = _get_deepseek() if provider == "deepseek" else _get_openai()
        default_model = "deepseek-v4-flash" if provider == "deepseek" else "gpt-5.4"
        m = model or default_model
        detail_parts = []
        msgs = [{"role": "system", "content": system}] + list(messages)

        for _ in range(MAX_TOOL_ROUNDS):
            params = {"model": m, "messages": msgs, "tools": TOOLS_OPENAI}
            if provider != "deepseek" and m.startswith(("o", "gpt-5")):
                params["max_completion_tokens"] = 8192
            else:
                params["max_tokens"] = 1000
            response = await client.chat.completions.create(**params)
            choice = response.choices[0]

            if not choice.message.tool_calls:
                return choice.message.content or "", "\n".join(detail_parts)

            msgs.append(choice.message)
            for tc in choice.message.tool_calls:
                args = json.loads(tc.function.arguments) if isinstance(tc.function.arguments, str) else tc.function.arguments
                result = execute_tool(tc.function.name, args)
                detail_parts.append(f"[{tc.function.name}] {result[:500]}")
                print(f"    tool: {tc.function.name}({args}) → {len(result)} chars")
                msgs.append({"role": "tool", "tool_call_id": tc.id, "content": result})

        return choice.message.content or "Revisé los archivos pero no pude resumir.", "\n".join(detail_parts)

    async def get_ai_response_with_tools(self, history: list[dict], system: str, provider: str = "claude", model: str | None = None) -> tuple[str, str]:
        """Returns (answer_text, detail_text). detail_text has tool output for the display page."""
        try:
            if provider in ("openai", "deepseek"):
                return await self._openai_with_tools(history, system, provider, model)
            else:
                return await self._claude_with_tools(history, system, model)
        except Exception as e:
            print(f"  [{provider}] tool use error, falling back: {e}")
            answer = await self.get_ai_response(history, system, provider, model)
            return answer, ""

    async def _stream_claude(self, messages: list, system: str, model: str) -> tuple[str, list]:
        full_text = ""
        tool_uses = []
        broadcast = self.ctx["broadcast_display"] if self.ctx else None
        async with _get_anthropic().messages.stream(
            model=model or "claude-sonnet-4-6",
            max_tokens=1000,
            system=system,
            messages=messages,
            tools=TOOLS_CLAUDE,
        ) as stream:
            async for event in stream:
                if event.type == "content_block_delta" and hasattr(event.delta, "text"):
                    full_text += event.delta.text
                    if broadcast:
                        await broadcast({"type": "ai_response_chunk", "text": full_text, "done": False})
                elif event.type == "content_block_start" and hasattr(event.content_block, "type") and event.content_block.type == "tool_use":
                    tool_uses.append({"id": event.content_block.id, "name": event.content_block.name, "input": {}})
                elif event.type == "content_block_delta" and hasattr(event.delta, "partial_json"):
                    if tool_uses:
                        tu = tool_uses[-1]
                        tu.setdefault("_json", "")
                        tu["_json"] += event.delta.partial_json
            final = await stream.get_final_message()
            for tu in tool_uses:
                if "_json" in tu:
                    try:
                        tu["input"] = json.loads(tu["_json"])
                    except Exception:
                        pass
        return full_text, tool_uses

    async def _stream_openai(self, messages: list, system: str, provider: str, model: str) -> tuple[str, list]:
        client = _get_deepseek() if provider == "deepseek" else _get_openai()
        default_model = "deepseek-v4-flash" if provider == "deepseek" else "gpt-5.4"
        m = model or default_model
        broadcast = self.ctx["broadcast_display"] if self.ctx else None
        msgs = [{"role": "system", "content": system}] + list(messages)
        params = {"model": m, "messages": msgs, "tools": TOOLS_OPENAI, "stream": True}
        if provider != "deepseek" and m.startswith(("o", "gpt-5")):
            params["max_completion_tokens"] = 8192
        else:
            params["max_tokens"] = 1000

        full_text = ""
        tool_calls_acc: dict[int, dict] = {}
        async for chunk in await client.chat.completions.create(**params):
            delta = chunk.choices[0].delta if chunk.choices else None
            if not delta:
                continue
            if delta.content:
                full_text += delta.content
                if broadcast:
                    await broadcast({"type": "ai_response_chunk", "text": full_text, "done": False})
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = tc.index
                    if idx not in tool_calls_acc:
                        tool_calls_acc[idx] = {"id": tc.id or "", "name": tc.function.name or "", "arguments": ""}
                    if tc.function.arguments:
                        tool_calls_acc[idx]["arguments"] += tc.function.arguments
                    if tc.id:
                        tool_calls_acc[idx]["id"] = tc.id
                    if tc.function.name:
                        tool_calls_acc[idx]["name"] = tc.function.name

        tool_uses = []
        for tc in tool_calls_acc.values():
            try:
                inp = json.loads(tc["arguments"]) if tc["arguments"] else {}
            except Exception:
                inp = {}
            tool_uses.append({"id": tc["id"], "name": tc["name"], "input": inp})
        return full_text, tool_uses

    async def get_ai_streaming_with_tools(self, history: list[dict], system: str, provider: str = "claude", model: str | None = None) -> tuple[str, str]:
        """Stream response to display, handle tool calls. Returns (answer, detail)."""
        broadcast = self.ctx["broadcast_display"] if self.ctx else None
        try:
            if provider in ("openai", "deepseek"):
                text, tool_uses = await self._stream_openai(history, system, provider, model)
            else:
                text, tool_uses = await self._stream_claude(history, system, model)
        except Exception as e:
            print(f"  [{provider}] streaming error, falling back: {e}")
            return await self.get_ai_response_with_tools(history, system, provider, model)

        if not tool_uses:
            if broadcast:
                await broadcast({"type": "ai_response_chunk", "text": text, "done": True})
            return text, ""

        # Tool use detected — execute tools and get final response (non-streaming)
        detail_parts = []
        for tu in tool_uses:
            result = execute_tool(tu["name"], tu["input"])
            detail_parts.append(f"[{tu['name']}] {result[:500]}")
            print(f"    tool: {tu['name']}({tu['input']}) → {len(result)} chars")

        if provider in ("openai", "deepseek"):
            return await self._openai_with_tools(history, system, provider, model)
        else:
            return await self._claude_with_tools(history, system, model)

    async def on_audio(self, device: dict, audio: bytes) -> dict | None:
        settings = device.get("settings", {})
        language = settings.get("language", "es")
        stt_model = settings.get("stt_model", "gpt-4o-transcribe")

        if not os.getenv("OPENAI_API_KEY"):
            answer = "Te escuché, pero para entender voz necesito una clave de OpenAI. Mientras, escríbeme."
            return {
                "to_watch": {"type": "response", "question": "(audio)", "answer": answer},
                "to_display": {"type": "ai_response", "question": "", "answer": answer, "speak": True, "audio": None},
            }

        try:
            text = await transcribe(audio, language, model=stt_model)
        except Exception as e:
            print(f"  [transcribe] Error: {e}")
            return {
                "to_watch": {"type": "response", "question": "", "answer": "Error: no pude transcribir el audio."},
                "to_display": {"type": "idle"},
            }

        return await self.on_text(device, text)

    async def on_text(self, device: dict, text: str) -> dict:
        device_id = device.get("_id", "unknown")
        provider, model = _pick_provider(device.get("settings", {}))
        if provider is None:
            answer = _demo_answer(text, device)
            return {
                "to_watch": {"type": "response", "question": text, "answer": answer},
                "to_display": {"type": "ai_response", "question": text, "answer": answer, "speak": True, "audio": None},
            }

        history = _get_history(device_id)
        history.append({"role": "user", "content": text})
        _trim_history(history)

        system = _build_system_prompt(device)

        detail = ""
        try:
            answer, detail = await self.get_ai_streaming_with_tools(history, system, provider, model)
        except Exception as e:
            print(f"  [{provider}] Error: {e}")
            answer = "Ups, algo falló. ¡Intenta de nuevo!"

        history.append({"role": "assistant", "content": answer})
        _trim_history(history)
        _save_histories()

        print(f"  [{provider}] Q: {text} → A: {answer}")

        audio_b64 = None
        if os.getenv("OPENAI_API_KEY"):  # otherwise the display uses the browser's voice
            try:
                audio_bytes = await text_to_speech(answer)
                audio_b64 = base64.b64encode(audio_bytes).decode()
            except Exception as e:
                print(f"  [tts] Error: {e}")

        display_msg = {
            "type": "ai_response",
            "question": text,
            "answer": answer,
            "speak": True,
            "audio": audio_b64,
        }
        if detail:
            display_msg["detail"] = detail

        return {
            "to_watch": {"type": "response", "question": text, "answer": answer},
            "to_display": display_msg,
        }
