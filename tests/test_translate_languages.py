import json
import typing
from itertools import permutations
from pathlib import Path

import httpx
import pytest

from addisai import AddisAI, TranslateLanguage

LANGUAGES = ("am", "om", "ti", "sw", "ha", "sid", "wal", "en")


def test_type_lists_the_seven_languages_plus_english():
    assert typing.get_args(TranslateLanguage) == LANGUAGES


@pytest.mark.parametrize("source,target", list(permutations(LANGUAGES, 2)))
def test_every_direction_reaches_the_api_unchanged(source, target):
    def handler(req):
        assert req.url.path == "/api/v1/translate"
        assert json.loads(req.content) == {"text": "Hello", "source_language": source, "target_language": target}
        return httpx.Response(200, json={"status": "success", "data": {
            "translation": "x", "source_language": source, "target_language": target, "quality": "high"}})

    addis = AddisAI(api_key="sk_test_123", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = addis.translate.create(text="Hello", source=source, target=target)
    assert (out["text"], out["source_language"], out["target_language"]) == ("x", source, target)


def test_readme_names_every_translation_language():
    readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    assert "# " + "|".join(LANGUAGES) + "\n" in readme
