"""2026-12-21 17:26, the first time in days he spoke to JARVIS instead of reading
the scanner on his phone, and four things went wrong in a minute:

  * the wake took 4.8 s to chime at a dark screen, so he said the name again;
  * "I need you to do me a favor" got "Hmm, let me check." five seconds late,
    then "Sure, what can I do?" on its heels;
  * "I need you to render me a full" was cut off at "full" - twice;
  * "What would you like rendered fully?" / "Spider Man suit." was answered by
    a reflex: "No project is open at the moment, sir."

And what he wanted: a suit sized to him, from his height and the camera.
Offline, on its own temp database.
"""
import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["JARVIS_DB"] = os.path.join(tempfile.mkdtemp(), "voice_audit.db")

FAILS: list[str] = []


def check(name, ok, got=None):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"   got: {got!r}"))
    if not ok:
        FAILS.append(name)


def endpoint() -> None:
    print("\n-- he is not cut off mid-sentence --")
    from audio import endpoint as E
    secs, why = E.budget_for("I need you to render me a full", False, 0.01)
    check("'I need you to render me a full' (turn 0.01) waits for the rest", secs == E.PATIENT, (secs, why))
    secs, why = E.budget_for("I need you to render me a f", False, 0.91)
    check("'...render me a f' - a half-heard word - waits, whatever the turn model says",
          secs == E.PATIENT, (secs, why))
    secs, why = E.budget_for("I want all of my project files moved into one folder", False, 0.05)
    check("eight words that SOUND unfinished are not finished by length alone", secs == E.PATIENT, (secs, why))
    for t, p in (("I need you to render me a full Spider Man suit.", 0.95), ("What time is it", 0.9),
                 ("Go to sleep.", 0.98), ("I need a favor.", 0.9), ("Do the same.", 0.9),
                 ("Play the next one.", 0.9)):
        secs, why = E.budget_for(t, False, p)
        check(f"{t!r} still ends at once", secs <= E.FAST, (secs, why))
    check("a lone 'a' or 'I' is not a cut-off word", E.budget_for("Is it a.", False, 0.9)[0] == E.PATIENT
          and not E._CUT_WORD.search("Yes I"))


def opener() -> None:
    print("\n-- an opener is answered at once --")
    from brain import skills as K
    for t in ("I need you to do me a favor", "Jarvis, I need a favor.", "Can you do me a favor?",
              "I need some help", "Can you help me with something", "I've got a question"):
        check(f"{t!r} is an opener", bool(K._OPENER_ONLY.match(t)))
    for t in ("I need you to render me a full Spider Man suit", "do me a favor and open youtube",
              "I need help with my code", "I need you to set a timer"):
        check(f"{t!r} is a request, not an opener", not K._OPENER_ONLY.match(t))
    sk = next(s for s in K.SKILLS if s.name == "favor")
    check("...and the answer asks what he needs", sk.speak({"said": "x"}, {}) == "Of course, sir. What do you need?")


def answers() -> None:
    print("\n-- his answer to the model's question goes back to the model --")
    import orchestrator as O
    o = O.Orchestrator.__new__(O.Orchestrator)
    o._llm_asked = (time.time() - 3, "I need you to render me a full")
    check("'Spider Man suit.' after 'What would you like rendered fully?' is an answer, not project_status",
          o._answers_my_question("Spider Man suit.", "project_status") is True)
    check("'Go to sleep.' still sleeps", o._answers_my_question("Go to sleep.", "sleep") is False)
    check("'stop the render' still stops it", o._answers_my_question("stop the render", "render_stop") is False)
    check("a long new request is not an answer",
          o._answers_my_question("open youtube and play the new video from my favourite channel please",
                                 "browser_open") is False)
    o._llm_asked = (time.time() - 200, "x")
    check("a question asked minutes ago has been moved on from", o._answers_my_question("Yes.", "x") is False)
    o._llm_asked = None
    check("no question, no answer", o._answers_my_question("Spider Man suit.", "project_status") is False)
    src = (ROOT / "orchestrator.py").read_text(encoding="utf-8")
    check("the model's question is recorded, and a reflex turn clears it",
          'self._llm_asked = ((time.time(), text) if strip_markdown(full_reply).rstrip().endswith("?")' in src
          and "self._llm_asked = None          # whatever the model asked" in src)
    check("...and the tool shortlist reads the question's turn with the answer",
          '_pick_text = f"{_asked[1]} {raw_user}"' in src)


def fillers() -> None:
    print("\n-- a late filler is dropped, not stacked on the answer --")
    import orchestrator as O
    check("fillers are marked", issubclass(O._Filler, str) and O.Orchestrator.FILLER_LATE_S <= 1.5)
    src = (ROOT / "orchestrator.py").read_text(encoding="utf-8")
    prod = src[src.index("async def produce()"):src.index("producer = asyncio.create_task(produce())")]
    check("...dropped when the answer is already on its way",
          "if filler and _ft is not None and _ft.is_set():" in prod)
    check("...and when its audio is not ready in time", "time.time() - t_sent > self.FILLER_LATE_S" in prod)
    check("the filler goes in marked", "await speak_queue.put(_Filler(choice))" in src)


