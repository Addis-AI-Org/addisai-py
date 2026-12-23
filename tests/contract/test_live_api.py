"""Contract tests against the live public API with a real key. They spend a little credit (about 35 short
generations, 16 short transcriptions, 7 HTTP streams and 7 real-time turns), so they run only when ``ADDIS_CONTRACT_API_KEY`` is set: by hand, or
from the manual ``contract`` workflow. Never point them at a load test."""
import io
import json
import os
import wave

import httpx
import pytest

from addisai import DEFAULT_VOICES, REALTIME_LANGUAGES, VOICE_LANGUAGES, VOICES, AddisAI, ulid

KEY = os.environ.get("ADDIS_CONTRACT_API_KEY")
pytestmark = pytest.mark.skipif(not KEY, reason="set ADDIS_CONTRACT_API_KEY to run live contract tests")

# Each text was checked by a round trip through Scribe in its language. Never shorter than ~12 letters:
# very short phrases can come out wrong.
TEXT = {
    "am": "ሰላም፣ እንኳን ወደ አዲስ ኤአይ በደህና መጡ።",
    "om": "Nagaa, gara Addis AI baga nagaan dhuftan.",
    "ti": "ሰላም፣ እንቋዕ ብደሓን መጻእኩም። ሎሚ ጽቡቕ መዓልቲ እዩ።",
    "sw": "Habari, karibu sana. Leo ni siku nzuri ya kujifunza kitu kipya pamoja.",
    "ha": "Barka da zuwa. Yau rana ce mai kyau don koyon sabon abu tare.",
    "sid": "Kunino babbaxxinno sidaamu budu tima, adonna shaanu babbaxxinno sidaamu budi sagale leeltawo yaate.",
    "wal": "Giyaa giddon daro asay shammes, baassi koshshiyabaa bayzzes.",
}
LAUNCH = ("ti", "sw", "ha", "sid", "wal")


@pytest.fixture(scope="module")
def addis():
    with AddisAI(api_key=KEY, base_url=os.environ.get("ADDIS_BASE_URL")) as client:
        yield client


@pytest.fixture(scope="module")
def speech(addis):
    """One 16 kHz clip per language from its default voice, reused as Scribe input: (WAV file, raw PCM)."""
    clips = {}
    for language in VOICE_LANGUAGES:
        clip = addis.voice.generate(voice_id=DEFAULT_VOICES[language], text=TEXT[language], language=language,
                                    output_format="pcm_16000")
        data = clip.content()
        with wave.open(io.BytesIO(data)) as wav:
            assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
            clips[language] = (data, wav.readframes(wav.getnframes()))
        assert len(clips[language][1]) > 32000, f"{language}: under one second of audio"
    return clips


@pytest.mark.parametrize("language", VOICE_LANGUAGES)
def test_catalog_matches_the_sdk_mirror(addis, language):
    live = [voice["id"] for voice in addis.voices.list(language=language) if voice.get("language") == language]
    assert set(live) == set(VOICES[language]), f"{language}: catalog drift"
    defaults = [voice["id"] for voice in addis.voices.list(language=language) if voice.get("is_default")]
    assert defaults == [DEFAULT_VOICES[language]]


@pytest.mark.parametrize("voice_id", [v for language in LAUNCH for v in VOICES[language]])
def test_every_launch_voice_synthesizes(addis, voice_id):
    language = voice_id.split("-", 1)[0]
    clip = addis.voice.generate(voice_id=voice_id, text=TEXT[language], language=language)
    assert (clip.voice_id, clip.language) == (voice_id, language)
    assert len(clip.content()) > 4000


@pytest.mark.parametrize("language", VOICE_LANGUAGES)
def test_upload_transcribes_each_language(addis, speech, language):
    result = addis.scribe.transcribe(audio=("speech.wav", speech[language][0], "audio/wav"), language=language,
                                     request_id=ulid())
    assert result.get("language", "am") == language  # Amharic, the default, is not echoed
    assert result["text"].strip(), f"{language}: empty transcript"


