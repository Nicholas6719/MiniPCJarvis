"""E.V., steps 3b-6 (2026-12-07): focus, the room, conflicts, compare, physics,
the workstation, company, "do you recognise me", and the webcam pulse estimate.

Each is judged by what HE gets: where his sentence lands, what is held and
what still reaches him, what he hears and that it says why, and - for the
two that look at him through the camera - that they refuse rather than guess.

Offline: no microphone, no speakers, no camera, no model, a fresh database.
Run: python tests/test_ev_more.py
"""
import asyncio
import math
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("JARVIS_DB", os.path.join(tempfile.mkdtemp(), "evmore.db"))

import numpy as np

fails = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")
    if not cond:
        fails.append(name)


ROUTES = [
    ("focus mode", "focus_on"), ("i need to focus", "focus_on"), ("focus for 45 minutes", "focus_on"),
    ("hold my notifications", "focus_on"), ("start focus mode", "focus_on"),
    ("focus for an hour", "focus_on"), ("do not disturb", "focus_on"),
    ("disengage", "focus_off"), ("disengage, jarvis", "focus_off"), ("end focus mode", "focus_off"),
    ("turn off focus mode", "focus_off"), ("exit focus mode", "focus_off"),
    ("compare these two", "compare_two"), ("compare these two pictures", "compare_two"),
    ("compare what i'm holding", "compare_two"),
    ("show me the workstation", "workstation"), ("pull up the workstation", "workstation"),
    ("open the workstation", "workstation"),
    ("keep me company", "company_on"), ("i need someone to talk to", "company_on"),
    ("i'm lonely", "company_on"), ("thanks for the company", "company_off"),
    ("no interruptions please", "focus_on"), ("no interruptions", "focus_on"),
    ("do you recognize me", "recognise_me"), ("do you recognise me", "recognise_me"),
    ("take my pulse", "pulse_estimate"), ("check my pulse with the camera", "pulse_estimate"),
    ("how long have i been at the screen", "wellbeing_status"), ("is it loud in here", "wellbeing_status"),
    # what these words already meant must not move
    ("open notepad", "open_app"), ("close notepad", "close_app"), ("switch to discord", "switch"),
    ("focus on spotify", "switch"), ("what's my heart rate", "health"), ("how did i sleep", "health"),
    ("learn my face", "face_learn"), ("do you know who i am", "whoami"),
    ("companion mode", "companion_on"), ("help me with this essay", "companion_on"),
    ("run diagnostics", "diagnostics"), ("turn off the video", "media_stop"),
    ("what's 17 times 23", "math"), ("how am i doing physically", "how_am_i"),
    ("take five", "sleep"),
]
NOT_THESE = [
    ("what's the difference between a crocodile and an alligator", "compare_two"),
    ("i want to kill myself", "close_app"), ("i don't want to live anymore", "close_app"),
    ("focus for 45 minutes", "switch"), ("start focus mode", "open_app"),
    ("exit focus mode", "close_app"), ("open the workstation", "open_app"),
    ("no interruptions", "correction"),
]


async def routing() -> None:
    from brain.router import brain
    await brain.load()
    print("\n-- where his words land --")
    for text, want in ROUTES:
        d = await brain.decide(text)
        got = d[0].name if d else None
        check(f"{text!r} -> {want}", got == want, f"got {got}")
    for text, never in NOT_THESE:
        d = await brain.decide(text)
        got = d[0].name if d else None
        check(f"{text!r} never lands on {never}", got != never, f"got {got}")


