from openai import AsyncOpenAI

_client = None
_voice = "coral"

VOICES = [
    {"id": "alloy", "label": "Alloy — Neutral & balanced"},
    {"id": "ash", "label": "Ash — Soft & clear"},
    {"id": "ballad", "label": "Ballad — Warm & expressive"},
    {"id": "cedar", "label": "Cedar — Natural & conversational"},
    {"id": "coral", "label": "Coral — Warm & friendly"},
    {"id": "echo", "label": "Echo — Smooth & resonant"},
    {"id": "fable", "label": "Fable — Storyteller"},
    {"id": "marin", "label": "Marin — Professional & clear"},
    {"id": "nova", "label": "Nova — Energetic & bright"},
    {"id": "onyx", "label": "Onyx — Deep & authoritative"},
    {"id": "sage", "label": "Sage — Calm & wise"},
    {"id": "shimmer", "label": "Shimmer — Light & cheerful"},
    {"id": "verse", "label": "Verse — Versatile & dynamic"},
]


def _get_client():
    global _client
    if _client is None:
        _client = AsyncOpenAI()
    return _client


def reset_client():
    global _client
    _client = None


def get_voice() -> str:
    return _voice


def set_voice(voice: str):
    global _voice
    _voice = voice


TTS_INSTRUCTIONS = (
    "Eres la voz de un asistente de smartwatch inteligente. "
    "Habla en español mexicano con un tono ligeramente robótico y futurista, "
    "como una IA avanzada — preciso, eficiente, con cadencia digital. "
    "Pausas cortas entre frases. Sin emoción exagerada. "
    "Claro, directo, con un sutil toque sintético."
)


async def text_to_speech(
    text: str,
    voice: str | None = None,
    instructions: str = TTS_INSTRUCTIONS,
) -> bytes:
    response = await _get_client().audio.speech.create(
        model="gpt-4o-mini-tts",
        voice=voice or _voice,
        input=text,
        instructions=instructions,
        response_format="mp3",
    )
    return response.content
