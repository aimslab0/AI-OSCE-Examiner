"""Speech input and output. Raw audio is never stored in the exam database."""
from base64 import b64encode
import os
from pathlib import Path

from .ai_examiner import live_enabled


class SpeechError(Exception):
    pass


def transcribe(upload, language):
    from openai import OpenAI, OpenAIError

    extension = Path(upload.name).suffix.lower()
    if extension not in {".webm", ".wav", ".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".ogg", ".flac"}:
        raise SpeechError("Unsupported audio format.")
    if not 0 < upload.size <= 24_000_000:
        raise SpeechError("Audio must be nonempty and at most 24 MB.")
    try:
        with OpenAI(api_key=os.environ["OPENAI_API_KEY"].strip(), timeout=20, max_retries=0) as client:
            result = client.audio.transcriptions.create(
                model="whisper-1", language=language,
                file=("answer" + extension, upload.read(), upload.content_type),
            )
        return (result.text or "").strip()
    except OpenAIError as exc:
        raise SpeechError("Transcription unavailable. Retry with a browser transcript.") from exc


def speech(text):
    audio = None
    if live_enabled() and text and len(text) <= 4096:
        from openai import OpenAI, OpenAIError

        try:
            with OpenAI(api_key=os.environ["OPENAI_API_KEY"].strip(), timeout=15, max_retries=0) as client:
                response = client.audio.speech.create(
                    model="tts-1", voice="alloy", input=text, response_format="mp3"
                )
            if response.content:
                audio = b64encode(response.content).decode("ascii")
        except OpenAIError:
            # A saved answer must never be retried because speech output failed.
            pass
    return {"ai_text": text, "audio_base64": audio, "use_browser_tts": audio is None}