def focus_parts() -> None:
    print("\n-- focus mode --")
    from brain import skills as S
    for text, want in (("focus for 45 minutes", 45), ("focus for an hour", 60), ("focus mode", 0),
                       ("focus for two hours", 120), ("hold everything for half an hour", 30),
                       ("focus for forty five minutes", 45), ("focus for 90 mins", 90)):
        check(f"{text!r} is {want} minutes", S.focus_minutes(text) == want, S.focus_minutes(text))

    import delivery as dv
    import focus as F
    f = F.focus
    said = []

    async def fake_speak(text, interrupt=False):
        said.append(text)
        return True

    real = (dv.is_present, dv.telegram_available, dv._in_quiet_hours, dv.delivery._speak)
    dv.is_present = lambda: True
    dv.telegram_available = lambda: False
    dv._in_quiet_hours = lambda: False
    dv.delivery._speak = fake_speak
    try:
        async def run():
            r = f.engage(30)
            check("engaging says until when, and the Windows+N tip",
                  r["minutes"] == 30 and "Focus mode until" in r["spoken"] and "Windows and N" in r["spoken"],
                  r["spoken"])
            check("it is on", f.active() and 29 <= f.minutes_left() <= 30)
            dv.delivery._last.clear()
            r1 = await dv.delivery.deliver("The market moved two percent. More below.", dv.ALERT, key="t-move")
            r2 = await dv.delivery.deliver("Your render is ready.", dv.ALERT, key="render-done:t1")
            r3 = await dv.delivery.deliver("The market moved two percent. More below.", dv.ALERT, key="t-move2")
            check("an alert is held, not spoken", r1.get("delivered") == "held for focus" and not said, (r1, said))
            check("a finished render waits too", r2.get("delivered") == "held for focus")
            check("the same message twice is held once", len(f.held) == 2, len(f.held))
            u = await dv.delivery.deliver("There is a fire reported on your street.", dv.URGENT, key="t-urgent")
            check("an emergency still reaches him", u.get("delivered") == "spoken" and said, (u, said))
            said.clear()
            rem = await dv.delivery.deliver("Time for your supplements, sir.", dv.ALERT,
                                            key="task:t1", subject="reminder")
            check("his own reminder still reaches him", rem.get("delivered") == "spoken", rem)
            w = await dv.delivery.deliver("The download finished.", dv.ALERT, key="watch:t1", subject="watch")
            check("a watch he asked for still reaches him", w.get("delivered") == "spoken", w)
            sc = await dv.delivery.deliver("Shots fired reported in Natick.", dv.ALERT, key="scanner:991",
                                           subject="scanner: shots fired - Natick")
            check("a scanner danger call still reaches him", sc.get("delivered") == "spoken", sc)
            sl = await dv.delivery.deliver("Structure fire on your street.", dv.ALERT, key="scanner-local:992",
                                           subject="scanner-local: fire - Framingham")
            check("an emergency-mode local call still reaches him", sl.get("delivered") == "spoken", sl)
            fy = await dv.delivery.deliver("A medical call in Waltham.", dv.ALERT, key="scanner-fyi:993",
                                           subject="scanner-fyi: medical - Waltham")
            check("a quiet scanner FYI waits", fy.get("delivered") == "held for focus", fy)
            n = await dv.delivery.deliver("A small thing for the brief.", dv.NOTABLE, key="t-notable")
            check("NOTABLE still goes to the brief", n.get("delivered") == "held for the next brief", n)
            led = [e for e in dv.delivery.entries(time.time() - 60) if e.get("outcome") == "held for focus"]
            check("the ledger knows what focus held", len(led) == 4, len(led))
            off = f.disengage()
            check("disengage says what came in", off["spoken"].startswith("Focus mode off, sir. While you were focused, 3 things came in:")
                  and "Your render is ready" in off["spoken"] and "market moved" in off["spoken"], off["spoken"])
            check("...and only the first sentence of each", "More below" not in off["spoken"], off["spoken"])
            told = [e for e in dv.delivery.entries(time.time() - 60)
                    if e.get("outcome") == "held for focus" and e.get("replayed")]
            check("what he heard is not read again by 'what did I miss'", len(told) >= 2, len(told))
            check("off is off", not f.active() and f.held == [])
            said.clear()
            r4 = await dv.delivery.deliver("After focus.", dv.ALERT, key="t-after")
            check("after focus, alerts are spoken again", r4.get("delivered") == "spoken", r4)
            check("disengage when it was never on says so", f.disengage()["spoken"] == "Focus mode wasn't on, sir.")
            # the timer: a short focus that ends by itself speaks its summary
            said.clear()
            f.engage(5)
            f.hold("The scanner heard a car crash on Route 9. Units responding.", "alert", "scanner")
            tok = f._token
            await f._timer(tok, 0.01)
            check("when the clock runs out he hears what came in",
                  said and said[-1].startswith("Focus time's up, sir. While you were focused, one thing came in: "
                                               "The scanner heard a car crash on Route 9."), said)
            f.engage(5)
            old = f._token
            f.engage(10)
            await f._timer(old, 0.01)
            check("an extended focus is not ended by the old clock", f.active())
            f.end()
            summ = F.summary([{"text": f"Item {i}."} for i in range(5)])
            check("more than three says where the rest are", "There are 2 more" in summ, summ)
        asyncio.run(run())
    finally:
        dv.is_present, dv.telegram_available, dv._in_quiet_hours, dv.delivery._speak = real
        F.focus.end()


