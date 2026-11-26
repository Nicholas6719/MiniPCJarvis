"""Wake-word detection — openWakeWord's pretrained "hey jarvis" (ONNX, CPU).

Measured on this machine: ~1.8 ms per 80 ms chunk (~2% of one core).
"""
from __future__ import annotations

import logging
import re
import threading

import numpy as np

from config import config

log = logging.getLogger("jarvis.wake")

CHUNK = 1280  # 80 ms @ 16 kHz — openWakeWord's recommended frame


class WakeWord:
    def __init__(self) -> None:
        self._model = None
        self._buf = np.zeros(0, dtype=np.float32)
        self._lock = threading.Lock()   # per instance: see feed()
        self.dropped = 0

    def _ensure(self):
        if self._model is None:
            from openwakeword.model import Model
            log.info("loading hey_jarvis wake model")
            self._model = Model(wakeword_models=["hey_jarvis"],
                                inference_framework="onnx")
        return self._model

    def warmup(self) -> None:
        self._ensure()

    @property
    def threshold(self) -> float:
        return float(config.get("wake", "threshold", default=0.45))

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)
        if self._model is not None:
            try:
                self._model.reset()
            except Exception:
                # If the model will not clear, JARVIS's own name can linger in
                # its window and the next "hey JARVIS" is swallowed. Being
                # unable to hear him is the failure he minds most, and it has
                # already happened twice — it must never be silent as well.
                log.debug("wake model reset failed", exc_info=True)

    # ONE FEEDER PER INSTANCE. openWakeWord keeps a streaming buffer inside the
    # model, so two callers feeding one instance interleave their audio into
    # each other's window - and on 2026-09-07 five threads were inside
    # `predict` at once, the sidecar burning 2.3 cores while "sleeping".
    #
    # The lock is per-instance and non-blocking: a second feeder DROPS its
    # 80 ms rather than queueing. That is right when the second feeder is a
    # duplicate, and wrong when it is a different listener - which is why the
    # barge-in watcher has its own instance (`barge`) rather than sharing this
    # one. Sharing cost the barge-in entirely: the wake loop won every block
    # during speech and the watcher heard nothing (bargein_e2e, 2026-09-08).
    dropped = 0

    def feed(self, audio_f32: np.ndarray) -> float:
        """Feed float32 [-1,1] 16 kHz audio; returns max hey_jarvis score seen."""
        if not self._lock.acquire(blocking=False):
            self.dropped += 1
            return 0.0
        try:
            model = self._ensure()
            self._buf = np.concatenate([self._buf, audio_f32.ravel()])
            # A feeder that fell behind must not replay seconds of stale
            # audio: keep the newest quarter second and let the rest go.
            if len(self._buf) > 4 * CHUNK:
                self._buf = self._buf[-3 * CHUNK:]
            best = 0.0
            while len(self._buf) >= CHUNK:
                frame = self._buf[:CHUNK]
                self._buf = self._buf[CHUNK:]
                int16 = (np.clip(frame, -1, 1) * 32767).astype(np.int16)
                scores = model.predict(int16)
                best = max(best, float(scores.get("hey_jarvis", 0.0)))
            return best
        finally:
            self._lock.release()


# --- THE NAME, AS THE RECOGNISER HEARS IT ------------------------------------
# The model above fires on the SOUND of "hey jarvis" - and on television: in
# the five days after release 63 it fired 22 times, at 0.60 to 1.00, and almost
# none of them were him ("Yeah. But Daniel, he isn't happy" scored 1.00). No
# threshold separates those from his voice, because the scores overlap
# completely. The WORDS separate them: after the model fires, Parakeet is
# asked whether the name is in the pre-roll, and only then does the screen
# come on. 48 of 48 synthetic clips in 93 ms median (2026-09-13); every miss
# in his log is one edit away ("Travis", "Jovis"), so those are spelled out.
NAME = "jarvis"
NAME_TOKENS = frozenset({
    "jarvis", "jarves", "jarvus", "jovis", "jervis", "javis", "jarvi", "jarvas",
    "jarbis", "jarvez", "jarvie", "jarvys", "jarvish", "jarvess", "jarviss",
    "charvis", "garvis", "harvis", "darvis", "travis",
})


def _dl(a: str, b: str) -> int:
    """Damerau-Levenshtein (optimal string alignment): one edit for a
    substitution, an insertion, a deletion, or swapping two neighbours."""
    la, lb = len(a), len(b)
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[la][lb]


def _is_name(word: str, loose: bool = True) -> bool:
    """One token. `loose` admits the recogniser's known mishearings ("travis");
    strict admits only the name and a one-edit slip of it ("jarvi", "jarvus")."""
    w = word.lower()
    if w == NAME:
        return True
    if loose and w in NAME_TOKENS:
        return True
    # ONE edit, not two: two admits "harris", "marvin", "elvis" - names the
    # television says. The mishearings two edits away are listed above.
    return 5 <= len(w) <= 7 and _dl(w, NAME) <= 1


