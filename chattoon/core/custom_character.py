"""A collection of custom characters: paste character code, it joins the cast.

The streamer pastes the same kind of module the built-in characters are
(``characters/*.js``: a class extending ``Character`` from ``rig.js``). Several
characters can be saved side by side in the data folder, outside the
installation, so updates never erase them; one of them is *active* and is the
one the overlay server serves under the overlay token. Adding or switching
characters never deletes or overwrites another saved character. The code runs
in the overlay page (preview/OBS), so only code the streamer trusts belongs
here — the interface asks for that confirmation before saving.

Older versions kept a single ``custom-character.js``. The first time the
collection is read, that file is copied in as the first (active) character and
left in place as a backup, so nothing saved before is lost.

The index is only a catalogue: the character files themselves are the real
collection. Every index write also refreshes ``index.json.bak``, and a
corrupt, empty or incomplete index is rebuilt from that backup and from the
``*.js`` files on disk instead of presenting an empty collection (which the
next save would then make permanent). The unreadable file is kept beside the
repaired one as ``index.json.corrompido`` for inspection.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import unicodedata
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from .config import data_dir

log = logging.getLogger(__name__)

MAX_BYTES = 512 * 1024


class CustomCharacterError(RuntimeError):
    """A problem with pasted code, with a stable code the interface translates."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


# -- storage layout ---------------------------------------------------------
# data_dir()/custom-characters/index.json   {"active": id, "characters": [...]}
# data_dir()/custom-characters/<id>.js      one file per saved character
# data_dir()/custom-character.js            legacy single slot (pre-collection)


def collection_dir() -> Path:
    return data_dir() / "custom-characters"


def _index_path() -> Path:
    return collection_dir() / "index.json"


def _legacy_path() -> Path:
    return data_dir() / "custom-character.js"


def code_path(entry_id: str = "") -> Path:
    """File holding one saved character's code (the active one by default)."""
    entry = _entry(entry_id) if entry_id else active()
    if entry:
        return collection_dir() / f"{entry['id']}.js"
    return _legacy_path()


def _slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return slug or "personagem"


def _class_name(code: str) -> str:
    match = re.search(r"class\s+(\w+)\s+extends\s+Character\b", code)
    return match.group(1) if match else ""


def _backup_path() -> Path:
    return collection_dir() / "index.json.bak"


def _corrupt_path() -> Path:
    return collection_dir() / "index.json.corrompido"


def _code_files() -> list[Path]:
    """Character files on disk, oldest first (the collection's real contents)."""
    try:
        files = [p for p in collection_dir().glob("*.js") if p.is_file()]
    except OSError:
        return []
    return sorted(files, key=lambda p: (p.stat().st_mtime, p.name))


def _entry_from_file(path: Path) -> dict:
    try:
        code = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        code = ""
    return {"id": path.stem, "name": _class_name(code) or path.stem, "base": "tux"}


_ID_OK = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _sanitize(data) -> dict | None:
    """A catalogue dict with only usable entries, or None if unrecognisable.

    Entries pointing at a file that no longer exists are dropped, missing
    name/base are refilled, and ids are restricted to the slug shape ``add``
    creates, so a hand-edited index cannot point outside the collection.
    """
    if not isinstance(data, dict) or not isinstance(data.get("characters"), list):
        return None
    characters, seen = [], set()
    for entry in data["characters"]:
        if not isinstance(entry, dict):
            continue
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not _ID_OK.match(entry_id) or entry_id in seen:
            continue
        path = collection_dir() / f"{entry_id}.js"
        if not path.is_file():
            continue
        seen.add(entry_id)
        name = entry.get("name") if isinstance(entry.get("name"), str) else ""
        base = entry.get("base") if isinstance(entry.get("base"), str) else ""
        characters.append({"id": entry_id,
                           "name": name.strip() or _entry_from_file(path)["name"],
                           "base": base.strip() or "tux"})
    active_id = data.get("active")
    if active_id not in seen:
        active_id = characters[0]["id"] if characters else ""
    return {"active": active_id, "characters": characters}


