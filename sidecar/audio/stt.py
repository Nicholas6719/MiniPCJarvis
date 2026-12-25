"""Speech-to-text.

Engines (config stt.engine):
- "parakeet": NVIDIA Parakeet TDT 0.6B v3 via onnx-asr, int8 on CPU. Bake-off
  2026-08-22 (tests/stt_ab2.py, 45 synthesized command clips + noise): 139 ms median,
  0.6% WER vs faster-whisper base.en 450 ms / 5.1%. Default.
- "whisper": faster-whisper (CTranslate2, CPU int8). Fallback if Parakeet can't load.
"""
from __future__ import annotations

import asyncio
import logging
import re

import numpy as np

from config import config

log = logging.getLogger("jarvis.stt")

_GLUE_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")        # "OpenYoutube" -> "Open Youtube"
_GLUE_DIGIT = re.compile(r"(?<=[a-z])(?=[$\d])")         # "under$1,500" -> "under $1,500"


# "Is Nvidia a buy?" came back "is Nvidia a bye" (2026-09-03; open until the
# audit of 2026-12-11). The recogniser has no finance vocabulary, and "buy" and
# "bye" sound the same. Only phrasings where "bye" cannot be meant are put
# right: "a (good/strong) bye", "bye or sell", "should I bye", "bye the dip",
# "bye more/some/shares". "a bye week" stays a bye week; "good bye" and "bye
# for now" stay goodbyes.
_BUY = [
    (re.compile(r"\b(an?)( (?:good|strong|solid|great))? bye\b(?!\s+(?:week|round|in\b))", re.I),
     lambda m: f"{m.group(1)}{m.group(2) or ''} buy"),
    (re.compile(r"\bbye(?=,? or (?:a )?sell\b)", re.I), lambda m: "buy"),
    (re.compile(r"\b(should|would|could|can|do|did|to) (I |we |you )?bye\b", re.I),
     lambda m: f"{m.group(1)} {m.group(2) or ''}buy"),
    (re.compile(r"\bbye (?=(?:the dip|more|some|shares|stock|in at)\b)", re.I), lambda m: "buy "),
]


def _finance_words(text: str) -> str:
    for pat, fix in _BUY:
        text = pat.sub(fix, text)
    return text


def _tidy(text: str) -> str:
    text = _GLUE_CAMEL.sub(" ", text)
    text = _GLUE_DIGIT.sub(" ", text)
    return _finance_words(re.sub(r"\s+", " ", text).strip())


class STT:
    def __init__(self) -> None:
        self._model = None
        self._engine: str | None = None
        self._lock = asyncio.Lock()
        # HIS VOICE WINS. Every foreground caller (his turn, the endpoint
        # check, the wake verification, dictation, a Telegram voice note) is
        # counted while it waits for or holds the model; background work (the
        # scanner desk) only starts when this is zero and the lock is free.
        self._foreground = 0

    @property
    def busy(self) -> bool:
        """Someone is using the recogniser, or waiting to."""
        return self._foreground > 0 or self._lock.locked()

    @property
    def engine(self) -> str | None:
        return self._engine

    @property
    def label(self) -> str:
        if self._engine == "parakeet":
            return "Parakeet TDT 0.6B v3 (int8)"
        if self._engine == "whisper":
            return f"faster-whisper {config.get('stt', 'model', default='base.en')}"
        return "not loaded"

    def _load_parakeet(self):
        import onnx_asr
        q = config.get("stt", "parakeet_quant", default="int8")
        log.info("loading parakeet tdt 0.6b v3 (%s)", q)
        # NO SPINNING. By default every ONNX thread burns its core for a moment
        # after each piece of work in case more arrives; reading the scanner all
        # day, that was four fifths of the recogniser's CPU and kept JARVIS at 43%
        # of a core around the clock (2026-12-25). Measured on a 2.5 s clip: 1.53
        # CPU-seconds and 118 ms with it, 0.36 and 109 ms without, same words.
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.add_session_config_entry("session.inter_op.allow_spinning", "0")
        m = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", quantization=q or None, sess_options=opts)
        self._engine = "parakeet"
        return m

    def _load_whisper(self):
        from faster_whisper import WhisperModel
        name = config.get("stt", "model", default="base.en")
        log.info("loading whisper %s", name)
        m = WhisperModel(name, device=config.get("stt", "device", default="cpu"),
                         compute_type=config.get("stt", "compute_type", default="int8"), cpu_threads=4)
        self._engine = "whisper"
        return m

    def _ensure(self):
        if self._model is None:
            want = config.get("stt", "engine", default="parakeet")
            if want == "parakeet":
                try:
                    self._model = self._load_parakeet()
                except Exception:
                    log.exception("parakeet unavailable - falling back to whisper")
                    self._model = self._load_whisper()
            else:
                self._model = self._load_whisper()
        return self._model

    async def warmup(self) -> None:
        async with self._lock:
            model = await asyncio.to_thread(self._ensure)
            # first inference allocates buffers: do it now, not on the user's first word
            await asyncio.to_thread(self._run, model, np.zeros(16000, dtype=np.float32))

    def reload(self) -> None:
        """Pick up a changed model config on next transcription."""
        self._model = None
        self._engine = None

    def _run(self, model, audio: np.ndarray) -> str:
        if self._engine == "parakeet":
            return _tidy(model.recognize(audio.astype(np.float32), sample_rate=16000) or "")
        segments, _info = model.transcribe(audio, language="en", beam_size=1,
                                           condition_on_previous_text=False, vad_filter=False)
        return _finance_words(" ".join(s.text.strip() for s in segments).strip())

    async def transcribe(self, audio: np.ndarray) -> str:
        """audio: 16 kHz mono float32 in [-1, 1]."""
        self._foreground += 1
        try:
            async with self._lock:
                model = await asyncio.to_thread(self._ensure)
                return await asyncio.to_thread(self._run, model, audio)
        finally:
            self._foreground -= 1

    async def transcribe_background(self, audio: np.ndarray, max_wait: float = 120.0) -> str | None:
        """For work nobody is waiting on (the scanner desk): runs only when no
        foreground caller is using or waiting for the recogniser, so one of
        his turns never queues behind a radio clip. The caller keeps clips
        short (the desk cuts them at ~8 s) so a turn that starts mid-clip
        waits a fraction of a second at most.

        Never LOADS the model: the first load takes seconds under the lock,
        and that belongs to his first turn or the boot warm-up. None when the
        model is not loaded yet or no quiet moment came within `max_wait`."""
        import time as _time
        deadline = _time.monotonic() + max_wait
        while self.busy or self._model is None:
            if _time.monotonic() > deadline:
                return None
            await asyncio.sleep(0.1)
        # no await between the check above and taking the free lock below, so
        # nothing can slip in between
        async with self._lock:
            model = self._model
            if model is None:
                return None
            return await asyncio.to_thread(self._run, model, audio)


stt = STT()
