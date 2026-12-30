"""Show/hide the character: text-only mode (bubble and/or subtitle, no avatar).

Config (overlay for OBS, display for the desktop window), migration from configs
saved before the option existed, and the real overlay page in a headless browser.
"""

import json

import pytest

from chattoon.core.config import DisplaySettings, OverlaySettings, Settings

from .test_overlay_render import find_browser, run_page


def test_defaults_keep_the_character():
    assert OverlaySettings().show_character is True
    assert DisplaySettings().show_character is True


def test_hidden_character_roundtrips(tmp_path):
    s = Settings()
    s.overlay.show_character = False
    s.display.show_character = False
    path = tmp_path / "s.json"
    s.save(path)
    loaded = Settings.load(path)
    assert loaded.overlay.show_character is False
    assert loaded.display.show_character is False


def test_old_config_without_the_option_keeps_the_character(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"overlay": {"text_display": "subtitle"}, "display": {}}))
    s = Settings.load(path)
    assert s.overlay.show_character is True and s.display.show_character is True


def test_garbage_value_falls_back_to_showing():
    assert OverlaySettings(show_character="banana").show_character is True
    assert DisplaySettings(show_character=None).show_character is True
    assert OverlaySettings(show_character=False).show_character is False


@pytest.mark.skipif(find_browser() is None, reason="needs Chrome or Chromium")
def test_overlay_text_only_modes():
    async def check(page, url, _):
        out = {}
        speak = {"type": "speak", "kind": "reply", "id": "x", "text": "Olá, pessoal!",
                 "emotion": "happy", "duration": 2, "envelope": [], "fps": 50}
        for mode in ("bubble", "subtitle", "both", "none"):
            await page.open(f"{url}?demo=tux&capture=1")
            await page.eval(
                f"chattoonCapture.config({{textDisplay: '{mode}', showCharacter: false}});"
                " chattoonCapture.advance(0.2)")
            await page.eval(f"chattoonCapture.speak({json.dumps(speak)}); chattoonCapture.advance(0.4)")
            out[mode] = (await page.eval("chattoonCapture.characterVisible()"),
                         await page.eval("chattoonCapture.bubble()"),
                         await page.eval("chattoonCapture.subtitle()"))
        # turning the character back on mid-session shows it again
        await page.eval("chattoonCapture.config({showCharacter: true}); chattoonCapture.advance(0.2)")
        out["back"] = await page.eval("chattoonCapture.characterVisible()")
        # the desktop window carries it in the URL
        await page.open(f"{url}?demo=tux&capture=1&role=desktop&text=subtitle&character=0")
        await page.eval("chattoonCapture.advance(0.2)")
        await page.eval(f"chattoonCapture.speak({json.dumps(speak)}); chattoonCapture.advance(0.4)")
        out["desktop"] = (await page.eval("chattoonCapture.characterVisible()"),
                          await page.eval("chattoonCapture.bubble()"),
                          await page.eval("chattoonCapture.subtitle()"))
        return out, page.errors

    out, errors = run_page(check)
    assert not errors, errors
    for mode in ("bubble", "subtitle", "both", "none"):
        visible, bubble, subtitle = out[mode]
        assert visible is False, mode
        assert (bubble is not None) is (mode in ("bubble", "both")), mode
        assert (subtitle is not None) is (mode in ("subtitle", "both")), mode
    # the lone bubble is centred, not floating where the head was
    bubble = out["bubble"][1]
    assert abs(bubble["x"] + bubble["width"] / 2 - 320) < 80, bubble
    assert out["back"] is True
    visible, bubble, subtitle = out["desktop"]
    assert visible is False and bubble is None and subtitle is not None
