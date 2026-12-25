"""E.V., step 1 (2026-12-03): take five, turn that off, run diagnostics, shots fired.

From his E.V. list (Spider-Man: Brand New Day): standby on "take five", turning
videos off, checking calibration, alerting him to shots fired. Each is checked
for what HE gets: where the sentence lands, what is said, and - for the two
that act - that they cannot do the opposite of what was asked.

Offline: no microphone, no speakers, no model. Run: python tests/test_ev_quick.py
"""
import asyncio
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("JARVIS_DB", os.path.join(tempfile.mkdtemp(), "ev.db"))

fails = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")
    if not cond:
        fails.append(name)


ROUTES = [
    ("take five", "sleep"), ("take ten", "sleep"), ("take five, jarvis.", "sleep"),
    ("go to sleep", "sleep"), ("take a break", "sleep"), ("give me five minutes", "sleep"),
    ("turn that off", "media_stop"), ("turn off the video", "media_stop"),
    ("stop the video", "media_stop"), ("kill the video", "media_stop"),
    ("pause the video", "media_pause"), ("pause", "media_pause"),
    ("run diagnostics", "diagnostics"), ("run a systems check", "diagnostics"),
    ("are you calibrated", "diagnostics"), ("check all systems", "diagnostics"),
    ("how's the computer doing", "stats"),
    # the seeds must not swallow what "run X" / "kill X" already meant
    ("open notepad", "open_app"), ("close notepad", "close_app"), ("switch to a british voice", None),
]
NOT_STOP = ["turn off the camera", "turn off the computer", "turn off the lights", "turn the scanner off"]


async def routing() -> None:
    from brain.router import brain
    await brain.load()
    print("\n-- where his words land --")
    for text, want in ROUTES:
        d = await brain.decide(text)
        got = d[0].name if d else None
        check(f"{text!r} -> {want}", got == want, f"got {got}")
    for text in NOT_STOP:
        d = await brain.decide(text)
        check(f"{text!r} is never 'turn that off'", not d or d[0].name != "media_stop",
              d[0].name if d else None)