def _with_orphans(index: dict) -> dict:
    """Re-adopt character files the catalogue forgot (corruption, hand edits)."""
    known = {c["id"] for c in index["characters"]}
    for path in _code_files():
        if path.stem not in known and _ID_OK.match(path.stem):
            index["characters"].append(_entry_from_file(path))
    if not index["active"] and index["characters"]:
        index["active"] = index["characters"][0]["id"]
    return index


def _parse_file(path: Path) -> dict | None:
    try:
        return _sanitize(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def _read_index() -> dict:
    index = _parse_file(_index_path())
    if index is not None:
        try:
            before = json.loads(_index_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            before = None
        merged = _with_orphans(index)
        if before != merged:
            log.warning("custom character index was incomplete; rebuilt it from "
                        "the files in %s", collection_dir())
            _write_index(merged)
        return merged
    # Missing, empty or corrupt: the characters on disk must not vanish.
    if not _index_path().exists() and not _code_files():
        return {"active": "", "characters": []}  # genuinely nothing saved yet
    recovered = _parse_file(_backup_path())
    recovered = _with_orphans(recovered or {"active": "", "characters": []})
    if not recovered["characters"]:
        # nothing in the collection folder: the pre-collection slot may still
        # hold the only character, so adopt it instead of starting empty
        try:
            legacy_code = _legacy_path().read_text(encoding="utf-8")
        except OSError:
            legacy_code = ""
        if legacy_code.strip():
            display = _class_name(legacy_code) or "Personalizado"
            entry_id = _slug(display)
            collection_dir().mkdir(parents=True, exist_ok=True)
            (collection_dir() / f"{entry_id}.js").write_text(legacy_code, encoding="utf-8")
            recovered = {"active": entry_id,
                         "characters": [{"id": entry_id, "name": display, "base": "tux"}]}
    if _index_path().exists():
        try:  # keep the unreadable catalogue for inspection, never overwrite it
            if not _corrupt_path().exists():
                shutil.copy2(_index_path(), _corrupt_path())
        except OSError:
            pass
    log.warning("custom character index was unreadable; recovered %d character(s) "
                "from backup/files in %s", len(recovered["characters"]), collection_dir())
    _write_index(recovered)
    return recovered


def _write_index(index: dict) -> None:
    collection_dir().mkdir(parents=True, exist_ok=True)
    text = json.dumps(index, ensure_ascii=False, indent=2)
    for path in (_backup_path(), _index_path()):  # backup first: never the older copy
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)


def _migrate_legacy(name: str = "", base: str = "") -> None:
    """Copy the pre-collection single slot in as the first saved character."""
    if _index_path().exists() or _code_files():
        # A collection already exists (its index may just need recovery):
        # migrating the legacy slot over it would orphan every saved file.
        return
    legacy = _legacy_path()
    try:
        code = legacy.read_text(encoding="utf-8")
    except OSError:
        return
    if not code.strip():
        return
    display = name.strip() or _class_name(code) or "Personalizado"
    entry_id = _slug(display)
    collection_dir().mkdir(parents=True, exist_ok=True)
    (collection_dir() / f"{entry_id}.js").write_text(code, encoding="utf-8")
    _write_index({"active": entry_id,
                  "characters": [{"id": entry_id, "name": display, "base": base or "tux"}]})
    # The legacy file stays where it was: a backup, and a downgrade still works.


def characters(name_hint: str = "", base_hint: str = "") -> list[dict]:
    """Every saved character: [{id, name, base, active}], oldest first."""
    _migrate_legacy(name_hint, base_hint)
    index = _read_index()
    return [{**c, "active": c["id"] == index["active"]} for c in index["characters"]]


def _entry(entry_id: str) -> dict | None:
    _migrate_legacy()
    return next((c for c in _read_index()["characters"] if c["id"] == entry_id), None)


def active() -> dict | None:
    _migrate_legacy()
    index = _read_index()
    return next((c for c in index["characters"] if c["id"] == index["active"]), None)


def exists() -> bool:
    return active() is not None


def version() -> int:
    """Cache-buster for the overlay: changes on save *and* on switching."""
    entry = active()
    if not entry:
        return 0
    digest = hashlib.sha256(f"{entry['id']}\0{load()}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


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
    """Download character code from a link the streamer pasted (HTTPS only).

    Downloading saves nothing: the interface shows the code for review and
    still asks for the trust confirmation before it is stored.
    """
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


def add(code: str, name: str = "", base: str = "tux") -> dict:
    """Save a new character beside the others and make it the active one.

    Never overwrites: a name already in the collection gets its own entry
    (``zebra``, ``zebra-2``, …) and every previous character stays saved.
    """
    validate(code)
    _migrate_legacy()
    display = name.strip() or _class_name(code) or "Personalizado"
    index = _read_index()
    # ids already on disk count as taken even if the catalogue forgot them:
    # adding must never overwrite a saved character's file
    taken = {c["id"] for c in index["characters"]} | {p.stem for p in _code_files()}
    entry_id = _slug(display)
    suffix = 2
    while entry_id in taken:
        entry_id = f"{_slug(display)}-{suffix}"
        suffix += 1
    collection_dir().mkdir(parents=True, exist_ok=True)
    (collection_dir() / f"{entry_id}.js").write_text(code, encoding="utf-8")
    entry = {"id": entry_id, "name": display, "base": base or "tux"}
    index["characters"].append(entry)
    index["active"] = entry_id
    _write_index(index)
    return {**entry, "active": True}


def update(entry_id: str, code: str, name: str = "", base: str = "") -> dict:
    """Replace one saved character's code (an explicit edit of that entry)."""
    validate(code)
    _migrate_legacy()
    index = _read_index()
    entry = next((c for c in index["characters"] if c["id"] == entry_id), None)
    if entry is None:
        raise CustomCharacterError("not-found", entry_id)
    (collection_dir() / f"{entry_id}.js").write_text(code, encoding="utf-8")
    if name.strip():
        entry["name"] = name.strip()
    if base:
        entry["base"] = base
    index["active"] = entry_id
    _write_index(index)
    return {**entry, "active": True}


def save(code: str, name: str = "", base: str = "tux") -> Path:
    """Compatibility shim: saving adds a character, it no longer replaces."""
    entry = add(code, name, base)
    return collection_dir() / f"{entry['id']}.js"


def set_active(entry_id: str) -> dict:
    """Put a saved character on air; the others stay saved and selectable."""
    _migrate_legacy()
    index = _read_index()
    entry = next((c for c in index["characters"] if c["id"] == entry_id), None)
    if entry is None:
        raise CustomCharacterError("not-found", entry_id)
    index["active"] = entry_id
    _write_index(index)
    return {**entry, "active": True}


def load(entry_id: str = "") -> str:
    entry = _entry(entry_id) if entry_id else active()
    if not entry:
        return ""
    try:
        return (collection_dir() / f"{entry['id']}.js").read_text(encoding="utf-8")
    except OSError:
        return ""


def remove(entry_id: str = "") -> dict | None:
    """Remove one character (the active one by default).

    Returns the character that became active, or None when the collection is
    empty. Removing one never touches the others.
    """
    _migrate_legacy()
    index = _read_index()
    target = entry_id or index["active"]
    if not any(c["id"] == target for c in index["characters"]):
        return active()
    (collection_dir() / f"{target}.js").unlink(missing_ok=True)
    index["characters"] = [c for c in index["characters"] if c["id"] != target]
    if index["active"] == target:
        index["active"] = index["characters"][0]["id"] if index["characters"] else ""
    _write_index(index)
    return active()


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
    """The active character's code, with imports rewritten for the overlay."""
    code = load()
    for old, new in _REWRITES:
        code = code.replace(f'"{old}', f'"{new}').replace(f"'{old}", f"'{new}")
    return code
