"""Custom character slot: validation, storage, served-code import rewriting."""

import pytest

from chattoon.core import custom_character

ZEBRA = """
import * as THREE from "../../vendor/three/three.module.js";
import { Character } from "../rig.js";
export class Zebra extends Character {}
"""


@pytest.fixture(autouse=True)
def data_tmp(monkeypatch, tmp_path):
    monkeypatch.setattr(custom_character, "data_dir", lambda: tmp_path)


def test_save_and_load_round_trip():
    custom_character.save(ZEBRA)
    assert custom_character.exists()
    assert custom_character.load() == ZEBRA
    assert custom_character.version() > 0
    custom_character.remove()
    assert not custom_character.exists()
    assert custom_character.load() == ""


def test_validate_rejects_empty_and_non_character():
    with pytest.raises(custom_character.CustomCharacterError) as e:
        custom_character.save("   ")
    assert e.value.code == "empty"
    with pytest.raises(custom_character.CustomCharacterError) as e:
        custom_character.save("console.log('oi')")
    assert e.value.code == "no-character-class"


def test_served_code_rewrites_builtin_imports():
    custom_character.save(ZEBRA)
    served = custom_character.served_code()
    assert '"./static/vendor/three/three.module.js"' in served
    assert '"./static/overlay/rig.js"' in served
    assert "../../" not in served


def test_fetch_from_link(monkeypatch):
    import io
    assert custom_character.raw_url(
        "https://github.com/pedro-tj/chattoon-personagens/blob/main/zebra.js"
    ) == "https://raw.githubusercontent.com/pedro-tj/chattoon-personagens/main/zebra.js"
    monkeypatch.setattr(custom_character.urllib.request, "urlopen",
                        lambda request, timeout=0: io.BytesIO(ZEBRA.encode()))
    assert custom_character.fetch("https://example.com/zebra.js") == ZEBRA
    with pytest.raises(custom_character.CustomCharacterError) as e:
        custom_character.fetch("http://example.com/zebra.js")
    assert e.value.code == "bad-url"


def test_custom_is_in_the_cast():
    from chattoon.core.characters import CHARACTERS, get_character
    assert get_character("custom").id == "custom"
    assert "custom" in CHARACTERS
    # unknown ids still fall back to Worm
    assert get_character("nope").id == "worm"