def main() -> int:
    from brain import skills as S

    print("\n-- take five: standby with a clock on it --")
    for text, want in (("take five", 5), ("take ten", 10), ("give me five minutes", 5),
                       ("take a 15 minute break", 15), ("take two", 2), ("take a break", 0),
                       ("go to sleep", 0), ("take five hundred", 5), ("take 90", 0)):
        check(f"{text!r} is a {want}-minute break", S.break_minutes(text) == want, S.break_minutes(text))
    check("the sleep slots carry the minutes", S.slots_sleep("take five") == {"minutes": 5}
          and S.slots_sleep("go to sleep") == {})
    said = S.say_sleep({"minutes": 5}, {})
    check("he hears when it will check in", said.startswith("Taking five, sir. I'll check in at "), said)
    check("an ordinary standby is unchanged", S.say_sleep({}, {}) == "Standing by.")
    check("'give me five minutes' is a break, not a question (audit)",
          S.slots_sleep("give me five minutes") == {"minutes": 5}, S.slots_sleep("give me five minutes"))
    check("...but 'give me a minute to think about sleep' style questions stay questions",
          S.slots_sleep("how many hours should i sleep") is None)
    check("...and 'go to sleep in five minutes' is still a timer we don't have",
          S.slots_sleep("go to sleep in 5 minutes") is None)

    from pathlib import Path
    orch = (Path(__file__).resolve().parents[1] / "orchestrator.py").read_text(encoding="utf-8")
    fin = orch[orch.index("async def _finish_reflex"):orch.index("async def ask_confirmation")]
    check("a break schedules exactly one check-in, after the standby is entered",
          fin.index("await self.sm.to(State.SLEEPING, force=True)") < fin.index("spawn(self._break_check_in(")
          and "self._break_token = getattr(self, \"_break_token\", 0) + 1" in fin)

    import orchestrator as OM
    o = OM.Orchestrator.__new__(OM.Orchestrator)
    said_lines, woke = [], []

    class FakeSM:
        state = OM.State.SLEEPING

    async def speak(line):
        said_lines.append(line)

    async def wake_if_sleeping(surface=True):
        woke.append(surface)
        o.sm.state = OM.State.IDLE
        return True

    o.sm = FakeSM()
    o.speak_line = speak
    o.wake_if_sleeping = wake_if_sleeping
    o._arm_conversation = lambda: None
    o._break_token = 1
    import proactive as P
    real_sleep, real_idle, real_quiet = asyncio.sleep, P.user_idle_seconds, P.proactive.in_quiet_hours

    # The clock moves with the faked sleep. With only the sleep faked, the
    # "never came back" case span for five REAL minutes, a core pegged, in
    # every build (found 2026-12-25).
    real_time = OM.time

    class Clock:
        ahead = 0.0

        def __getattr__(self, name):
            return getattr(real_time, name)

        def time(self):
            return real_time.time() + self.ahead
    clock = Clock()

    async def no_wait(s):
        clock.ahead += s

    def run_break(idle=10.0, quiet=False, token=1, state=OM.State.SLEEPING, turned_after=False):
        said_lines.clear()
        woke.clear()
        o.sm.state = state
        o._break_token = token
        o._last_turn_at = time.time() + 10 if turned_after else 0.0
        OM.asyncio.sleep, OM.time, clock.ahead = no_wait, clock, 0.0
        P.user_idle_seconds = lambda: idle
        P.proactive.in_quiet_hours = lambda now=None: quiet
        try:
            asyncio.run(o._break_check_in(5, 1))
        finally:
            OM.asyncio.sleep, P.user_idle_seconds, P.proactive.in_quiet_hours = real_sleep, real_idle, real_quiet
            OM.time = real_time
        return list(said_lines)

    got = run_break()
    check("five minutes on, at the machine: one quiet check-in", got == ["That's five minutes, sir. I'm here when you "
                                                                         "need me."], got)
    check("...without lighting the screen or raising the window", woke == [False], woke)
    check("he woke me himself meanwhile: nothing", run_break(state=OM.State.IDLE) == [])
    check("a newer standby replaced it: nothing", run_break(token=2) == [])
    check("he talked to me during the break: nothing", run_break(turned_after=True) == [])
    check("quiet hours: nothing", run_break(quiet=True) == [])
    o.BREAK_WAIT_S = 0
    check("he walked away and never came back: nothing, not a word to an empty room",
          run_break(idle=99999.0) == [])

    print("\n-- turn that off: never the toggle that starts a paused video --")
    import tools.windows_tools as W
    pressed = []
    real_ctl, real_play = W.media_control, W.playing_now
    W.media_control = lambda action: pressed.append(action) or {"sent": action}
    real_tsleep = W.time.sleep if hasattr(W, "time") else None
    import time as _time
    _time_sleep = _time.sleep
    _time.sleep = lambda s: None
    try:
        W.playing_now = lambda samples=4: []
        r = W.media_stop()
        check("nothing playing: the key is NOT pressed", r == {"nothing": True} and pressed == [], (r, pressed))
        seq = [["brave.exe"], []]
        W.playing_now = lambda samples=4: seq.pop(0)
        r = W.media_stop()
        check("a video playing: pressed once, and it stopped", pressed == ["play_pause"] and r.get("video")
              and r.get("stopped") == ["Brave"], (r, pressed))
        pressed.clear()
        seq = [["spotify.exe"], ["spotify.exe"]]
        W.playing_now = lambda samples=4: seq.pop(0)
        r = W.media_stop()
        check("still playing afterwards: said, not claimed", r.get("still") and r.get("what") == "Spotify", r)
    finally:
        W.media_control, W.playing_now = real_ctl, real_play
        _time.sleep = _time_sleep
    check("what he hears", S.say_media_stop({}, {"nothing": True}) == "Nothing's playing, sir."
          and S.say_media_stop({}, {"video": True, "stopped": ["Brave"]}) == "Video's off."
          and S.say_media_stop({}, {"still": True, "what": "Spotify"}).startswith("I pressed stop, but Spotify"))
    import inspect
    src = inspect.getsource(W.playing_now) + inspect.getsource(W.render_sessions)
    check("every output device is listened to, not just the default (it heard nothing on his machine)",
          "render_sessions()" in inspect.getsource(W.playing_now) and "GetAllSessions()" not in
          inspect.getsource(W.playing_now) and "EDataFlow.eRender" in src and "DEVICE_STATE.ACTIVE" in src)
    check("JARVIS's own sound is never 'what's playing'",
          all(x in W._OWN_AUDIO for x in ("jarvis", "python", "bc125at")))

    print("\n-- run diagnostics: worst first --")
    from tools import diagnostics as D
    allok = D.report([("ok", "model", "the model is fine"), ("ok", "wake", "the wake word is fine")])
    check("all clear says so", allok.startswith("All systems normal, sir. The model is fine"), allok)
    mixed = D.report([("ok", "model", "the model is fine"), ("warn", "temperatures", "running warm"),
                      ("fault", "scanner", "I can't hear the scanner")])
    check("faults lead, then warnings, then one line for the rest",
          mixed.startswith("2 things need attention, sir. I can't hear the scanner. Running warm.")
          and mixed.endswith("Everything else is normal."), mixed)

    class FakeO:
        wakes_accepted, wakes_rejected, wakes_closer = 0, 22, 0
    import orchestrator as OM2
    real_o = OM2.orchestrator
    OM2.orchestrator = FakeO()
    try:
        st, _, said = D.check_wake()
        check("twenty-two wakes and none let in: flagged (the six days of 11-21)", st == "warn" and "22" in said,
              (st, said))
        FakeO.wakes_accepted, FakeO.wakes_closer = 3, 1
        st, _, said = D.check_wake()
        check("...and a working one says how many were saved by the closer listen", st == "ok" and "1 of them" in said,
              said)
    finally:
        OM2.orchestrator = real_o
    from tools import thermals as T
    real_read = T.read
    try:
        T.read = lambda: None
        check("Afterburner closed: 'can't read', never 'fine'", T.diagnostic()[0] == "warn")
        T.read = lambda: {"cpu_c": 95.0, "gpu_c": 70.0, "age_s": 1.0}
        check("95 degrees is a fault", T.diagnostic()[0] == "fault", T.diagnostic())
        T.read = lambda: {"cpu_c": 50.0, "gpu_c": 46.0, "age_s": 1.0}
        s = T.diagnostic()
        check("50 and 46 is normal, and says both", s[0] == "ok" and "50" in s[2] and "46" in s[2], s)
        T.read = lambda: {"cpu_c": 50.0, "gpu_c": 46.0, "age_s": 300.0}
        check("a frozen Afterburner is not trusted", T.diagnostic()[0] == "warn")
    finally:
        T.read = real_read

    async def boom():
        raise RuntimeError("check fell over")
    real_checks = list(D.CHECKS)
    D.CHECKS[:] = [boom, lambda: ("ok", "machine", "memory is fine")]
    try:
        r = asyncio.run(D.run())
        check("a check that crashes is reported, and the rest still run",
              len(r["checks"]) == 2 and r["checks"][0]["status"] == "warn", r)
    finally:
        D.CHECKS[:] = real_checks

    print("\n-- shots fired leads --")
    import scanner_desk as SD
    desk = SD.ScannerDesk()
    desk.hearing_now = lambda _now: None
    inc = {"types": ["shots_fired"], "label": "shots fired", "town": "Framingham", "channel": "Framnghm PD",
           "address": "", "family": "police", "summary": ""}
    desk._unconfirmed = lambda i: False
    spoken = desk.compose(inc, SD.URGENT)[0]
    check("the first words he hears are the danger", spoken.startswith("Shots fired, sir. "), spoken)
    desk._unconfirmed = lambda i: True
    spoken = desk.compose(inc, SD.ALERT)[0]
    check("...and unconfirmed says so first", spoken.startswith("Possible shots fired, unconfirmed. "), spoken)
    check("...and said ONCE, not 'Shots fired, sir. shots fired' (audit)",
          spoken.lower().count("shots fired") == 1, spoken)
    desk._unconfirmed = lambda i: False
    told = dict(inc, summary="Shots fired on Elm Street, two people seen running")
    sp2 = desk.compose(told, SD.URGENT)[0]
    check("a summary that opens with it is not doubled either",
          sp2.lower().count("shots fired") == 1 and sp2.startswith("Shots fired, sir."), sp2)
    desk._unconfirmed = lambda i: True
    other = dict(inc, types=["structure_fire"], label="a working fire", family="fire")
    desk._unconfirmed = lambda i: False
    check("other calls are unchanged", desk.compose(other, SD.URGENT)[0].startswith("Scanner, sir: "))

    asyncio.run(routing())
    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAILURES'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