def wellbeing_parts() -> None:
    print("\n-- screen time and the room --")
    from tools import wellbeing as W
    w = W.Wellbeing()
    t0 = 1_000_000.0
    text, _ = w.decide(t0, 0, [])
    check("the first minute at the screen says nothing", text == "")
    text, _ = w.decide(t0 + 119 * 60, 5, [])
    check("119 minutes says nothing", text == "")
    text, key = w.decide(t0 + 120 * 60, 5, [])
    check("two hours straight gets one nudge, with the why",
          "two hours without a break" in text and "twenty feet away" in text and "water" in text, text)
    text2, _ = w.decide(t0 + 125 * 60, 5, [])
    check("...not again five minutes later", text2 == "")
    text3, _ = w.decide(t0 + 211 * 60, 5, [])
    check("...but again ninety minutes on", "three hours" in text3 or "hours" in text3, text3)
    w.decide(t0 + 212 * 60, 400, [])
    check("a five-minute break starts the clock again", w.streak_start is None)
    w.decide(t0 + 213 * 60, 5, [])
    w.decide(t0 + 214 * 60, 270, [])
    check("a break caught a minute short of five still counts", w.streak_start is None)
    w.decide(t0 + 215 * 60, 5, [])
    w.decide(t0 + 216 * 60, 120, [])
    check("...but two idle minutes do not", w.streak_start is not None)

    now = t0 + 300 * 60
    quiet = [(now - 24 * 3600 + i * 60, -62.0) for i in range(600)]
    loud = [(now - (19 - i) * 60, -38.0) for i in range(20)]
    st = W.room_state(quiet + loud, now)
    check("twenty loud minutes over his quiet is loud", st["loud"] and st["over_db"] >= 20, st)
    st2 = W.room_state(quiet + [(now - 60, -38.0)], now)
    check("one loud minute is not", not st2["loud"], st2)
    st3 = W.room_state(loud, now)
    check("no verdict before two hours of readings", not st3["loud"] and "not enough" in st3.get("why", ""), st3)
    muted = quiet + [(now - (19 - i) * 60, -120.0) for i in range(20)]
    check("a muted microphone is not a quiet room", not W.room_state(muted, now)["loud"])
    w2 = W.Wellbeing()
    text, key = w2.decide(now, 5, quiet + loud)
    check("a loud room alone says so and why", "loud in here" in text and "decibels" in text and "headphones" in text, text)
    again, _ = w2.decide(now + 600, 5, quiet + loud)
    check("...and not again for three hours", again == "")
    w3 = W.Wellbeing()
    w3.decide(now - 121 * 60, 5, [])
    both, key = w3.decide(now, 5, quiet + loud)
    check("both at once is ONE overload message", "a lot coming in at once" in both and key.startswith("wellbeing:screenloud"), (both, key))
    line = W.status_line(135, W.room_state(quiet + loud, now), quiet + loud, now)
    check("asked, he hears the clock and the room",
          line.startswith("You've been at the screen for 2 hours and 15 minutes since your last break, sir.")
          and "decibels over your usual quiet for 20 of the last twenty minutes" in line, line)
    line = W.status_line(0, W.room_state(loud, now), loud, now)
    check("...and an honest 'not enough readings'", "had a break" in line and "enough readings" in line, line)
    line = W.status_line(30, W.room_state(quiet, now), quiet, now)
    check("...and a quiet room is said plainly", line.endswith("The room is at about its usual level."), line)

    # the microphone keeps one number a minute, and leaves JARVIS's own voice out
    from audio import io as A
    m = A.Microphone.__new__(A.Microphone)
    import collections
    m.minute_levels = collections.deque(maxlen=1440)
    m._lvl_minute, m._lvl_energy, m._lvl_count = 0, 0.0, 0
    real_lw = A.speaker.last_write_at
    try:
        A.speaker.last_write_at = 0.0
        blk = (0.1 * np.ones(1024, dtype=np.float32))
        base = 60 * 1000.0
        for i in range(10):
            m._level(blk, base + i)
        for i in range(10):
            A.speaker.last_write_at = base + 20 + i                       # JARVIS talking: ignored
            m._level(np.ones(1024, dtype=np.float32), base + 20 + i)
        m._level(blk, base + 61)                                            # next minute flushes
        lv = list(m.minute_levels)
        check("one level per minute", len(lv) == 1, lv)
        check("...of the room, not of JARVIS speaking", lv and abs(lv[0][1] - (-20.0)) < 0.1, lv)
    finally:
        A.speaker.last_write_at = real_lw


