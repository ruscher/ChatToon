"""Text on screen: speech bubble, film-style subtitle, both, or none.

Config (overlay for OBS, display for the desktop window), migration from the old
show_bubble switch, and the real overlay page in a headless browser.
"""

import json

from chattoon.core.config import (TEXT_DISPLAY_MODES, DisplaySettings, OverlaySettings, Settings,
                                  normalize_text_display)

import pytest

from .test_overlay_render import find_browser, run_page


def test_defaults_keep_the_bubble():
    assert OverlaySettings().text_display == "bubble"
    assert DisplaySettings().text_display == "bubble"
    assert OverlaySettings().show_bubble is True


def test_every_mode_roundtrips_and_syncs_the_legacy_switch(tmp_path):
    for mode in TEXT_DISPLAY_MODES:
        s = Settings()
        s.overlay.text_display = mode
        s.display.text_display = mode
        path = tmp_path / "s.json"
        s.save(path)
        loaded = Settings.load(path)
        assert loaded.overlay.text_display == mode
        assert loaded.display.text_display == mode
        assert loaded.overlay.show_bubble is (mode in ("bubble", "both"))
        assert loaded.display.show_bubble is (mode in ("bubble", "both"))


def test_old_config_without_text_display_keeps_the_switch_meaning(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"overlay": {"show_bubble": False}, "display": {"show_bubble": False}}))
    s = Settings.load(path)
    assert s.overlay.text_display == "none" and s.display.text_display == "none"
    path.write_text(json.dumps({"overlay": {"show_bubble": True}, "display": {}}))
    s = Settings.load(path)
    assert s.overlay.text_display == "bubble" and s.display.text_display == "bubble"


def test_unknown_mode_falls_back_to_the_switch():
    assert normalize_text_display("subtitle") == "subtitle"
    assert normalize_text_display("banana") == "bubble"
    assert normalize_text_display("banana", show_bubble=False) == "none"
    assert normalize_text_display(None, show_bubble=False) == "none"
    assert OverlaySettings(text_display="banana").text_display == "bubble"


@pytest.mark.skipif(find_browser() is None, reason="needs Chrome or Chromium")
def test_overlay_shows_bubble_subtitle_both_or_none():
    async def check(page, url, _):
        out = {}
        for mode in TEXT_DISPLAY_MODES:
            await page.open(f"{url}?demo=tux&capture=1")
            await page.eval(f"chattoonCapture.config({{textDisplay: '{mode}'}}); chattoonCapture.advance(0.2)")
            speak = {"type": "speak", "kind": "reply", "id": mode, "text": "Olá, pessoal!",
                     "emotion": "happy", "duration": 2, "envelope": [], "fps": 50}
            await page.eval(f"chattoonCapture.speak({json.dumps(speak)}); chattoonCapture.advance(0.4)")
            out[mode] = (await page.eval("chattoonCapture.bubble()"),
                         await page.eval("chattoonCapture.subtitle()"))
            # same timing as the bubble: after the line ends it lingers, then goes away
            await page.eval("chattoonCapture.done(); chattoonCapture.advance(3)")
            out[mode + "-gone"] = (await page.eval("chattoonCapture.bubble()"),
                                   await page.eval("chattoonCapture.subtitle()"))
        # the desktop window carries its mode in the URL
        await page.open(f"{url}?demo=tux&capture=1&role=desktop&text=subtitle")
        await page.eval("chattoonCapture.advance(0.2)")
        speak = {"type": "speak", "kind": "reading", "id": "d", "author": "Ana", "text": "Oi, tudo bem?",
                 "duration": 2, "envelope": [], "fps": 50}
        await page.eval(f"chattoonCapture.speak({json.dumps(speak)}); chattoonCapture.advance(0.4)")
        out["desktop"] = (await page.eval("chattoonCapture.bubble()"),
                          await page.eval("chattoonCapture.subtitle()"))
        return out, page.errors

    out, errors = run_page(check, timeout=180)
    assert errors == []
    assert out["bubble"][0] and out["bubble"][1] is None
    assert out["subtitle"][0] is None and "Olá" in out["subtitle"][1]["text"]
    assert out["both"][0] and out["both"][1]
    assert out["none"] == (None, None)
    for mode in TEXT_DISPLAY_MODES:
        assert out[mode + "-gone"] == (None, None), mode
    assert out["desktop"][0] is None and out["desktop"][1]["author"].startswith("Ana")