@pytest.mark.parametrize("language", VOICE_LANGUAGES)
def test_live_session_transcribes_each_language(addis, speech, language):
    with addis.scribe.connect(language=language, request_id=ulid()) as live:
        audio = speech[language][1]
        for start in range(0, len(audio), 10240):  # 320 ms frames
            live.send_audio(audio[start:start + 10240])
        live.finish()
        for _ in live:
            pass
        assert live.completion["text"].strip(), f"{language}: empty live transcript"


@pytest.fixture(scope="module")
def swahili_talk(addis):
    """Two Swahili voices taking turns, as 16 kHz PCM."""
    voices = [addis.voice.generate(voice_id=voice_id, text=TEXT["sw"], language="sw", output_format="pcm_16000")
              for voice_id in ("sw-rashid", "sw-neema")]
    turns = []
    for clip in voices:
        with wave.open(io.BytesIO(clip.content())) as wav:
            turns.append(wav.readframes(wav.getnframes()))
    pause = bytes(2 * 16000)  # one second of quiet
    return pause.join(turns * 2)


def wav_file(pcm):
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(pcm)
    return out.getvalue()


def check_two_speakers(result):
    labels = [segment.get("speaker") for segment in result["segments"]]
    print("speakers:", result["speakers"], "segment labels:", labels)
    assert result["speakers"] == 2
    assert {label for label in labels if label is not None} == {1, 2}


def live_with_speakers(pcm, language):
    """A labelled live session over the documented HTTP and WebSocket calls: the SDK has no live ``speakers`` option."""
    from websocket import create_connection  # the realtime extra

    base = (os.environ.get("ADDIS_BASE_URL") or "https://api.addisassistant.com").rstrip("/")
    response = httpx.post(base + "/api/v1/scribe/sessions", headers={"x-api-key": KEY}, timeout=30, json={
        "backend": "turbo", "chunk": "320ms", "request_id": ulid(), "language": language, "speakers": True})
    response.raise_for_status()
    ticket = response.json()["data"]
    socket = create_connection(ticket["websocket_url"], timeout=60)
    try:
        socket.send(json.dumps({"type": "session.authenticate", "token": ticket["token"]}))
        assert json.loads(socket.recv())["type"] == "session.created"
        for start in range(0, len(pcm), 10240):  # 320 ms frames
            socket.send_binary(pcm[start:start + 10240])
        socket.send(json.dumps({"type": "audio.finish"}))
        while True:
            event = json.loads(socket.recv())
            assert event["type"] != "error", event
            if event["type"] == "transcript.completed":
                return event["data"]
    finally:
        socket.close()


def test_speaker_labels_swahili_upload(addis, swahili_talk):
    check_two_speakers(addis.scribe.transcribe(audio=("talk.wav", wav_file(swahili_talk), "audio/wav"), language="sw",
                                               speakers=True, request_id=ulid()))


def test_speaker_labels_swahili_live(swahili_talk):
    check_two_speakers(live_with_speakers(swahili_talk, "sw"))


@pytest.mark.parametrize("language", REALTIME_LANGUAGES)
def test_streaming_languages_stream(addis, language):
    audio = addis.voice.stream(voice_id=DEFAULT_VOICES[language], text=TEXT[language], language=language)
    assert len(audio.read()) > 4000


@pytest.mark.parametrize("language", REALTIME_LANGUAGES)
def test_realtime_sessions_speak(addis, language):
    with addis.realtime.connect(voice_id=DEFAULT_VOICES[language], language=language, max_text_characters=200) as voice:
        audio = b"".join(voice.speak(TEXT[language], ulid()))
        assert len(audio) > 4000, f"{language}: realtime returned {len(audio)} bytes"
        assert voice.last_completion is not None
