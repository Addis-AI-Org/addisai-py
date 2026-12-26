"""Contract tests against the live public API with a real key. They spend a little credit (about 35 short
generations, 16 short transcriptions, 7 HTTP streams, 7 real-time turns and 56 one-sentence translations), so they run only when ``ADDIS_CONTRACT_API_KEY`` is set: by hand, or
from the manual ``contract`` workflow. Never point them at a load test."""
import io
import os
import typing
import wave
from concurrent.futures import ThreadPoolExecutor
from itertools import permutations

import pytest

from addisai import DEFAULT_VOICES, REALTIME_LANGUAGES, VOICE_LANGUAGES, VOICES, AddisAI, TranslateLanguage, ulid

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


def test_speaker_labels_swahili_upload(addis, swahili_talk):
    check_two_speakers(addis.scribe.transcribe(audio=("talk.wav", wav_file(swahili_talk), "audio/wav"), language="sw",
                                               speakers=True, request_id=ulid()))


def test_speaker_labels_swahili_live(addis, swahili_talk):
    with addis.scribe.connect(language="sw", speakers=True, request_id=ulid()) as live:
        for start in range(0, len(swahili_talk), 10240):  # 320 ms frames
            live.send_audio(swahili_talk[start:start + 10240])
        live.finish()
        lines = [line for event in live if event["type"] == "transcript.segment" for line in event["segments"]]
        check_two_speakers(live.completion)
    assert {line["speaker"] for line in lines if line["speaker"] is not None} == {1, 2}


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


TRANSLATE_LANGUAGES = typing.get_args(TranslateLanguage)
SENTENCE = "The health center opens tomorrow morning at eight. Please bring your child."


@pytest.fixture(scope="module")
def translations(addis):
    """SENTENCE from English into each language, then from each of those into every other: {(source, target): result}.
    A failed call is kept as its exception, so one bad pair does not hide the rest."""
    def translate(job):
        source, target, text = job
        try:
            return addis.translate.create(text=text, source=source, target=target)
        except Exception as error:  # noqa: BLE001
            return error

    def run(jobs):
        with ThreadPoolExecutor(max_workers=4) as pool:
            return dict(zip([job[:2] for job in jobs], pool.map(translate, jobs)))

    done = run([("en", target, SENTENCE) for target in TRANSLATE_LANGUAGES if target != "en"])
    texts = {target: out["text"] for (_, target), out in done.items() if not isinstance(out, Exception)}
    done.update(run([(source, target, texts[source]) for source, target in permutations(TRANSLATE_LANGUAGES, 2)
                     if source in texts]))
    return done


@pytest.mark.parametrize("source,target", list(permutations(TRANSLATE_LANGUAGES, 2)))
def test_translates_every_direction(translations, source, target):
    """Checks that an answer comes back in the right script and is not a copy. It cannot judge the wording."""
    out = translations.get((source, target))
    assert out is not None, f"no {source} text to start from: en -> {source} failed"
    if isinstance(out, Exception):
        raise out
    print(f"{source} -> {target} [{out['quality']}]: {out['text']}")
    assert (out["source_language"], out["target_language"]) == (source, target)
    letters = [char for char in out["text"] if char.isalpha()]
    ethiopic = sum("\u1200" <= char <= "\u139f" for char in letters)
    assert len(letters) > 20
    assert (ethiopic / len(letters) > 0.9) if target in ("am", "ti") else (ethiopic == 0)
    same_source = [other["text"] for (start, _), other in translations.items()
                   if start == source and not isinstance(other, Exception)]
    assert same_source.count(out["text"]) == 1, f"{source}: the same text came back for two languages"