def conflict_parts() -> None:
    print("\n-- two systems that would fight --")
    import conflicts as C
    check("one reason reads as a sentence",
          C.sentence(["memory is already at 91 percent"]) ==
          "One thing first: memory is already at 91 percent, so it'll be slower than usual and could stall.")
    check("two read as one sentence", " and " in C.sentence(["a", "b"]))
    check("nothing in the way says nothing", C.sentence([]) == "")
    q = C.add_to_question("That's about five minutes, sir. Shall I?", "One thing first: x.")
    check("the warning goes before 'Shall I'", q == "That's about five minutes, sir. One thing first: x. Shall I?", q)
    real = C.reasons
    C.reasons = lambda sample=True: ["another render is already running"]
    try:
        light = asyncio.run(C.render_warning(1))
        heavy = asyncio.run(C.render_warning(4))
        det = asyncio.run(C.render_warning(1, detailed=True))
    finally:
        C.reasons = real
    check("a light render is never warned about", light == "")
    check("a reconstruction is", "another render is already running" in heavy, heavy)
    check("a detailed render is", bool(det))
    src = (Path(__file__).resolve().parents[1] / "tools" / "render_tools.py").read_text(encoding="utf-8")
    check("both render questions and the unasked start carry the warning",
          src.count("conflicts.render_warning(") == 3)
    import render_queue
    from tools.thermal_watch import ThermalWatch
    check("idle, the real queue reads as not busy (busy is a PROPERTY)",
          C.diagnostic()[2] != "a render of mine is using the machine right now"
          and ThermalWatch()._rendering() is False)

    class BusyQueue:
        busy = True                                 # a property on the real queue, not a method

    real_queue = render_queue.queue
    real_other = C._other_busy
    render_queue.queue = BusyQueue()
    C._other_busy = lambda sample_s=0.8: ("a Python process", 8.0)
    try:
        rs = C.reasons()
        dg = C.diagnostic()
        tw = ThermalWatch()._rendering()
    finally:
        render_queue.queue = real_queue
        C._other_busy = real_other
    check("during a render its own workers are not blamed",
          "another render is already running" in rs and not any("Python" in r for r in rs), rs)
    check("the thermal watch sees a render running (it never could: busy() on a property)", tw is True)
    check("...nor by diagnostics", dg[0] == "ok" and "render of mine" in dg[2], dg)
    from tools import diagnostics
    check("diagnostics checks for conflicts", diagnostics.check_conflicts in diagnostics.CHECKS)
    st, name, said = C.diagnostic()
    check("the diagnostic answers", name == "conflicts" and st in ("ok", "warn") and said, (st, said))


def compare_parts() -> None:
    print("\n-- compare these two --")
    from tools import compare as K
    check("'pictures' means pictures", K.source_of("compare these two pictures") == "images")
    check("'holding' means the camera", K.source_of("compare what i'm holding") == "camera")
    check("plain means decide", K.source_of("compare these two") == "auto")
    from PIL import Image
    d = Path(tempfile.mkdtemp())
    for i, (name, col) in enumerate((("old.png", "red"), ("mid.jpg", "green"), ("new.png", "blue"))):
        Image.new("RGB", (200 + i * 50, 100), col).save(d / name)
        os.utime(d / name, (time.time() - 100 + i * 10,) * 2)
    (d / "notes.txt").write_text("x")
    got = K.newest_images(2, [d])
    check("the two newest pictures, newest first", [p.name for p in got] == ["new.png", "mid.jpg"], got)
    import base64
    import io
    b = base64.b64decode(K.side_by_side(got[0], got[1], height=100))
    img = Image.open(io.BytesIO(b))
    check("one image, side by side, with a gap",
          img.height == 100 and img.width == 200 + 24 + 200, img.size)    # each panel capped at 2x its height
    px_l, px_r = img.getpixel((10, 50)), img.getpixel((img.width - 10, 50))
    check("newest on the left", px_l[2] > 200 and px_r[1] > 100, (px_l, px_r))
    src = (Path(__file__).resolve().parents[1] / "tools" / "compare.py").read_text(encoding="utf-8")
    check("the prompt forbids invented text and naming people",
          "Do not invent brand names" in src and "guess who they are" in src)


