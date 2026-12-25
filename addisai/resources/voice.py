"""Voice / text-to-speech resource."""
from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional

from .._clip import VoiceClip, map_clip
from .._exceptions import AddisAIError
from .._idempotency import ulid
from .._languages import (RealtimeLanguage, VoiceLanguage, validate_realtime_language, validate_voice_id,
                          validate_voice_language)
from .._streaming import AudioStream
from .._transport import Options, Transport, unwrap_data

_VOICE_TIMEOUT_FLOOR = 95.0  # seconds

#: Text-to-speech model IDs this SDK release knows about, default first. ``model`` is a plain string, so new IDs work
#: without an SDK release; the API is the source of truth and answers ``422 INVALID_REQUEST`` for an unknown model or a
#: language or voice the model does not support.
#:
#: - ``"addis-voice-2"``: Addis Voices 2, the default when ``model`` is omitted.
#: - ``"addis-voice-2.5-turbo"``: Addis Voice 2.5 Turbo, lower latency, in Amharic, Afaan Oromo and Tigrinya
#:   (``language="am"``, ``"om"`` or ``"ti"``) with the voices
#:   ``voices.list(model="addis-voice-2.5-turbo")`` returns, at 6 ETB per audio minute.
VOICE_MODELS = ("addis-voice-2", "addis-voice-2.5-turbo")


def _model_field(model: Optional[str]) -> Dict[str, str]:
    return {} if model is None else {"model": model}


class Voice:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self.clips = Clips(transport)

    def generate(
        self,
        *,
        voice_id: str,
        text: str,
        language: VoiceLanguage,
        output_format: str = "mp3_44100",
        voice_settings: Optional[Dict[str, float]] = None,
        client_request_id: Optional[str] = None,
        model: Optional[str] = None,
        request_options: Optional[Options] = None,
    ) -> VoiceClip:
        """Synthesize speech and return the generated clip.

        ``model``: ``"addis-voice-2"`` (the default when omitted) or ``"addis-voice-2.5-turbo"`` (Amharic,
        Afaan Oromo and Tigrinya); see :data:`VOICE_MODELS`. Sent only when set. ``clip.model`` is the model actually
        used."""
        validate_voice_language(language)
        validate_voice_id(voice_id, language)
        crid = client_request_id or ulid()
        body = {
            "text": text,
            "language": language,
            "voice_id": voice_id,
            "output_format": output_format,
            "voice_settings": voice_settings,
            "stream": False,
            "client_request_id": crid,
            **_model_field(model),
        }
        data = unwrap_data(
            self._transport.request(
                "POST",
                "/api/v1/voice/generations",
                json=body,
                timeout_floor=_VOICE_TIMEOUT_FLOOR,
                options=request_options,
            )
        )
        return map_clip(data, self._transport.http_client, crid)

    def stream(self, *, voice_id: str, text: str, language: RealtimeLanguage,
               output_format: str = "mp3_44100", voice_settings: Optional[Dict[str, float]] = None,
               client_request_id: Optional[str] = None, request_options: Optional[Options] = None) -> AudioStream:
        """Yield MP3 phrases as they arrive. metadata is set after billing completes.

        Streaming covers every voice language."""
        validate_realtime_language(language)
        validate_voice_id(voice_id, language)
        if output_format != "mp3_44100":
            raise AddisAIError("voice.stream supports MP3. Use voice.generate for other formats.")
        body = {"text": text, "language": language, "voice_id": voice_id,
                "output_format": output_format, "voice_settings": voice_settings,
                "client_request_id": client_request_id or ulid()}
        return AudioStream(self._transport, body, {"timeout": 190, **(request_options or {})},
                           path="/api/v1/voice/generations/stream", voice=True)

    def estimate(
        self,
        *,
        voice_id: str,
        text: str,
        language: VoiceLanguage,
        output_format: str = "mp3_44100",
        model: Optional[str] = None,
        request_options: Optional[Options] = None,
    ) -> Dict[str, Any]:
        """Pre-flight cost estimate; with ``model`` set it uses that model's price."""
        validate_voice_language(language)
        validate_voice_id(voice_id, language)
        body = {"text": text, "language": language, "voice_id": voice_id, "output_format": output_format,
                **_model_field(model)}
        return unwrap_data(
            self._transport.request("POST", "/api/v1/voice/estimate", json=body, options=request_options)
        )

    def usage(self, *, request_options: Optional[Options] = None) -> Dict[str, Any]:
        return unwrap_data(
            self._transport.request("GET", "/api/v1/voice/usage", options=request_options)
        )


class Clips:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def list(
        self,
        *,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        language: Optional[VoiceLanguage] = None,
        voice_id: Optional[str] = None,
        request_options: Optional[Options] = None,
    ) -> "ClipPage":
        if language is not None:
            validate_voice_language(language)
        def fetch(cur: Optional[str]) -> Dict[str, Any]:
            query = {"limit": limit, "cursor": cur, "language": language, "voice_id": voice_id}
            return self._transport.request(
                "GET", "/api/v1/voice/clips", query=query, options=request_options
            )

        return ClipPage(self._transport, fetch, fetch(cursor))

    def get(self, clip_id: str, *, request_options: Optional[Options] = None) -> VoiceClip:
        data = unwrap_data(
            self._transport.request(
                "GET", f"/api/v1/voice/clips/{clip_id}", options=request_options
            )
        )
        return map_clip(data, self._transport.http_client)

    def download(self, clip_id: str, *, request_options: Optional[Options] = None) -> bytes:
        return self.get(clip_id, request_options=request_options).content()

    def delete(self, clip_id: str, *, request_options: Optional[Options] = None) -> None:
        self._transport.request(
            "DELETE", f"/api/v1/voice/clips/{clip_id}", raw=True, options=request_options
        )


class ClipPage:
    """Iterable that auto-paginates across all clip pages."""

    def __init__(self, transport: Transport, fetch, first: Dict[str, Any]) -> None:
        self._transport = transport
        self._fetch = fetch
        self._first = first

    @property
    def data(self) -> List[VoiceClip]:
        return [map_clip(c, self._transport.http_client) for c in (self._first.get("data") or [])]

    @property
    def next_cursor(self) -> Optional[str]:
        return (self._first.get("meta") or {}).get("next_cursor")

    def __iter__(self) -> Iterator[VoiceClip]:
        page = self._first
        while True:
            for raw in page.get("data") or []:
                yield map_clip(raw, self._transport.http_client)
            cursor = (page.get("meta") or {}).get("next_cursor")
            if not cursor:
                return
            page = self._fetch(cursor)
