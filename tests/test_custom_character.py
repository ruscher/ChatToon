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


LEAO = """
import * as THREE from "../../vendor/three/three.module.js";
import { Character } from "../rig.js";
export class Leao extends Character {}
"""

TUBARAO = """
import { Character } from "../rig.js";
export class Tubarao extends Character {}
"""


def test_collection_keeps_every_character(tmp_path):
    zebra = custom_character.add(ZEBRA, "Zebra de cartola", "tux")
    leao = custom_character.add(LEAO, "Leão fofo", "cat")
    saved = custom_character.characters()
    assert [c["name"] for c in saved] == ["Zebra de cartola", "Leão fofo"]
    assert leao["active"] and custom_character.load() == LEAO
    # switching back keeps the other saved and selectable, no re-import
    custom_character.set_active(zebra["id"])
    assert custom_character.load() == ZEBRA
    assert [c["id"] for c in custom_character.characters()] == [zebra["id"], leao["id"]]
    assert custom_character.load(leao["id"]) == LEAO
    # adding a third keeps the first two
    custom_character.add(TUBARAO, "Tubarão", "dog")
    assert len(custom_character.characters()) == 3
    assert custom_character.load(zebra["id"]) == ZEBRA
    assert custom_character.load(leao["id"]) == LEAO


def test_same_name_never_overwrites():
    first = custom_character.add(ZEBRA, "Zebra", "tux")
    second = custom_character.add(LEAO, "Zebra", "cat")
    assert first["id"] != second["id"]
    assert custom_character.load(first["id"]) == ZEBRA
    assert len(custom_character.characters()) == 2


def test_version_changes_on_switch():
    zebra = custom_character.add(ZEBRA, "Zebra", "tux")
    leao = custom_character.add(LEAO, "Leão", "cat")
    on_leao = custom_character.version()
    custom_character.set_active(zebra["id"])
    assert custom_character.version() != on_leao
    custom_character.set_active(leao["id"])
    assert custom_character.version() == on_leao


def test_remove_only_that_character():
    zebra = custom_character.add(ZEBRA, "Zebra", "tux")
    leao = custom_character.add(LEAO, "Leão", "cat")  # active
    now = custom_character.remove(leao["id"])
    assert now["id"] == zebra["id"]  # the survivor takes over
    assert custom_character.load() == ZEBRA
    assert custom_character.remove(zebra["id"]) is None
    assert not custom_character.exists()


def test_legacy_single_slot_migrates(tmp_path):
    # a character saved by the old version, before the collection existed
    (tmp_path / "custom-character.js").write_text(ZEBRA, encoding="utf-8")
    saved = custom_character.characters("Zebra de cartola", "tux")
    assert len(saved) == 1
    assert saved[0]["name"] == "Zebra de cartola" and saved[0]["active"]
    assert custom_character.load() == ZEBRA
    assert custom_character.served_code() != ""
    # the legacy file is kept as a backup
    assert (tmp_path / "custom-character.js").read_text(encoding="utf-8") == ZEBRA
    # and new characters join it instead of replacing it
    custom_character.add(LEAO, "Leão fofo", "cat")
    assert [c["name"] for c in custom_character.characters()] == ["Zebra de cartola", "Leão fofo"]


def test_update_edits_only_that_entry():
    zebra = custom_character.add(ZEBRA, "Zebra", "tux")
    leao = custom_character.add(LEAO, "Leão", "cat")
    custom_character.update(zebra["id"], TUBARAO, "Zebra", "tux")
    assert custom_character.load(zebra["id"]) == TUBARAO
    assert custom_character.load(leao["id"]) == LEAO
    with pytest.raises(custom_character.CustomCharacterError):
        custom_character.set_active("nao-existe")