def calculate_parts() -> None:
    print("\n-- physics with the working shown --")
    from tools import calculate as Q
    for expr, want in (("0.5 * 9.81 * 3**2", 44.145), ("sqrt(2*g*10)", math.sqrt(2 * 9.80665 * 10)),
                       ("2^10", 1024), ("1,000 * 3", 3000), ("sin(radians(30))", 0.5), ("ln(e)", 1.0),
                       ("(3 + 4) * 2", 14), ("c / 1000", 299792.458)):
        try:
            v = Q.evaluate(expr)
            ok = abs(v - want) < 1e-9 * max(1, abs(want))
        except Exception as e:
            v, ok = e, False
        check(f"{expr} = {want}", ok, v)
    for bad in ("__import__('os')", "open('x')", "(1).__class__", "a + 1", "9**9**9", "10**100000",
                "lambda: 1", "[1,2]", "x" * 400, "", "1/0"):
        try:
            Q.evaluate(bad)
            check(f"{bad[:24]!r} is refused", False)
        except Q.CalcError:
            check(f"{bad[:24]!r} is refused", True)
    r = asyncio.run(Q.calculate("0.5 * 9.81 * 3**2"))
    check("the tool returns the number and a tidy reading", r["result_text"] == "44.145", r)
    check("huge integers are summarised, not dumped", "e+" in Q.tidy(10**20) and "digit" in Q.tidy(10**400))
    from tools.registry import registry
    Q.register_all()
    t = registry.get("calculate")
    check("calculate is a SAFE tool the model can see", t is not None and t.risk.value == "safe"
          and any(s["function"]["name"] == "calculate" for s in registry.schemas()))

    import company as P
    for text in ("how fast is a ball going after falling 10 meters", "what's the kinetic energy of a 2 kg ball at 3 m/s",
                 "calculate the force needed to accelerate 1000 kg at 2 meters per second squared",
                 "how long would it take to fall 100 meters", "what's the voltage across a 10 ohm resistor at 2 amps"):
        check(f"physics: {text[:40]!r}", P.is_physics(text))
    for text in ("what's the current temperature", "what's the weather like", "tell me about gravity falls",
                 "force quit chrome", "what time is it", "how long until fall", "what's the distance to boston"):
        check(f"not physics: {text!r}", not P.is_physics(text))
    hint, calc = P.turn_hint("how fast is a ball going after falling 10 meters")
    check("a physics turn asks for the working and the tool", calc and "formula" in hint and "calculate tool" in hint)
    hint, calc = P.turn_hint("how fast is a ball going after falling 10 meters", has_reflex=True)
    check("...unless a reflex already has it", not calc and hint == "")
    orch = (Path(__file__).resolve().parents[1] / "orchestrator.py").read_text(encoding="utf-8")
    block = orch[orch.index("physics shows its working"):orch.index("await self.sm.to(State.THINKING)", orch.index("physics shows its working"))]
    check("the physics note lifts 'no tools first'", "self._no_tools_first = False" in block
          and "general knowledge or creative question" in block)


def company_parts() -> None:
    print("\n-- company, the crisis rule, and recognising him --")
    import company as P
    for text in ("i want to kill myself", "I've been thinking about suicide", "i want to die",
                 "i don't want to be alive anymore", "sometimes i think about hurting myself",
                 "everyone would be better off dead without me... i'd be better off dead",
                 "honestly i might just kms", "i want to unalive myself"):
        check(f"crisis heard: {text[:36]!r}", P.crisis(text))
    for text in ("kill the video", "close notepad", "i'm dying to see that movie", "kill chrome",
                 "that joke killed me", "play suicide squad on netflix"):
        check(f"not a crisis: {text!r}", not P.crisis(text))
    hint, calc = P.turn_hint("i want to kill myself")
    check("a crisis turn gets 988 and 911, and no tools", "988" in hint and "911" in hint and not calc, hint)
    orch = (Path(__file__).resolve().parents[1] / "orchestrator.py").read_text(encoding="utf-8")
    i = orch.index("_crisis = _company.crisis(text)")
    check("a crisis skips every reflex before the router sees it",
          i < orch.index("steps = await brain.match_command(text)", i)
          and "and not _crisis:" in orch[i:i + 600])
    P.company.stop()
    check("company is off by default", P.turn_hint("how was your day")[0] == "")
    r = asyncio.run(P._company_on())
    check("keep me company is warm", "I'm right here" in r["spoken"])
    hint, _ = P.turn_hint("how was your day")
    check("company mode adds the warm note, with nudges toward real people",
          "real people" in hint and "Never pretend to be a person" in hint, hint)
    r = asyncio.run(P._company_off())
    check("ending it nudges toward a real call", "call to someone" in r["spoken"] and not P.company.active())

    check("a match says so", P.recognise_line({"match": True}) == "Yes, sir. That's you.")
    check("no profile offers to learn", "learn my face" in P.recognise_line({"reason": "no face is enrolled"}))
    other = P.recognise_line({"reason": "that is not your face", "available": True})
    check("someone else is never named", other.startswith("No, sir.") and "only face I know" in other, other)
    check("nobody there says so", "can't see anyone" in P.recognise_line({"reason": "nobody is at the camera"}))


