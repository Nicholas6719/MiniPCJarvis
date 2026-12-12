"""E.V., step 2 (2026-12-03): the test after the build, the failure log, and the heat.

He has no 3D printer, so the "test" is the printability check plus the
slicer's estimate - and it must SAY that is as far as it goes. Failures are
written down. The machine's heat and load are watched, and the night of the
fans (2026-11-20, the model reloaded 76 times while he slept) becomes one
line in the next brief, never a midnight message.

Offline: no microphone, no speaker, no slicer, no Afterburner, a temp database.
Run: python tests/test_ev_lab.py
"""
import asyncio
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("JARVIS_DB", os.path.join(tempfile.mkdtemp(), "lab.db"))

fails = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")
    if not cond:
        fails.append(name)


async def routing() -> None:
    from brain.router import brain
    await brain.load()
    print("\n-- where his words land --")
    for text, want in (("test it", "print_test"), ("run a print test", "print_test"),
                       ("test the model", "print_test"), ("will it print", "holo_check"),
                       ("is it printable", "holo_check"), ("what's failed so far", "lab_log"),
                       ("show me the failure log", "lab_log"), ("run diagnostics", "diagnostics"),
                       ("slice it for the printer", "holo_slice")):
        d = await brain.decide(text)
        got = d[0].name if d else None
        check(f"{text!r} -> {want}", got == want, f"got {got}")


