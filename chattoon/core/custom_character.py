"""A custom character slot: paste character code, it becomes a seventh cast member.

The streamer pastes the same kind of module the built-in characters are
(``characters/*.js``: a class extending ``Character`` from ``rig.js``). The code
is kept in the data folder, outside the installation, so updates never erase
it, and the overlay server serves it under the overlay token. It runs in the
overlay page (preview/OBS), so only code the streamer trusts belongs here —
the interface says so before saving.
"""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from .config import data_dir

MAX_BYTES = 512 * 1024


class CustomCharacterError(RuntimeError):
    """A problem with pasted code, with a stable code the interface translates."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def code_path() -> Path:
    return data_dir() / "custom-character.js"


def exists() -> bool:
    path = code_path()
    return path.is_file() and path.stat().st_size > 0


def version() -> int:
    """Cache-buster for the overlay: changes whenever the code is saved."""
    try:
        return int(code_path().stat().st_mtime)
    except OSError:
        return 0


def validate(code: str) -> None:
    if not code.strip():
        raise CustomCharacterError("empty")
    if len(code.encode("utf-8")) > MAX_BYTES:
        raise CustomCharacterError("too-large")
    if not re.search(r"class\s+\w+\s+extends\s+Character\b", code) \
            and "export default" not in code:
        raise CustomCharacterError("no-character-class")


def raw_url(url: str) -> str:
    """A GitHub file page becomes its raw address; anything else stays as-is."""
    match = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/(.+)", url.strip())
    return f"https://raw.githubusercontent.com/{match.group(1)}/{match.group(2)}" if match else url.strip()


def fetch(url: str) -> str:
    """Download character code from a link the streamer pasted (HTTPS only)."""
    url = raw_url(url)
    if urlparse(url).scheme != "https":
        raise CustomCharacterError("bad-url")
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "ChatToon"})
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read(MAX_BYTES + 1)
    except Exception as e:
        raise CustomCharacterError("download-failed", str(e)) from e
    if len(data) > MAX_BYTES:
        raise CustomCharacterError("too-large")
    try:
        code = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise CustomCharacterError("not-text") from e
    validate(code)
    return code


def save(code: str) -> Path:
    validate(code)
    path = code_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")
    return path


def load() -> str:
    try:
        return code_path().read_text(encoding="utf-8")
    except OSError:
        return ""


def remove() -> None:
    code_path().unlink(missing_ok=True)


# Pasted code is written as if it lived in overlay/characters/, like the
# built-ins. Served from /o/<token>/custom-character.js its relative imports
# would point elsewhere, so the known ones are rewritten to the static tree.
_REWRITES = (
    ("../../vendor/", "./static/vendor/"),
    ("../vendor/", "./static/vendor/"),
    ("../rig.js", "./static/overlay/rig.js"),
    ("./rig.js", "./static/overlay/rig.js"),
    ("./shapes.js", "./static/overlay/characters/shapes.js"),
)


def served_code() -> str:
    code = load()
    for old, new in _REWRITES:
        code = code.replace(f'"{old}', f'"{new}').replace(f"'{old}", f"'{new}")
    return code
