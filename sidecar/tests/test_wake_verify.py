"""The wake word must be HEARD, not just scored.

2026-09-13. In the five days after release 63 the wake model fired 22 times,
at 0.60 to 1.00, and almost none of them were him: "Yeah. But Daniel, he
isn't happy" at 1.00, "Did you click on it? Oh yeah." at 0.93, seven fires on
nothing at all. Each one lit the screen, played the chime and listened to a
room. *"I could be watching a show when it turns on."*

No threshold separates those from his voice - the scores overlap completely.
The recogniser does: after the model fires, Parakeet is asked whether the name
is in the pre-roll, and only then does anything happen. The strings below are
what Parakeet actually produced, out of his transcript and out of a 48-clip
probe; the live section runs the real recogniser when its files are here.

Run: python tests/test_wake_verify.py
"""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("JARVIS_DB", os.path.join(tempfile.mkdtemp(), "wakev.db"))

ROOT = Path(__file__).resolve().parent.parent
fails, skips = [], []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")
    if not cond:
        fails.append(name)


def main() -> int:
    from audio.wake import _dl, name_in, strip_wake_name

    print("\n-- what Parakeet writes when he says the name --")
    for heard in ("Hey Jarvis.", "Jarvis.", "Hey Jarvis, what time is it?", "Hey Jarvis!",
                  "Jarvis?", "Hey Jarvis", "Jovis", "Travis.", "Travis, go to sleep.",
                  "Jarvis, turn off the camera.", "Thought you did me. Hey Jarvis, what time is it?",
                  "dn't have time to bounty. Hey Jarvis, what's the weather in?",
                  "Jarvi", "Jarvus", "Hey Jarvis's", "JARVIS"):
        check(f"{heard!r} has the name in it", name_in(heard))

    print("\n-- what it writes when the television is on --")
    # every one of these is a real capture after a wake he did not say
    for tv in ("Yeah.", "Yeah. Mm-hmm.", "Yeah. I really thought that.", "Did you click on it? Oh yeah.",
               "Yeah. But Daniel, he isn't happy.", "And well you've taken everything out.",
               "Ooh, an obstacle course. Aww I was finding", "I fucking remember fucking stupid.",
               "just had a chair literally right next to me and it ran away.",
               "Look at me, where are you? Oh I was", "But um To be honest, there were some moments",
               "If I don't know why she does it. Oh my god, no very fast.", "Circle.", "Stranger.",
               "Everyone will", "Hey, what you doing?", "Oh I see a check.", ""):
        check(f"{tv[:40]!r} does not", not name_in(tv))
    # names the television says that are two edits from his - and must not count
    for near in ("Harris", "Marvin", "Elvis", "Jarred", "service", "travel", "Mavis", "Jervais"):
        check(f"...and neither does {near!r}", not name_in(near), _dl(near.lower(), "jarvis"))

    print("\n-- the name comes out of the sentence, wherever it landed --")
    for said, want in (
            ("Hey Jarvis, what time is it?", "what time is it?"),
            ("Jarvis, turn off the camera.", "turn off the camera."),
            ("Thought you did me. Hey Jarvis, what time is it?", "what time is it?"),
            ("Travis, go to sleep.", "go to sleep."),
            ("Jarvis.", ""),
            ("Hey Jarvis", ""),
            ("um, Jarvis", ""),
            ("Thought you did me. Hey Jarvis", ""),
            ("what time is it, Jarvis?", "what time is it"),
            ("okay Jarvis what's the weather", "what's the weather"),
            ("remind me to call Travis tomorrow", "remind me to call Travis tomorrow"),
            ("open chrome", "open chrome"),
            ("", "")):
        got = strip_wake_name(said)
        check(f"{said!r} -> {want!r}", got == want, got)

    print("\n-- nothing happens until the name is heard --")
    orch = (ROOT / "orchestrator.py").read_text(encoding="utf-8")
    loop = orch[orch.index("wake word detected (%.2f)"):]
    block = loop[:loop.index('spawn(bus.emit("wake"') + 60]
    i_check = block.index("await self._name_heard(")
    for what in ("await self.wake_if_sleeping()", "await self._surface()",
                 'spawn(bus.emit("wake"', 'await self.play_sound("chime")', "self._listen_flag.set()"):
        check(f"{what} waits for the name", block.index(what) > i_check, (block.index(what), i_check))
    check("the chime is not held behind the window (2026-12-21: 4.8 s to the chime)",
          block.index('await self.play_sound("chime")') < block.index('spawn(bus.emit("wake"')
          and 'spawn(self._announce_awake()' in orch and "wake timeline:" in orch)
    check("a rejection is counted", "self.wakes_rejected += 1" in block)
    check("...and shown, not just logged", 'reason="no name"' in block and "wake_suppressed" in block)
    check("...and takes the fresh wake score with it", "self._wake_score_fresh = None" in block[i_check:])
    check("the pre-roll is long enough to hold the name", "MIC_RATE * 2.5 / 1024" in orch)
    check("the queue is drained at the snapshot, so nothing said during the check is lost",
          block.index("mic.drain()") < i_check)
    cap = orch[orch.index("async def _capture_utterance_inner"):]
    cap = cap[:cap.index("while True:")]
    check("...and the capture does not drain again when it has a lead-in",
          "if lead_in is None or not len(lead_in):" in cap and cap.index("if lead_in is None") < cap.index("mic.drain()"))
    nh = orch[orch.index("async def _name_heard"):]
    nh = nh[:nh.index("async def _barge_in_watch")]
    check("the check fails OPEN when the recogniser errors", "return True, \"\"" in nh and "except Exception" in nh)
    check("...and has a deadline a real wake can afford", "timeout=1.5" in nh)
    check("...and says what it heard when it says no", "wake rejected (%.2f): heard %r" in nh)
    check("the voice paths strip the name wherever it is", orch.count("strip_wake_name(") >= 3)
    main_py = (ROOT / "main.py").read_text(encoding="utf-8")
    check("/health carries the count", '"false_wakes_rejected"' in main_py)
    store = (ROOT.parent / "src" / "state" / "store.ts").read_text(encoding="utf-8")
    check("the HUD says it plainly", "thought I heard my name; I hadn't" in store)

    print("\n-- he said the name twice at a dark screen and nothing happened (2026-11-26) --")
    import asyncio as _aio
    import numpy as _np
    import orchestrator as OM
    from audio import wake as WK
    check("a closer listen is to the END of the window, a second and a half then one",
          WK.WAKE_CLOSER_S == (1.5, 1.0))
    R = OM.MIC_RATE
    clip = _np.zeros(int(R * 2.5), dtype=_np.float32)
    o = OM.Orchestrator.__new__(OM.Orchestrator)
    kept = []

    def listen(by_len):
        asked = []

        class FakeSTT:
            async def transcribe(self, audio):
                asked.append(round(len(audio) / R, 1))
                got = by_len.get(round(len(audio) / R, 1), "")
                if isinstance(got, Exception):
                    raise got
                return got
        real_stt, real_save = OM.stt, WK.save_rejected_wake
        OM.stt = FakeSTT()
        WK.save_rejected_wake = lambda *a, **k: kept.append(1) or None
        try:
            return _aio.run(o._name_heard(clip, 0.98)), asked
        finally:
            OM.stt, WK.save_rejected_wake = real_stt, real_save

    (ok, heard), asked = listen({2.5: "Hey Jarvis."})
    check("his name in the whole window: it stands, on one listen", ok and asked == [2.5], (ok, heard, asked))
    (ok, heard), asked = listen({2.5: "Yeah.", 1.5: "Hey Jarvis."})
    check("the real one: 'Yeah.' from the window, 'Hey Jarvis.' from its last 1.5 s - he is HEARD",
          ok and heard == "Hey Jarvis." and asked == [2.5, 1.5], (ok, heard, asked))
    (ok, heard), asked = listen({2.5: "", 1.5: "", 1.0: "In Jarvis."})
    check("...or from its last second", ok and asked == [2.5, 1.5, 1.0], (ok, heard, asked))
    n_kept = len(kept)
    (ok, heard), asked = listen({2.5: "Architect.", 1.5: "Architect.", 1.0: ""})
    check("the television is still turned away - every listen, and no name in any",
          ok is False and heard == "Architect." and asked == [2.5, 1.5, 1.0], (ok, heard, asked))
    check("...and its audio is still kept to be listened to", len(kept) == n_kept + 1, kept)
    (ok, heard), asked = listen({2.5: "and then Jarvis said the scanner was fine"})
    check("talked ABOUT is still not a wake, and is not listened to again",
          ok is False and asked == [2.5], (ok, asked))
    (ok, heard), asked = listen({2.5: "Yeah.", 1.5: RuntimeError("recogniser fell over")})
    check("a closer listen that fails lets him through - never the reason he is not heard", ok is True, ok)

    print("\n-- the screen took five seconds to light and he waited for it (2026-12-03) --")
    check("a wake that lit a dark screen waits longer for him to start talking",
          OM.WAKE_GRACE_DARK_S >= 8.0 > OM.WAKE_GRACE_S)
    loop = orch[orch.index("ok, heard = await self._name_heard(snap, score)"):]
    check("...the wake says it was dark BEFORE the capture is let go",
          loop.index("self._dark_wake = dark") < loop.index("self._listen_flag.set()"))
    capsrc = orch[orch.index("async def _capture_utterance_inner"):orch.index("# ---------- one conversational turn")]
    check("...the capture takes it, once, and uses it for the bare-name grace only",
          "grace = WAKE_GRACE_DARK_S if getattr(self, \"_dark_wake\", False) else WAKE_GRACE_S" in capsrc
          and "self._dark_wake = False" in capsrc
          and "end_silence = (grace if (woke_by_name and new_speech_frames < MIN_SPEECH_FRAMES)" in capsrc)
    check("a bare name answered leaves a line in the log", "only the name was said - answering %r" in orch)

    print("\n-- the real recogniser, on real audio --")
    voices = Path(os.path.expandvars(r"%APPDATA%\JARVIS\voices\kokoro"))
    if not (voices / "kokoro-v1.0.onnx").exists():
        skips.append("the live recogniser (no kokoro voices to make clips with)")
        print("  SKIPPED - no kokoro voices here to synthesise clips with")
    else:
        import asyncio
        import numpy as np
        from kokoro_onnx import Kokoro
        from audio.stt import stt
        k = Kokoro(str(voices / "kokoro-v1.0.onnx"), str(voices / "voices-v1.0.bin"))

        def say(text, voice="am_michael", speed=1.0):
            s, sr = k.create(text, voice=voice, speed=speed)
            idx = np.linspace(0, len(s) - 1, int(len(s) * 16000 / sr)).astype(int)
            return s[idx].astype(np.float32)[-int(16000 * 2.5):]

        async def run():
            lat = []
            # SYNTHESISE FIRST, TIME SECOND. Kokoro's ONNX threads keep spinning
            # after a run, and a transcription timed right behind one measured
            # 700 ms of contention (2026-09-22) against 140-160 ms steady-state.
            # The product never runs Kokoro; the gate must not either, mid-timing.
            clips = [(v, ph, say(ph, v)) for v, ph in (
                ("am_michael", "Hey Jarvis"), ("af_sarah", "Jarvis"), ("bm_george", "Hey Jarvis, what time is it"),
                ("am_adam", "Jarvis, go to sleep"), ("af_bella", "Hey Jarvis"))]
            await stt.transcribe(clips[0][2])          # the model's first call loads it: not a latency
            for v, ph, clip in clips:
                t = time.perf_counter()
                heard = await stt.transcribe(clip)
                lat.append(time.perf_counter() - t)
                check(f"{v} saying {ph!r} is heard", name_in(heard), heard)
            for ph in ("Did you click on it? Oh yeah.", "Yeah, but Daniel, he isn't happy.",
                       "You meat puncher, got a speeding corvette over eighty."):
                heard = await stt.transcribe(say(ph, "am_michael"))
                check(f"{ph[:34]!r} is not", not name_in(heard), heard)
            med = sorted(lat)[len(lat) // 2]
            check("...and the check is faster than a chime", med < 0.6, f"{med * 1000:.0f} ms")
        asyncio.run(run())

    print("\n-- a rejected wake keeps its audio, bounded --")
    import numpy as np
    from audio.wake import save_rejected_wake
    folder = Path(tempfile.mkdtemp()) / "rejected_wakes"
    clip = np.random.default_rng(1).uniform(-0.2, 0.2, 16000 * 4).astype(np.float32)
    paths = [save_rejected_wake(clip, 0.9, folder) for _ in range(8)]
    kept = sorted(folder.glob("*.wav"))
    check("a clip is written for each rejection", all(p is not None for p in paths), paths)
    check("...two and a half seconds of it, 16-bit mono", kept and kept[-1].stat().st_size == 44 + 2 * 16000 * 2.5)
    check("...and only the newest six are kept", len(kept) == 6, len(kept))
    check("too little audio writes nothing", save_rejected_wake(clip[:1000], 0.9, folder) is None)

    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAILURES'}"
          f"{f' ({len(skips)} skipped)' if skips else ''}")
    for s in skips:
        print("  skipped:", s)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