def main() -> int:
    from tools import lab
    import tools.holo_tools as H
    import tools.fabrication as F

    # The build points every gate at ONE database that outlives the build
    # (memory: gates-share-one-database). The notebook gets its own, fresh.
    import config
    from pathlib import Path as _P
    shared_db = config.DB_PATH
    config.DB_PATH = _P(tempfile.mkdtemp()) / "lab.db"

    print("\n-- the notebook --")
    check("an empty notebook says so", lab.spoken_log([]) == "Nothing's failed in the lab this month, sir.")
    lab.record("render", "a dragon", lab.FAIL, "the reconstruction ran out of memory.")
    lab.record("print_test", "bracket", lab.PASS, "")
    lab.record("print_test", "the helmet", lab.FAIL, "too large for the bed")
    got = lab.recent()
    check("failures only, newest first", [e["subject"] for e in got] == ["the helmet", "a dragon"], got)
    said = lab.spoken_log(got)
    check("read back in plain words", said.startswith("The last 2 failures, sir. The helmet print test failed today "
                                                       "- too large for the bed.")
          and "The dragon render failed today - the reconstruction ran out of memory." in said, said)
    import config
    real = config.DB_PATH
    config.DB_PATH = tempfile.mkdtemp()          # a directory: every write fails
    try:
        lab.record("render", "x", lab.FAIL, "y")
        check("a notebook that cannot be written never costs him the turn", lab.recent() == [])
    finally:
        config.DB_PATH = real

    print("\n-- the print test: as far as a test goes with no printer --")
    sliced = []
    real_inspect, real_pick, real_slice = H.inspect_part, H._pick, F.slice_part
    from pathlib import Path

    def run(chk, est=None):
        sliced.clear()

        async def inspect(path="", name=""):
            return dict(chk)

        async def slice_(p=""):
            sliced.append(p)
            return est or {"print_time": "2h 10m", "filament_g": 34.4}
        H.inspect_part, H._pick, F.slice_part = inspect, (lambda p="", n="": Path("C:/x/bracket.stl")), slice_
        try:
            return asyncio.run(lab.print_test("bracket"))
        finally:
            H.inspect_part, H._pick, F.slice_part = real_inspect, real_pick, real_slice

    good = {"name": "bracket", "fits_bed": True, "sliceable": True, "overhang_faces": 0,
            "worst_overhang_deg": 0, "thinnest_wall_mm_estimate": 2.0, "spoken": "It should print as it is, sir."}
    r = run(good)
    check("clean part: the check, the estimate, and the honest limit",
          r["spoken"] == "It should print as it is, sir. It would take about 2h 10m to print and 34 grams of "
                         "filament. " + lab.NO_PRINTER, r["spoken"])
    check("...noted as a pass", lab.recent(lab.PASS, limit=1)[0]["subject"] == "bracket")
    big = dict(good, fits_bed=False, spoken="It's 40 millimetres too large for the bed, sir.")
    r = run(big)
    check("too big for the bed: not sliced, and written down as a failure",
          sliced == [] and r["problems"] == ["too large for the bed"]
          and lab.recent(limit=1)[0]["why"] == "too large for the bed", (sliced, r))
    thin = dict(good, thinnest_wall_mm_estimate=0.4, overhang_faces=12, worst_overhang_deg=70)
    r = run(thin)
    check("thin walls and overhangs both noted", r["problems"] == [
        "walls about 0.4 mm, thinner than the nozzle", "overhangs to 70 degrees need supports"], r["problems"])
    r = run(good, est={"error": "the slicer refused that"})
    check("a slicer refusal is said, never an invented estimate",
          "wouldn't take it" in r["spoken"] and "grams" not in r["spoken"], r["spoken"])
    r = run(good, est={"error": "PrusaSlicer is not installed"})
    check("a slicer that could not RUN is not the part failing (audit)",
          r["problems"] == [] and "couldn't run the slicer" in r["spoken"], (r["problems"], r["spoken"]))

    async def none_inspect(path="", name=""):
        return {"error": "I don't have a model to check, sir"}
    H.inspect_part = none_inspect
    try:
        r = asyncio.run(lab.print_test(""))
        check("nothing to test: said, nothing logged", r.get("error") and not r.get("problems"))
    finally:
        H.inspect_part = real_inspect

    print("\n-- the render announcement offers the test; a failure is written down --")
    import render_queue as RQ
    import meshshot
    q = RQ.RenderQueue()
    said = []

    async def say(line, key, image=""):
        said.append(line)
    q._say = say
    real_shot = getattr(meshshot, "shot_async", None)

    async def no_shot(p):
        return ""
    meshshot.shot_async = no_shot
    try:
        job = RQ.Job(id="j1", tier=1, label="bracket", run=None, estimate_s=5)
        job.started = time.time() - 4
        job.result = {"stl": "C:/x/bracket.stl", "spoken_size": "40 by 20 by 5 millimetres"}
        asyncio.run(q._announce("done", job))
        check("'ready' ends with the words that run the test", said and said[-1].endswith(
            "Say test it for a print test."), said)
        job2 = RQ.Job(id="j2", tier=4, label="a dragon", run=None, estimate_s=60)
        job2.started = time.time() - 10
        job2.result = {"error": "the mesh came back empty"}
        asyncio.run(q._announce("failed", job2))
        check("a failed render is in the notebook", lab.recent(limit=1)[0]["why"] == "the mesh came back empty")
        job3 = RQ.Job(id="j3", tier=5, label="a page", run=None, estimate_s=5)
        job3.started = time.time()
        job3.result = {"page": "https://example.org"}
        said.clear()
        asyncio.run(q._announce("done", job3))
        check("no model, no test offered", said and "test it" not in said[-1], said)
    finally:
        if real_shot:
            meshshot.shot_async = real_shot

    print("\n-- the heat --")
    from tools import thermal_watch as TW
    sent = []

    class W(TW.ThermalWatch):
        temps = {"cpu_c": 50.0, "gpu_c": 45.0, "age_s": 1.0}
        pct, idle, rendering = 5.0, 0.0, False

        def _read(self):
            return self.temps

        def _cpu_pct(self):
            return self.pct

        def _idle_s(self):
            return self.idle

        def _rendering(self):
            return self.rendering

        async def _deliver(self, text, tier, key):
            sent.append((tier, text))
    snaps = [{1: ("llama-server.exe", 100.0), 2: ("brave.exe", 50.0)},
             {1: ("llama-server.exe", 1300.0), 2: ("brave.exe", 60.0)}]
    real_snap, real_sleep = TW.cpu_snapshot, TW.asyncio.sleep
    calls = [0]

    def snap():                                   # before, after, before, after...
        calls[0] += 1
        return snaps[(calls[0] - 1) % 2]
    TW.cpu_snapshot = snap

    async def no_sleep(_s):
        return None
    TW.asyncio.sleep = no_sleep
    try:
        w = W()
        t0 = 1_000_000.0
        for i in range(10):
            asyncio.run(w.step(t0 + i * 30))
        check("normal temperatures, him at the machine: nothing", sent == [])
        W.temps = {"cpu_c": 95.0, "gpu_c": 60.0, "age_s": 1.0}
        for i in range(2):
            asyncio.run(w.step(t0 + 400 + i * 30))
        check("hot for a minute: not yet", sent == [])
        asyncio.run(w.step(t0 + 460))
        check("hot for a minute and a half: one alert, the busiest thing named",
              len(sent) == 1 and sent[0][0] == "alert" and "95 degrees" in sent[0][1]
              and "my language model" in sent[0][1], sent)
        for i in range(20):
            asyncio.run(w.step(t0 + 490 + i * 30))
        check("...and not again for two hours", len(sent) == 1, len(sent))
        W.temps = {"cpu_c": 99.0, "gpu_c": 60.0, "age_s": 300.0}
        w2 = W()
        for i in range(5):
            asyncio.run(w2.step(t0 + i * 30))
        check("a frozen Afterburner reading never raises the alarm", len(sent) == 1)

        W.temps = {"cpu_c": 60.0, "gpu_c": 50.0, "age_s": 1.0}
        sent.clear()
        w3 = W()
        W.pct, W.idle = 80.0, 3600.0
        for i in range(39):                       # 19.5 minutes
            asyncio.run(w3.step(t0 + i * 30))
        check("busy while he's away, under twenty minutes: nothing", sent == [])
        asyncio.run(w3.step(t0 + 40 * 30))
        check("twenty minutes busy while he's away: one line for the brief, naming it",
              len(sent) == 1 and sent[0][0] == "notable" and "my language model" in sent[0][1]
              and "20 minutes" in sent[0][1], sent)
        for i in range(60):
            asyncio.run(w3.step(t0 + 1300 + i * 30))
        check("...once per six hours", len(sent) == 1, len(sent))
        sent.clear()
        w4 = W()
        W.idle = 30.0
        for i in range(60):
            asyncio.run(w4.step(t0 + i * 30))
        check("he is AT the machine working it hard: none of my business", sent == [])
        w5 = W()
        W.idle, W.rendering = 3600.0, True
        for i in range(60):
            asyncio.run(w5.step(t0 + i * 30))
        check("a render he asked for is not a mystery load", sent == [])
    finally:
        TW.cpu_snapshot, TW.asyncio.sleep = real_snap, real_sleep
    check("process names in his words", TW.friendly("llama-server.exe") == "my language model"
          and TW.friendly("MsMpEng.exe") == "Windows Defender" and TW.friendly("blender.exe") == "blender")
    a = {1: ("a.exe", 10.0), 2: ("b.exe", 5.0)}
    b = {1: ("a.exe", 12.0), 2: ("b.exe", 25.0), 3: ("c.exe", 4.0)}
    check("a Python process says which one (audit 2026-12-11: 'a Python process' four times)",
          TW.describe(1, "python.exe", ["python.exe", "C:\\x\\hunyuan_worker.py"]) == "a detailed 3D render"
          and TW.describe(1, "python.exe", ["python.exe", "tests\\test_faster.py"]) == "a JARVIS test run"
          and TW.describe(1, "python.exe", ["python.exe", "C:\\tools\\backup.py"]) == "a Python script, backup.py"
          and TW.describe(1, "brave.exe") == "Brave",
          TW.describe(1, "python.exe", ["python.exe", "C:\\tools\\backup.py"]))
    check("the busiest is the one that used the most in the window, not the oldest",
          TW.busiest(a, b) == ("b.exe", 20.0), TW.busiest(a, b))

    from pathlib import Path as P
    main_src = (P(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    check("registered and started at boot", "lab.register_all()" in main_src
          and 'spawn(_thermal.run(), name="thermal-watch")' in main_src)

    config.DB_PATH = shared_db
    asyncio.run(routing())
    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAILURES'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