def pulse_parts() -> None:
    print("\n-- the webcam pulse ESTIMATE --")
    from tools import pulse as H
    rng = np.random.default_rng(7)
    ts = np.arange(0, 20, 1 / 30.0) + rng.normal(0, 0.003, 600)
    ts.sort()
    sig = 120 + 0.4 * np.sin(2 * np.pi * 1.2 * ts) + 0.05 * ts + rng.normal(0, 0.15, len(ts))
    r = H.bpm_from_signal(list(ts), list(sig))
    check("a 72 bpm flicker reads as about 72", r["ok"] and abs(r["bpm"] - 72) <= 3, r)
    noise = 120 + rng.normal(0, 0.5, len(ts))
    r2 = H.bpm_from_signal(list(ts), list(noise))
    check("pure noise is refused, not guessed", not r2["ok"], r2)
    passed = sum(H.bpm_from_signal(list(ts), list(120 + rng.normal(0, 0.3, len(ts))))["ok"] for _ in range(30))
    check("...thirty times over", passed == 0, passed)
    r3 = H.bpm_from_signal([0, 1, 2], [1, 2, 3])
    check("a short reading is refused", not r3["ok"])
    check("the forehead sits in the top of the face box", H.forehead((100, 100, 200, 200), 640, 480) == (160, 116, 240, 148))
    ok = H.spoken({"ok": True, "bpm": 71})
    check("every reading says it is an estimate, not a medical reading",
          "About 71 beats a minute" in ok and "estimate" in ok and "not a medical reading" in ok, ok)
    dark = H.spoken({"ok": False, "why": "dark"})
    check("too dark refuses and says why", "too dark" in dark and "make the number up" in dark, dark)
    weak = H.spoken({"ok": False, "why": "the signal was too weak to trust"})
    check("a weak signal refuses and points at the watch", "won't guess" in weak and "watch" in weak, weak)

    class Lift:
        active = True

    class Cam:
        _lift = Lift()

        def frame_after(self, seq, timeout):
            return b"x", seq + 1

    got = H._read(Cam(), None, 1.0, settle_s=0.3)
    check("a lifted (dark-room) picture is refused before any reading", got == {"ok": False, "why": "dark"}, got)

    class SettlingLift:
        def __init__(self):
            self.t = time.time()

        @property
        def active(self):
            return time.time() - self.t < 0.5          # the first dark frames, then a lit room

    class SettlingCam:
        _lift = SettlingLift()

        def frame_after(self, seq, timeout):
            return None, seq

    got = H._read(SettlingCam(), None, 0.3, settle_s=2.0)
    check("a freshly opened camera's dark first frames are not a dark room", got.get("why") != "dark", got)
    src = (Path(__file__).resolve().parents[1] / "tools" / "pulse.py").read_text(encoding="utf-8")
    check("the estimate is never written to his watch baseline", "body.record" not in src and "health_daily" not in src)


