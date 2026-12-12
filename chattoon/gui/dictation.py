"""Dashboard voice dictation: microphone button beside the text fields.

Click, speak, click again — the transcribed words land in the field for the
streamer to review and send. Transcription is local (core/dictation.py); when
the optional engine is not installed, the button explains how to install it
instead of failing silently.
"""

from __future__ import annotations

import asyncio

from PySide6.QtCore import Property, Signal, Slot

from ..core import dictation as core
from .controller import Controller


class Dictation(Controller):
    stateChanged = Signal()
    textReady = Signal(str, str)  # target field id, transcribed text

    def __init__(self, backend) -> None:
        super().__init__(backend)
        # state: idle | recording | transcribing ; target: which field asked
        self._state = {"state": "idle", "target": ""}
        self._recorder = core.Recorder()

    state = Property("QVariantMap", lambda self: self._state, notify=stateChanged)

    def _set_state(self, state: str, target: str = "") -> None:
        self._state = {"state": state, "target": target}
        self.stateChanged.emit()

    @Slot(str)
    def toggle(self, target: str) -> None:
        """Start recording for ``target``, or stop and transcribe."""
        if self._state["state"] == "transcribing":
            return
        if self._state["state"] == "recording":
            self._finish()
            return
        missing = core.missing()
        if missing == "engine":
            self.toast(self.tr("Voice dictation is not installed yet. Run: chattoon extras install dictation"),
                       "error")
            return
        if missing == "recorder":
            self.toast(self.tr("No microphone recorder found (install pipewire, pulseaudio-utils or alsa-utils)."),
                       "error")
            return
        try:
            self._recorder.start()
        except core.DictationError:
            self.toast(self.tr("Could not start the microphone."), "error")
            return
        self._set_state("recording", target)

    @Slot()
    def cancel(self) -> None:
        if self._state["state"] == "recording":
            self._recorder.cancel()
            self._set_state("idle")

    def _finish(self) -> None:
        target = self._state["target"]
        try:
            path = self._recorder.stop()
        except core.DictationError:
            self._set_state("idle")
            self.toast(self.tr("I did not hear anything. Try again, closer to the microphone."), "error")
            return
        self._set_state("transcribing", target)
        language = (self.settings.ai.reply_language or "pt").split("-")[0]

        async def run() -> None:
            failed = False
            try:
                text = await asyncio.to_thread(core.transcribe, path, language)
            except core.DictationError as e:
                failed = True
                if e.code == "model-download":
                    self.toast(self.tr("Could not download the voice model yet. Wait a few minutes and try again, or run: chattoon extras install dictation"),
                               "error")
                else:
                    self.toast(self.tr("Voice dictation is not installed yet. Run: chattoon extras install dictation"),
                               "error")
                text = ""
            except Exception:  # corrupt audio…
                failed = True
                self.toast(self.tr("Could not transcribe that. Check the microphone and try again."), "error")
                text = ""
            finally:
                path.unlink(missing_ok=True)

            def deliver() -> None:
                self._set_state("idle")
                if text:
                    self.textReady.emit(target, text)
                elif not failed:
                    self.toast(self.tr("I did not understand that. Try again."), "error")
            self.later(deliver)
        self.submit(run())