# HE WAS TALKING ABOUT JARVIS, NOT TO HIM (2026-11-08, 7:25 PM). Dictating a
# message - "Okay, tell me more then Jarvis can according to what's going on" -
# woke him at 0.99: the name really was said. JARVIS answered the fragment
# after it, then a stray "Drivers." with an invented line about drivers and
# firmware. A name in the MIDDLE of a sentence with a third-person verb after
# it ("Jarvis can", "Jarvis will", "Jarvis said") is him being described.
# "...Jarvis, can you" and "hey Jarvis" are still him being called.
_ABOUT_VERBS = frozenset("""can can't cannot will won't would wouldn't should shouldn't could couldn't is isn't
was wasn't does doesn't did didn't has hasn't had said says told thinks thought knows knew needs
wants keeps kept just still never always might may must gets got sent sends tells do""".split())
_QUESTION_VERBS = frozenset("can will would should could is was does did do has".split())
_ASKING = frozenset("you it there that this the my i we".split())     # "Jarvis, is it raining"
_CALLING = frozenset("hey hi hello ok okay yo so and but now well alright thanks please".split())


def spoken_about(text: str) -> bool:
    """Is his name used ABOUT him here rather than to call him?"""
    words = re.findall(r"[a-z']+", (text or "").lower())
    for i, w in enumerate(words):
        if not _is_name(w.replace("'s", "")):
            continue
        before, after = words[:i], words[i + 1:i + 3]
        if w.endswith("'s") and len(before) >= 2:
            return True                              # "Jarvis's answer", "what Jarvis's doing"
        if (len(before) >= 2 and before[-1] not in _CALLING and after and after[0] in _ABOUT_VERBS
                and not (after[0] in _QUESTION_VERBS and len(after) > 1 and after[1] in _ASKING)):
            return True
    return False


# When the whole 2.5 s window does not read as his name, the end of it is
# listened to again on its own, at these lengths (see Orchestrator._name_heard).
WAKE_CLOSER_S = (1.5, 1.0)


def name_in(text: str) -> bool:
    """Is his name anywhere in this transcript, as Parakeet tends to write it?"""
    return any(_is_name(w) for w in re.findall(r"[a-z]+", (text or "").lower()))


def save_rejected_wake(audio: np.ndarray, score: float, folder, rate: int = 16000,
                       keep: int = 6, seconds: float = 2.5):
    """Keep the audio a rejected wake fired on, so it can be listened to.

    Writes the last `seconds` of `audio` as 16-bit mono WAV into `folder`,
    named by time and score, and keeps only the newest `keep` clips. Returns
    the path, or None if nothing was written. Local disk only, never logged
    as audio, bounded: six clips of two and a half seconds.
    """
    import time as _t
    import wave
    from pathlib import Path
    if audio is None or len(audio) < rate // 4:
        return None
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tail = np.asarray(audio[-int(rate * seconds):], dtype=np.float32)
    pcm = (np.clip(tail, -1.0, 1.0) * 32767).astype("<i2")
    now = _t.time()
    path = folder / f"{_t.strftime('%Y%m%d-%H%M%S', _t.localtime(now))}{int(now * 1000) % 1000:03d}_{score:.2f}.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    clips = sorted(folder.glob("*.wav"), key=lambda p: p.stat().st_mtime)
    for old in clips[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass
    return path


def strip_wake_name(text: str) -> str:
    """The transcript with the wake phrase taken out, wherever the name landed.

    The old pattern was anchored at the start of the sentence, and the
    pre-roll is 2.5 s of whatever preceded the name - so "Thought you did me.
    Hey Jarvis, what time is it?" reached the brain with the television still
    attached. Anything before the name in the first few words is the room.
    A name at the END ("what time is it, Jarvis?") is dropped and the sentence
    kept. Beyond the opening, only the name itself or a one-edit slip counts:
    "remind me to call Travis tomorrow" must survive intact.
    """
    s = text or ""
    for i, m in enumerate(re.finditer(r"[A-Za-z]+", s)):
        if i >= 8:
            break
        if not _is_name(m.group(0), loose=(i < 3)):
            continue
        after = re.sub(r"^[\s,.!?:;-]+", "", s[m.end():]).strip()
        if after:
            return after                                  # the request follows the name
        before = s[:m.start()].rstrip(" ,.!?;:-").strip()
        # The name at the END of an opening ("Hey Jarvis", "um, Jarvis") is
        # a bare wake, whatever the room said first. The name at the end of
        # a sentence ("what time is it, Jarvis?") is the sentence.
        lead = before.split()[-1].lower() if before else ""
        if i < 3 or lead in ("hey", "hi", "ok", "okay", "yo", "so", "um", "uh"):
            return ""
        return before
    return s.strip()


wake = WakeWord()
# THE BARGE-IN LISTENS ON ITS OWN. It runs at the same time as the loop above,
# on the same microphone, while JARVIS is speaking - and one shared model
# meant one of them got every block and the other got none. Two instances,
# two streaming buffers, no contention. A few megabytes, and the difference
# between being able to interrupt him and not.
barge = WakeWord()