def workstation_parts() -> None:
    print("\n-- the workstation view --")
    import config
    config.DB_PATH = Path(tempfile.mkdtemp()) / "ws.db"
    from tools import diagnostics, workstation as WS
    from events import bus

    async def fake_run():
        return {"checks": [{"status": "ok", "system": "model", "said": "the model is answering"},
                           {"status": "fault", "system": "icloud", "said": "Apple is refusing my sign-in"}],
                "said": "One thing needs attention, sir: Apple is refusing my sign-in. Everything else is normal."}

    emitted = []

    async def fake_emit(kind, **kw):
        emitted.append((kind, kw))

    real_run, real_emit = diagnostics.run, bus.emit
    diagnostics.run, bus.emit = fake_run, fake_emit
    try:
        r = asyncio.run(WS._workstation())
    finally:
        diagnostics.run, bus.emit = real_run, real_emit
    titles = [s["title"] for s in r["sections"]]
    check("five sections", titles == ["Machine", "Systems", "Lab", "Body", "Focus"], titles)
    sysl = next(s["lines"] for s in r["sections"] if s["title"] == "Systems")
    check("systems carry their own status label", sysl == ["OK model: the model is answering",
                                                            "FAULT icloud: Apple is refusing my sign-in"], sysl)
    check("it goes on the HUD as a brief", emitted and emitted[0][0] == "brief"
          and emitted[0][1].get("eyebrow") == "WORKSTATION", emitted)
    check("he hears one short line", r["spoken"] == "The workstation's on screen, sir. One thing needs attention.", r["spoken"])
    body = next(s["lines"] for s in r["sections"] if s["title"] == "Body")
    check("an empty watch day says so", body == ["Nothing from your watch today yet"], body)
    focus_l = next(s["lines"] for s in r["sections"] if s["title"] == "Focus")
    check("focus is shown", focus_l == ["Focus mode off"], focus_l)


def audit_steps_1_3() -> None:
    print("\n-- the audit of steps 1-3 (2026-12-07) --")
    import icloud
    seen = {"calendars": 0}
    have_health = {"on": False}

    class Client:
        async def principal(self):
            return "p"

        async def home(self, p):
            return "h"

        async def calendars(self, h):
            seen["calendars"] += 1
            cals = [{"url": "home", "name": "Home", "kinds": {"VEVENT"}}]
            if have_health["on"]:
                cals.append({"url": "health", "name": "JARVIS Health", "kinds": {"VEVENT"}})
            return cals

        async def events(self, url, s, e):
            return ""

        async def todos(self, url):
            return ""

        async def close(self):
            pass

    real_state = dict(icloud._state)
    try:
        # 2026-12-08: the v2 feed needs no calendar of its own (it uses his
        # default one), so the list is no longer fetched on EVERY sync while a
        # "JARVIS Health" calendar is missing - only hourly, which still finds
        # a calendar he creates while JARVIS runs.
        icloud._state["calendars"] = None
        asyncio.run(icloud.sync(Client()))
        have_health["on"] = True                     # he creates a calendar while JARVIS runs
        asyncio.run(icloud.sync(Client()))
        check("the calendar list is not fetched on every sync", seen["calendars"] == 1, seen)
        icloud._state["calendars_at"] = time.time() - 4000
        asyncio.run(icloud.sync(Client()))
        cals = icloud._state["calendars"] or []
        check("...it is refreshed hourly, which finds a calendar created while running",
              any(c["name"] == "JARVIS Health" for c in cals) and seen["calendars"] == 2, (seen, cals))
    finally:
        icloud._state.clear()
        icloud._state.update(real_state)

    import volatile
    from tools import health
    old = time.time() - 2 * 86400
    r = health.ingest_payload('{"resting_heart_rate": 77}', when=old)
    v = volatile.get(health.KEY_PREFIX + "resting_heart_rate")
    check("a reading from a two-day-old event is history, not 'what my watch says now'",
          "resting_heart_rate" in r.get("metrics", []) and not (v and (v.get("value") or {}).get("value") == 77),
          (r, v))
    health.ingest_payload('{"resting_heart_rate": 61}', when=time.time() - 600)
    v = volatile.get(health.KEY_PREFIX + "resting_heart_rate")
    check("...while this morning's event is", v and (v.get("value") or {}).get("value") == 61, v)
    # 2026-12-08: a clock trigger reads Health while the phone is locked, which
    # iOS refuses - the Shortcut runs when he opens Messages instead.
    doc = (Path(__file__).resolve().parents[2] / "docs" / "APPLE_WATCH_SETUP.md").read_text(encoding="utf-8")
    check("the Shortcut runs when he opens Messages, never on a clock",
          "Messages" in doc and "7:00 AM" not in doc and "Time of Day" not in doc)


def main() -> int:
    asyncio.run(routing())
    audit_steps_1_3()
    focus_parts()
    wellbeing_parts()
    conflict_parts()
    compare_parts()
    calculate_parts()
    company_parts()
    pulse_parts()
    workstation_parts()
    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
