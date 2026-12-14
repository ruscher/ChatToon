"""Voice dictation: recorder choice, recording lifecycle, transcription glue."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from chattoon.core import dictation


def test_recorder_command_prefers_pipewire(monkeypatch):
    monkeypatch.setattr(dictation.shutil, "which", lambda name: f"/usr/bin/{name}")
    command = dictation.recorder_command("/tmp/x.wav")
    assert command[0] == "pw-record"
    assert command[-1] == "/tmp/x.wav"
    assert "16000" in command


def test_recorder_command_falls_back_and_reports_missing(monkeypatch):
    monkeypatch.setattr(dictation.shutil, "which",
                        lambda name: "/usr/bin/arecord" if name == "arecord" else None)
    assert dictation.recorder_command("/tmp/x.wav")[0] == "arecord"
    monkeypatch.setattr(dictation.shutil, "which", lambda name: None)
    assert dictation.recorder_command("/tmp/x.wav") is None
    assert dictation.missing() == "recorder"


def test_missing_engine_when_recorder_present(monkeypatch):
    monkeypatch.setattr(dictation.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(dictation.importlib.util, "find_spec", lambda name: None)
    assert dictation.missing() == "engine"
    assert not dictation.available()


class FakeProc:
    """A recorder that writes a plausible .wav when terminated."""

    def __init__(self, command, **kw):
        self.path = Path(command[-1])
        self.path.write_bytes(b"RIFF" + b"\0" * 4096)
        self.terminated = False

    def poll(self):
        return None if not self.terminated else 0

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


def test_recorder_start_stop_returns_wav(monkeypatch):
    monkeypatch.setattr(dictation.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(dictation.subprocess, "Popen", FakeProc)
    recorder = dictation.Recorder()
    recorder.start()
    assert recorder.recording
    path = recorder.stop()
    assert path.is_file() and path.stat().st_size > 1024
    path.unlink()


def test_recorder_cancel_deletes_audio(monkeypatch):
    monkeypatch.setattr(dictation.shutil, "which", lambda name: f"/usr/bin/{name}")
    procs = []

    def make(command, **kw):
        proc = FakeProc(command, **kw)
        procs.append(proc)
        return proc

    monkeypatch.setattr(dictation.subprocess, "Popen", make)
    recorder = dictation.Recorder()
    recorder.start()
    recorder.cancel()
    assert not procs[0].path.exists()
    assert not recorder.recording


def test_recorder_without_audio_raises(monkeypatch):
    monkeypatch.setattr(dictation.shutil, "which", lambda name: f"/usr/bin/{name}")

    class SilentProc(FakeProc):
        def __init__(self, command, **kw):
            self.path = Path(command[-1])
            self.terminated = False

    monkeypatch.setattr(dictation.subprocess, "Popen", SilentProc)
    recorder = dictation.Recorder()
    recorder.start()
    with pytest.raises(dictation.DictationError) as error:
        recorder.stop()
    assert error.value.code == "no-audio"


def test_transcribe_joins_segments(monkeypatch):
    segments = [SimpleNamespace(text=" Bom dia, "), SimpleNamespace(text="acabei de chegar! ")]
    fake_model = SimpleNamespace(transcribe=lambda path, **kw: (segments, None))
    monkeypatch.setattr(dictation, "_load_model", lambda: fake_model)
    assert dictation.transcribe("/tmp/x.wav", "pt") == "Bom dia, acabei de chegar!"


def test_extras_include_dictation():
    from chattoon.core import extras
    assert any("faster-whisper" in pkg for pkg in extras.PACKAGES["dictation"])
    # PyAV 19 breaks faster-whisper 1.2.x audio decoding; keep it below 19
    assert "av<19" in extras.PACKAGES["dictation"]
    commands = extras.install_commands("dictation")
    assert any("faster-whisper" in part for part in commands[1])


def test_model_download_failure_has_its_own_code(monkeypatch, tmp_path):
    # e.g. the download site answering HTTP 429
    monkeypatch.setattr(dictation, "model_dir", lambda: tmp_path / "model")
    monkeypatch.setattr(dictation.Path, "home", classmethod(lambda cls: tmp_path))

    def refuse(url):
        raise OSError("HTTP Error 429")
    monkeypatch.setattr(dictation.urllib.request, "urlopen", refuse)
    with pytest.raises(dictation.DictationError) as error:
        dictation.download_model()
    assert error.value.code == "model-download"
    assert "429" in error.value.detail


def test_model_download_fetches_files_directly_and_keeps_existing(monkeypatch, tmp_path):
    import io
    target = tmp_path / "model"
    target.mkdir()
    (target / "config.json").write_text("{}")  # already there: kept, not refetched
    monkeypatch.setattr(dictation, "model_dir", lambda: target)
    monkeypatch.setattr(dictation.Path, "home", classmethod(lambda cls: tmp_path))
    fetched = []

    def fake_open(url):
        fetched.append(url.rsplit("/", 1)[-1])
        return io.BytesIO(b"x")
    monkeypatch.setattr(dictation.urllib.request, "urlopen", fake_open)
    assert dictation.download_model() == target
    assert fetched == ["tokenizer.json", "vocabulary.txt", "model.bin"]
    # second run: everything present, nothing fetched
    assert dictation.download_model() == target
    assert fetched == ["tokenizer.json", "vocabulary.txt", "model.bin"]


def test_install_dictation_downloads_model_and_reports_rate_limit(monkeypatch, capsys):
    from chattoon.core import extras
    monkeypatch.setattr(extras.subprocess, "run",
                        lambda command, check=False: SimpleNamespace(returncode=0))
    calls = []
    monkeypatch.setattr(dictation, "download_model", lambda: calls.append(True))
    assert extras.install("dictation") == 0
    assert calls == [True]
    assert "Voice model ready" in capsys.readouterr().out

    def rate_limited():
        raise dictation.DictationError("model-download", "HTTP 429")
    monkeypatch.setattr(dictation, "download_model", rate_limited)
    assert extras.install("dictation") == 1
    assert "run the same command again" in capsys.readouterr().out


def test_cli_accepts_dictation_extra():
    from chattoon.cli import _parser
    args = _parser().parse_args(["extras", "install", "dictation"])
    assert args.name == "dictation"
    assert sys.executable  # silence unused-import style checkers in this file
    assert subprocess  # idem