def body() -> None:
    print("\n-- a suit sized to him --")
    import body_fit as B
    for said, cm in (("5'10", 177.8), ("I'm five ten", 177.8), ("5 foot 10 inches", 177.8),
                     ("six foot", 182.9), ("178 cm", 178.0), ("1.78 m", 178.0), ("70 inches", 177.8)):
        got = B.parse_height(said)
        check(f"{said!r} is {cm} cm", got is not None and abs(got - cm) < 0.6, got)
    check("'twelve' is not a height", B.parse_height("twelve") is None)
    check("5'10 reads back as five foot ten", B.feet_inches(177.8) == "5 foot 10")

    import memory.store as MS

    async def no_remember(*a, **k):
        return 1
    real = MS.memory.remember
    MS.memory.remember = no_remember
    try:
        r = asyncio.run(B.measure_me())
        check("with no height on file, he is asked for it", r.get("needs") == "height" and "tall" in r["spoken"], r)
        r = asyncio.run(B.measure_me(height="garbage"))
        check("...and a non-height is not taken as one", r.get("needs") == "height", r)
        r = asyncio.run(B.measure_me(height="five ten", use_camera=False))
        check("'five ten' is kept, with proportions said as estimates",
              r.get("ok") and abs(r["height_cm"] - 177.8) < 0.6 and "estimated from your height" in r["spoken"], r)
        m = B.measurements()
        check("...and remembered for every fitted render after", abs(m.get("height", 0) - 177.8) < 0.6
              and abs(m["shoulder_width"] - 0.259 * 177.8) < 0.5, m)
    finally:
        MS.memory.remember = real

    for piece, want in (("full Spider-Man suit", "your height"), ("mask", "your head"),
                        ("left glove", "your hand"), ("boots", "your foot"), ("chest piece", "your torso")):
        got = B.target_for(piece)
        check(f"a {piece} is sized to {want}", got is not None and got[1] == want, got)
    mm, _ = B.target_for("full suit")
    check("a full suit is his height, in millimetres", abs(mm - 1778) < 6, mm)
    check("a spoon is not sized to him", B.target_for("spoon") is None)

    import numpy as np
    tris = np.array([[[0, 0, 0], [10, 0, 0], [0, 50, 0]], [[0, 0, 0], [0, 0, 20], [10, 50, 20]]], dtype=np.float32)
    out = B.fit_tris(tris, 1778.0)
    ext = (out.reshape(-1, 3).max(0) - out.reshape(-1, 3).min(0))
    check("a fitted mesh's longest side is the target, scaled evenly",
          abs(ext.max() - 1778) < 0.5 and abs(ext[0] / ext[1] - 10 / 50) < 1e-4, ext)

    class M:
        def __init__(self, x, y, v=0.99):
            self.x, self.y, self.visibility = x, y, v
    pts = [M(0.5, 0.5, 0.0)] * 33
    pts = list(pts)
    pts[0] = M(0.50, 0.10)                                  # nose
    pts[11], pts[12] = M(0.39, 0.20), M(0.61, 0.20)         # shoulders
    pts[23], pts[24] = M(0.46, 0.52), M(0.54, 0.52)         # hips
    pts[27], pts[28] = M(0.47, 0.96), M(0.53, 0.96)         # ankles
    got = B.from_landmarks(pts, 1000, 1000, 177.8)
    check("head to toe in frame: measured, scaled by his height",
          got is not None and 35 < got["shoulder_width"] < 50 and got["torso"] > 0, got)
    pts[27] = M(0.47, 0.96, 0.1)
    check("feet out of frame: no scale, no guess", B.from_landmarks(pts, 1000, 1000, 177.8) is None)


def render_hook() -> None:
    print("\n-- the render carries the fitting through his 'yes' --")
    import volatile
    import body_fit as B
    from tools import render_tools as R
    saved = volatile.get(B.KEY)
    volatile.forget(B.KEY)
    try:
        r = asyncio.run(R.make_hologram(description="full Spider-Man suit", fit_to_me=True))
        check("no height: asked first, nothing started", r.get("needs") == "height" and "how tall" in r["spoken"], r)
        volatile.put(B.KEY, {"height_cm": 177.8}, source="test")
        real = R._make_hologram

        async def asks(*a, **k):
            return {"_ask": {"question": "Shall I?", "tool": "make_hologram", "args": {"description": "suit"}},
                    "seen_fit": a[-1] if a else k.get("fit_to_me")}
        R._make_hologram = asks
        try:
            r = asyncio.run(R.make_hologram(description="full Spider-Man suit", fit_to_me=True))
        finally:
            R._make_hologram = real
        check("with his height, the question's 'yes' builds the fitted one",
              r["_ask"]["args"].get("fit_to_me") is True and r.get("seen_fit") is True, r)
        import meshio
        import numpy as np
        d = Path(tempfile.mkdtemp())
        stl = d / "suit.stl"
        meshio.write_stl(np.array([[[0, 0, 0], [300, 0, 0], [0, 900, 0]]], dtype=np.float32), str(stl))
        done = R._fit_finished({"stl": str(stl)}, "full Spider-Man suit")
        back = meshio.load(done["stl"]).reshape(-1, 3)
        check("a finished suit is scaled to his height and says so",
              done.get("fitted") and abs(float((back.max(0) - back.min(0)).max()) - 1778) < 6
              and "your height" in done.get("fit_note", ""), done)
    finally:
        volatile.forget(B.KEY)
        if saved:
            volatile.put(B.KEY, saved.get("value") or {}, source="test")


def main() -> int:
    endpoint()
    opener()
    answers()
    fillers()
    body()
    render_hook()
    print("\nALL PASS" if not FAILS else f"\n{len(FAILS)} FAILED")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
