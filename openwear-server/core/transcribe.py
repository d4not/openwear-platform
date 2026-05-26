import io

from openai import AsyncOpenAI

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = AsyncOpenAI()
    return _client


def reset_client():
    global _client
    _client = None


async def transcribe(audio_bytes: bytes, language: str = "es", model: str = "gpt-4o-transcribe") -> str:
    buf = io.BytesIO(audio_bytes)
    buf.name = "audio.wav"
    response = await _get_client().audio.transcriptions.create(
        model=model,
        file=buf,
        language=language,
    )
    return response.text
