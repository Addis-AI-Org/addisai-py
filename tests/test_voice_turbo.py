import json

import httpx
import pytest

from addisai import VOICE_MODELS, AddisAI, UnprocessableEntityError

TURBO = "addis-voice-2.5-turbo"


def client_with(respond):
    calls = []

    def handler(req):
        calls.append(req)
        return respond(req)

    return AddisAI(api_key="secret", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler))), calls


def body(req):
    return json.loads(req.content)


def clip(model=None):
    data = {"id": "clip_1", "language": "am", "voice_id": "am-hamen"}
    if model:
        data["model"] = model
    return httpx.Response(200, json={"data": data})


def test_exports_the_known_models_default_first():
    assert VOICE_MODELS == ("addis-voice-2", TURBO)


def test_model_is_omitted_when_not_set():
    def respond(req):
        return httpx.Response(200, json={"data": []}) if req.url.path.endswith("/voices") else clip()

    addis, calls = client_with(respond)
    generated = addis.voice.generate(voice_id="am-hamen", text="ሰላም", language="am")
    addis.voice.estimate(voice_id="am-hamen", text="ሰላም", language="am")
    addis.voices.list(language="am")
    assert "model" not in body(calls[0])
    assert "model" not in body(calls[1])
    assert "model" not in calls[2].url.params
    assert generated.model is None


@pytest.mark.parametrize("model", ["addis-voice-2", TURBO])
def test_generate_and_estimate_send_model(model):
    price = 6 if model == TURBO else 5

    def respond(req):
        if req.url.path.endswith("/estimate"):
            return httpx.Response(200, json={"data": {"price_per_audio_minute": price}})
        return clip(model)

    addis, calls = client_with(respond)
    generated = addis.voice.generate(voice_id="am-hamen", text="ሰላም", language="am", model=model)
    estimate = addis.voice.estimate(voice_id="am-hamen", text="ሰላም", language="am", model=model)
    assert [c.url.path for c in calls] == ["/api/v1/voice/generations", "/api/v1/voice/estimate"]
    assert all(body(c)["model"] == model for c in calls)
    assert generated.model == model
    assert estimate["price_per_audio_minute"] == price


def test_turbo_served_by_addis_voice_2_reports_it():
    addis, _ = client_with(lambda req: clip("addis-voice-2"))
    assert addis.voice.generate(voice_id="am-hamen", text="ሰላም", language="am", model=TURBO).model == "addis-voice-2"


def test_voices_list_filters_by_model():
    addis, calls = client_with(lambda req: httpx.Response(200, json={"data": [{"id": "am-hamen", "language": "am"}]}))
    voices = addis.voices.list(model=TURBO)
    assert calls[0].url.path == "/api/v1/voice/voices"
    assert calls[0].url.params["model"] == TURBO
    assert [v["id"] for v in voices] == ["am-hamen"]


def test_future_and_unsupported_models_are_left_to_the_api():
    error = {"error": {"code": "INVALID_REQUEST", "message": "unknown model"}}
    addis, calls = client_with(lambda req: httpx.Response(422, json=error))
    with pytest.raises(UnprocessableEntityError):
        addis.voice.generate(voice_id="am-hamen", text="ሰላም", language="am", model="addis-voice-3")
    with pytest.raises(UnprocessableEntityError):
        addis.voice.generate(voice_id="om-bikila", text="Akkam", language="om", model=TURBO)
    assert [body(c)["model"] for c in calls] == ["addis-voice-3", TURBO]
