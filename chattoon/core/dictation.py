"""Local voice dictation for the dashboard text fields.

The streamer clicks the microphone, speaks, clicks again, and the words land in
the text field for review — nothing is sent or spoken automatically. Recording
uses the system audio tools (PipeWire/PulseAudio/ALSA, the same family the TTS
playback already relies on) and transcription runs locally with faster-whisper,
an optional extra (``chattoon extras install dictation``). No audio leaves the
computer and the temporary recording is deleted after transcription.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from . import extras

# small enough to run beside Ollama on a modest machine, good Portuguese
MODEL = "small"
MAX_SECONDS = 60

# recorder command templates, best first; {path} is the .wav to write (16 kHz mono)
_RECORDERS = (
    ("pw-record", ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "{path}"]),
    ("parecord", ["parecord", "--rate=16000", "--channels=1", "--format=s16le",
                  "--file-format=wav", "{path}"]),
    ("arecord", ["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav", "{path}"]),
)


class DictationError(RuntimeError):
    """A dictation problem with a stable code the interface can translate."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def recorder_command(path: str | Path) -> list[str] | None:
    for name, template in _RECORDERS:
        if shutil.which(name):
            return [part.format(path=str(path)) for part in template]
    return None


def available() -> bool:
    """True when dictation can work: a recorder and faster-whisper are present."""
    extras.activate()
    return recorder_command("x.wav") is not None and importlib.util.find_spec("faster_whisper") is not None


def missing() -> str:
    """Which piece is missing: '' | 'recorder' | 'engine' (for a helpful message)."""
    if recorder_command("x.wav") is None:
        return "recorder"
    extras.activate()
    if importlib.util.find_spec("faster_whisper") is None:
        return "engine"
    return ""


class Recorder:
    """One microphone recording at a time, stopped by the streamer (or the cap)."""

    def __init__(self, max_seconds: int = MAX_SECONDS):
        self.max_seconds = max_seconds
        self._proc: subprocess.Popen | None = None
        self._path: Path | None = None
        self._timer: threading.Timer | None = None
        self.timed_out = False

    @property
    def recording(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if self.recording:
            return
        fd, name = tempfile.mkstemp(prefix="chattoon-dictation-", suffix=".wav")
        Path(name).unlink(missing_ok=True)  # recorders create/truncate it themselves
        import os
        os.close(fd)
        self._path = Path(name)
        command = recorder_command(self._path)
        if command is None:
            raise DictationError("no-recorder")
        try:
            self._proc = subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL)
        except OSError as e:
            raise DictationError("recorder-failed", str(e)) from e
        self.timed_out = False
        self._timer = threading.Timer(self.max_seconds, self._cap)
        self._timer.daemon = True
        self._timer.start()

    def _cap(self) -> None:
        self.timed_out = True
        self._stop_process()

    def _stop_process(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        proc.terminate()  # SIGTERM: recorders finalize the .wav header
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)

    def stop(self) -> Path:
        """Stop recording and return the .wav path (caller deletes it)."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._stop_process()
        path, self._path = self._path, None
        if path is None or not path.is_file() or path.stat().st_size < 1024:
            if path is not None:
                path.unlink(missing_ok=True)
            raise DictationError("no-audio")
        return path

    def cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._stop_process()
        if self._path is not None:
            self._path.unlink(missing_ok=True)
            self._path = None


_model = None
_model_lock = threading.Lock()


def _load_model():
    global _model
    with _model_lock:
        if _model is None:
            extras.activate()
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise DictationError("no-engine") from e
            # int8 on CPU: fast enough for a sentence, light beside Ollama.
            # The model (~500 MB) downloads once into the Hugging Face cache
            # (ideally during `extras install dictation`, see download_model);
            # after that dictation is fully offline. The download site can
            # rate-limit (HTTP 429), so surface that as its own error instead
            # of letting it look like a microphone problem.
            try:
                _model = WhisperModel(MODEL, device="cpu", compute_type="int8")
            except Exception as e:
                raise DictationError("model-download", str(e)) from e
        return _model


def download_model() -> None:
    """Fetch the voice model now, so first use on a live never waits on it.

    Called by ``chattoon extras install dictation``; safe to re-run, the
    Hugging Face cache keeps whatever already downloaded.
    """
    _load_model()


def transcribe(path: str | Path, language: str = "pt") -> str:
    """Transcribe a recording locally; returns '' when nothing was understood."""
    model = _load_model()
    segments, _info = model.transcribe(str(path), language=language or None,
                                       vad_filter=True, beam_size=1)
    return " ".join(segment.text.strip() for segment in segments).strip()
