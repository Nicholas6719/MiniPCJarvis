"""The audit of 2026-12-25: a scanner that spent two and a half days listening
to nothing, and a storm on a channel too weak to follow.

From 02:22 on 2026-12-23 an unnamed signal on 152.6 MHz held the scanner: 7,970
stops, 39 hours, not one real sentence. Separately, Framingham Fire's signal was
weak on Christmas Eve and the storm came to him as two "unusually busy" messages.
Under them sat older faults: calls that stayed open for
hours on "Mm-hmm." and took in other calls' engines, "Medical Nine Mary Drive",
"Now a medical call.", a raw transcript sent as an update, a morning summary that
led with Boston. Every rule here was replayed on the real days before shipping.

Offline, on its own temp database; the console is a fake transport.
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["JARVIS_DB"] = os.path.join(tempfile.mkdtemp(), "dec25.db")

import httpx  # noqa: E402

import scanner_desk as SD  # noqa: E402
import volatile  # noqa: E402
from scanner import rules  # noqa: E402
from scanner import store as S  # noqa: E402
from scanner.client import HEADERS, ConsoleClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAILS: list[str] = []


def check(name, ok, got=None):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"   got: {got!r}"))
    if not ok:
        FAILS.append(name)


def addresses() -> None:
    print("\n-- a street is a street, not the word before it --")
    for said, want in (
            ("Medical very dry. Medical. Nine Mary Drive. Engine three.", "9 Mary Dr"),
            ("Okay. Ambulance 3. Medical Carlton Road. Apartment A.", "Carlton Rd"),
            ("Medical 32 book street. 32 book street. Good eight.", "32 Book St"),
            ("The twenty eight Miriam Road for the Central Station", "28 Miriam Rd"),
            ("The crash is injury from Route 9 West North Main Street South.", "Route 9 westbound"),
            ("Ladder three. Medical 1598 Seven Old Avenue.", "1598 Seven Old Ave"),
            ("Engine one Main Street for the alarm", "Main St"),
            ("Report of smoke at 12 Seven Hills Road", "12 Seven Hills Rd"),
            ("Respond to 45 Union Avenue for the alarm", "45 Union Ave"),
            ("Transporting to Medical Center Drive", "Medical Center Dr"),
            ("At St. Mary's Road", "")):
        got = rules.extract_address(said)[0]
        if want:
            check(f"{said[:48]!r} -> {want}", got == want, got)
        else:
            check(f"{said[:48]!r} does not raise", isinstance(got, str), got)
    orders = {tuple(rules.read("Car struck a pole, wires down across the road, crash").types) for _ in range(5)}
    check("equal kinds come out in one fixed order", len(orders) == 1 and
          list(next(iter(orders))) == sorted(next(iter(orders)), key=lambda k: (-rules.KINDS[k].severity, rules._KIND_ORDER[k])),
          orders)


def desk_with(sent: list) -> SD.ScannerDesk:
    async def deliver(text, tier, key="", subject="", written=""):
        sent.append({"text": text, "written": written or text, "key": key, "tier": tier})
        return {"delivered": "telegram", "tier": tier, "message_id": 90000 + len(sent)}

    async def nothing(*_a, **_k):
        return None

    async def yes(*_a, **_k):
        return True
    d = SD.ScannerDesk()
    d.deliverer, d.summariser, d.clip_sender, d.editor = deliver, nothing, yes, yes
    d.quiet_hours = lambda: False
    return d


FD = "Framnghm FD"


def call(now, minutes_ago, types, address="", street="", units=(), said="", **more) -> int:
    k = rules.KINDS[types[0]] if types else rules.BURST
    t = now - minutes_ago * 60
    return S.create_incident({
        "first_ts": t, "last_ts": now - 20, "town": "Framingham", "miles": 0.0, "agency": "FD", "channel": FD,
        "family": k.family if types else "fire", "kind": k.key, "label": k.label, "severity": k.severity,
        "types": list(types), "address": address, "street": street, "units": list(units), "roads": [], "details": [],
        "said": [{"ts": t, "text": said or "Medical 32 Book Street", "hit": 1, "channel": FD}],
        "hits": 1, "status": "active", **more})


def close_all() -> None:
    for i in S.incidents_since(0):
        S.update_incident(i["id"], {"status": "over", "last_ts": 1.0})


async def membership() -> None:
    print("\n-- a call keeps what is about it, and nothing else --")
    now = time.time()
    d = desk_with([])

    def attach(hid, text, at=now):
        row = {"id": hid, "ts": at - 3, "end_ts": at, "name": FD, "town": "Framingham", "agency": "FD"}
        return d._attach(row, text, 0.9, rules.read(text, "Framingham"))

    iid = call(now, 5, ["medical"], "32 Book St", "book st", ["Ambulance 2"])
    check("'Mm-hmm.' joins nothing", attach(11, "Mm-hmm.") is None)
    check("a fact does", attach(12, "Two patients, transporting one to MetroWest") == iid)
    check("...and so do units sent while it is fresh", attach(13, "Engine 5, Ambulance 1 responding") == iid
          and "Engine 5" in S.incident(iid)["units"], S.incident(iid)["units"])
    check("a numbered address somewhere else is another call",
          attach(14, "Showboy ambulance three. Mutual aid ambulance. 110 Hunting Lane. Sureborn. Ambulance 3.") is None)
    close_all()
    iid = call(now, 100, ["medical"], "32 Book St", "book st", ["Ambulance 2"])
    check("words on the channel 100 minutes after the last word about it are not about it",
          attach(15, "Clear parking garage. Engine two. Engine five on the way") is None, S.incident(iid)["units"])
    check("...but its own street still is", attach(16, "Ambulance 2 clear of 32 Book Street") == iid)
    close_all()
    old = call(now, 101, ["alarm"], "57 Kendall St", "kendall st", ["Engine 5"], "Fire alarm 57 Kendall Street")
    row = {"id": 17, "ts": now - 3, "end_ts": now, "name": FD, "town": "Framingham", "agency": "FD"}
    text = "Fire alarm sounding, Ambulance 4 respond"
    got = d._merge(row, rules.read(text, "Framingham"), text, 0.9)
    check("an alarm heard 101 minutes after another is its own call", got and got != old, (got, old))
    close_all()
    fire = call(now, 50, ["structure_fire"], "8 Mellon St", "mellon st", ["Engine 3"], "Possible fire 8 Mellon Street")
    text = "Engine 3 to command, we have fire on the second floor"
    got = d._merge(dict(row, id=18), rules.read(text, "Framingham"), text, 0.9)
    check("a fire fifty minutes in is still that fire", got == fire, (got, fire))
    close_all()
    spell = call(now, 240, [], burst=1)
    text = "Report of a structure fire at 12 Union Avenue"
    got = d._merge(dict(row, id=19), rules.read(text, "Framingham"), text, 0.9)
    check("a call is not backdated into a busy spell that began four hours ago", got and got != spell, (got, spell))
    await d.settle()
    close_all()
    said = [{"ts": 1, "text": "dispatch"}] + [{"ts": 2 + i, "text": f"chat {i}", "context": True} for i in range(9)] \
        + [{"ts": 20, "text": "two patients", "context": True, "ties": True}]
    said += [{"ts": 30 + i, "text": f"more chat {i}", "context": True} for i in range(6)]
    kept = [s["text"] for s in SD._keep_said(said)]
    check("the lines kept are the ones that matter", kept[0] == "dispatch" and "two patients" in kept
          and len(kept) <= SD.SAID_KEEP, kept)


def wording() -> None:
    print("\n-- what he is told --")
    d = desk_with([])
    base = {"id": 1, "channel": FD, "town": "Framingham", "tier": SD.FYI, "types": ["medical"], "label": "a medical call",
            "address": "32 Book St", "units": [], "details": [], "said": [], "status": "active"}
    body = d.news({"label": f"unusual activity on {FD}", "address": "", "details": [], "units": [], "summary": ""}, base)
    check("a busy spell that turns out to be a call says what and where, once",
          body == "The traffic is for a medical call at 32 Book Street.", body)
    body = d.news({"label": "a fire alarm", "address": "32 Book St", "details": [], "units": [], "summary": ""},
                  dict(base, label="a reported structure fire", types=["structure_fire"]))
    check("a call that got worse still says so", body == "Now a reported structure fire.", body)
    heard = "Medical One and Mel Wayne Avenue. Cleaning hand dialysis. Angular two. Medical one and Mount Wayne Avenue."
    inc = dict(base, said=[{"ts": 1, "text": heard}])
    check("the raw transcript is not a summary",
          SD.checked("Medical One and Mel Wayne Avenue. Cleaning hand dialysis. Angular two.", inc) == "")
    inc = dict(base, said=[{"ts": 1, "text": "Smoke showing from the roof of the garage. Engine 3 is on scene."}])
    check("one true sentence quoted whole is kept",
          SD.checked("Smoke showing from the roof of the garage.", inc) != "")

    print("\n-- the morning summary starts at home --")
    close_all()
    t0 = time.time() - 7 * 3600
    for i, (town, miles, kind) in enumerate((("Boston", 20.0, "robbery"), ("Burlington", 19.0, "structure_fire"),
                                             ("Natick", 5.0, "alarm"), ("Framingham", 0.0, "medical"))):
        k = rules.KINDS[kind]
        S.create_incident({"first_ts": t0 + i * 600, "last_ts": t0 + i * 600 + 60, "town": town, "miles": miles,
                           "agency": "FD", "channel": FD, "family": k.family, "kind": k.key, "label": k.label,
                           "severity": k.severity, "types": [kind], "hits": 1, "status": "over"})
    S.log_hit({"id": 5001, "ts": t0 + 5, "end_ts": t0 + 6, "duration": 1.0, "channel": 1, "name": FD, "freq": 154.1,
               "town": "Framingham", "agency": "FD", "quality": None, "audio_path": "a.wav"})
    spoken, _w = d.night_summary(t0 - 60, t0 + 6 * 3600)
    check("his own town first, whatever hour it came",
          spoken.index("here") < min(spoken.find(x) for x in ("Boston", "Burlington", "Natick") if x in spoken), spoken)


class FakeConsole:
    """The console's lockout path: state, drafts, apply."""

    def __init__(self, drafts=None, refuse=False):
        self.lockouts: list[float] = []
        self.drafts = drafts or {"channels": {}, "settings": None, "lockouts": {"add": [], "remove": []}}
        self.refuse, self.calls = refuse, []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, req.url.path))
        if req.headers.get("X-Scanner-Client") != "1":
            return httpx.Response(403)
        if req.url.path == "/api/state":
            return httpx.Response(200, json={"channels": [], "lockouts": self.lockouts})
        if req.url.path == "/api/drafts" and req.method == "GET":
            return httpx.Response(200, json=self.drafts)
        if req.url.path == "/api/drafts":
            self.drafts = json.loads(req.content)
            return httpx.Response(200, json=self.drafts)
        if req.url.path == "/api/drafts/clear":
            self.drafts = {"channels": {}, "settings": None, "lockouts": {"add": [], "remove": []}}
            return httpx.Response(200, json={"ok": True})
        if req.url.path == "/api/apply":
            if self.refuse:
                return httpx.Response(500)
            self.lockouts += self.drafts["lockouts"]["add"]
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)


def client_for(fake) -> ConsoleClient:
    c = ConsoleClient()
    c._client = httpx.AsyncClient(base_url="http://127.0.0.1:1", headers=HEADERS, transport=httpx.MockTransport(fake))
    return c


async def lockout_path() -> None:
    print("\n-- locking a frequency out, through the console's own backed-up path --")
    f = FakeConsole()
    c = client_for(f)
    check("it is locked out", await c.lock_out(152.6) == "" and f.lockouts == [152.6], f.lockouts)
    n = len(f.calls)
    check("already there: nothing is written", await c.lock_out(152.6) == "" and len(f.calls) == n + 1, f.calls[n:])
    f = FakeConsole(drafts={"channels": {"7": {"index": 7}}, "settings": None, "lockouts": {"add": [], "remove": []}})
    why = await client_for(f).lock_out(152.6)
    check("his unsaved edits stop it, untouched", "unsaved" in why and "7" in f.drafts["channels"]
          and not any(m == "POST" for m, _ in f.calls), (why, f.calls))
    f = FakeConsole(refuse=True)
    why = await client_for(f).lock_out(152.6)
    check("a failed write says so and leaves no draft behind", why and not f.drafts["lockouts"]["add"], (why, f.drafts))


async def airtime() -> None:
    print("\n-- a signal that holds the scanner and says nothing --")
    now = time.time()
    sent: list[dict] = []
    d = desk_with(sent)
    fake = FakeConsole()
    d.client = client_for(fake)
    hid = [100000]

    def hits(freq, name, n, secs, words="", since=7000.0, audio=True):
        for i in range(n):
            hid[0] += 1
            ts = now - since + i * (since - 200) / max(1, n)
            S.log_hit({"id": hid[0], "ts": ts, "end_ts": ts + secs, "duration": secs, "channel": 1, "name": name,
                       "freq": freq, "town": "", "agency": "", "quality": None,
                       "audio_path": "x.wav" if audio else ""})
            if words:
                S.set_transcript(hid[0], words, 0.9)
    hits(152.6, "", 140, 18.0)
    hits(155.0, "", 100, 19.0, "Engine three respond to the alarm")     # unnamed, but people are talking
    hits(154.4, "Loud PD", 100, 19.0)                                   # wordless, but his own channel
    check("nothing is judged before his channels are known", d._hogs(now) == [])
    d._by_freq = {SD.freq_key(154.4): "Loud PD", SD.freq_key(154.1): FD}
    got = [a["freq"] for a in d._hogs(now)]
    check("only the unnamed, wordless one", got == [152.6], got)
    r = await d._check_airtime(now)
    check("it is locked out on the scanner", r == "locked" and fake.lockouts == [152.6], (r, fake.lockouts))
    check("he is told once, silently, with the way back", len(sent) == 1 and sent[0]["key"].startswith("scanner-fyi:")
          and "152.6 megahertz" in sent[0]["text"] and "Lockouts" in sent[0]["text"], sent)
    check("no more than one look in ten minutes", await d._check_airtime(now + 60) == "")
    d._last_airtime = 0.0
    await d._check_airtime(now + 30)
    check("...and it is not said again", len(sent) == 1, sent)
    check("it is not transcribed any more", SD.freq_key(152.6) in d._junk)
    d.after_id = 0
    q = len(d._queue)
    await d.ingest([{"id": 900001, "start": now, "end": now + 2, "freq": 152.6, "name": "", "audio_path": "x.wav"}], 900001)
    check("...a new one never reaches the recogniser", len(d._queue) == q and d.stats["junk_skipped"] == 1, d.stats)

    volatile.put(d.AIRTIME_KEY, {"locks": [now - 60] * d.HOG_LOCKS_A_DAY}, source="test")
    d._last_airtime, fake.lockouts = 0.0, []
    r = await d._check_airtime(now + 30)
    check("after three in a day it only tells him", r == "told" and not fake.lockouts and "couldn't" in sent[-1]["text"],
          (r, fake.lockouts))

    print("\n-- his own town's channel he can no longer follow --")
    volatile.put(d.AIRTIME_KEY, {"told": {str(SD.freq_key(152.6)): now}}, source="test")
    # two weeks of a channel read one time in five, then three hours of one in a hundred
    for i in range(600):
        hid[0] += 1
        ts = now - 86400 * 5 + i * 60
        S.log_hit({"id": hid[0], "ts": ts, "end_ts": ts + 4, "duration": 4.0, "channel": 1, "name": FD, "freq": 154.1,
                   "town": "Framingham", "agency": "FD", "quality": None, "audio_path": "x.wav"})
        if i % 5 == 0:
            S.set_transcript(hid[0], "Engine three respond to Union Avenue", 0.9)
    check("a quiet afternoon is not deafness", d._faint(now) is None, d._faint(now))
    hits(154.1, FD, 100, 0.8, since=9000.0)
    f = d._faint(now)
    check("a hundred scraps and no words is", f and f["name"] == FD and f["good"] == 0, f)
    d.hearing_now = lambda _now: None
    d._last_airtime, n = 0.0, len(sent)
    r = await d._check_airtime(now + 40)
    check("he is told", r == "faint" and len(sent) == n + 1 and "Framingham Fire" in sent[-1]["text"], (r, sent[-1:]))
    d._last_airtime = 0.0
    check("...once a day", await d._check_airtime(now + 50) == "" and len(sent) == n + 1)
    volatile.put(d.AIRTIME_KEY, {}, source="test")


async def the_checkup() -> None:
    print("\n-- the check-up tells the truth --")
    import diagnostics as D
    import tools.builtin as B
    from audio.tts import tts

    class Alive:
        returncode = None
    real = (tts._active, tts.pocket._proc, tts.pocket._port, dict(B.LAST_SEARCH))
    found = {}

    async def look():
        got = await D.run_diagnostics()
        found.clear()
        found.update({c["name"]: c for c in (got["checks"] if isinstance(got, dict) else got)})
    try:
        tts._active = lambda: tts.pocket
        tts.pocket._proc, tts.pocket._port = Alive(), 5
        B.LAST_SEARCH.update(ts=0.0, provider=None, results=None)
        await look()
        v, w = found["Voice Synthesis"], found["Web Search"]
        check("the voice he uses is up, and named", v["status"] == "ok" and "Pocket" in v["detail"], v)
        check("no search yet is not a blocked search", w["status"] == "ok" and "blocked" not in w["detail"], w)
        B.LAST_SEARCH.update(ts=1.0, provider="duckduckgo", results=9)
        await look()
        check("nine results are nine results", found["Web Search"]["status"] == "ok", found["Web Search"])
        B.LAST_SEARCH.update(ts=1.0, provider="wikipedia", results=2)
        await look()
        check("Wikipedia alone is still said to be limited", found["Web Search"]["status"] == "warn", found["Web Search"])
        B.LAST_SEARCH.update(ts=1.0, provider="", results=0)
        await look()
        check("an empty search is still an error", found["Web Search"]["status"] == "error", found["Web Search"])
    finally:
        tts._active, tts.pocket._proc, tts.pocket._port = real[:3]
        B.LAST_SEARCH.update(real[3])


def measuring() -> None:
    print("\n-- 'measure me': the real pose model, on a figure drawn to known proportions --")
    import cv2
    import numpy as np
    import body_fit as B
    src = (ROOT / "body_fit.py").read_text(encoding="utf-8")
    check("matplotlib is stubbed before mediapipe loads (the camera could never have worked)",
          src.index("_stub_matplotlib()\n") < src.index("import mediapipe as mp"))
    check("the model ships in the bundle", "models/pose_landmarker_full.task" in
          (ROOT / "jarvis-sidecar.spec").read_text(encoding="utf-8"))
    check("...and is here to be measured with", B.camera_available())
    H, W, c, top, tall = 1080, 810, 405, 160, 800
    skin, shirt, pant = (150, 180, 225), (140, 60, 30), (70, 50, 40)
    im = np.full((H, W, 3), (200, 205, 210), np.uint8)
    cv2.rectangle(im, (0, top + tall), (W, H), (120, 130, 140), -1)
    at = lambda f: top + int(f * tall)                                  # noqa: E731
    sy, hy, ky, ay, sw, hw = at(.182), at(.47), at(.715), at(.961), 92, 52
    for s in (-1, 1):
        cv2.line(im, (c + s * hw, hy), (c + s * (hw + 6), ky), pant, 58, cv2.LINE_AA)
        cv2.line(im, (c + s * (hw + 6), ky), (c + s * (hw + 8), ay - 6), pant, 42, cv2.LINE_AA)
        cv2.ellipse(im, (c + s * (hw + 16), ay + 14), (28, 13), 0, 0, 360, (30, 30, 30), -1)
        elbow, wrist = (c + s * (sw + 40), sy + 145), (c + s * (sw + 62), sy + 262)
        cv2.line(im, (c + s * sw, sy + 8), elbow, shirt, 42, cv2.LINE_AA)
        cv2.line(im, elbow, wrist, skin, 28, cv2.LINE_AA)
        cv2.circle(im, (wrist[0] + s * 4, wrist[1] + 20), 18, skin, -1)
    cv2.fillPoly(im, [np.array([(c - sw - 14, sy - 8), (c + sw + 14, sy - 8), (c + hw + 30, hy + 15),
                                (c - hw - 30, hy + 15)])], shirt)
    cv2.line(im, (c, sy - 30), (c, sy), skin, 42)
    cv2.ellipse(im, (c, top + 58), (42, 58), 0, 0, 360, skin, -1)
    cv2.ellipse(im, (c, top + 30), (44, 34), 0, 180, 360, (30, 40, 60), -1)
    for s in (-1, 1):
        cv2.circle(im, (c + s * 16, top + 52), 5, (40, 30, 30), -1)
    cv2.line(im, (c, top + 58), (c - 3, top + 76), (110, 140, 190), 3)
    cv2.ellipse(im, (c, top + 92), (14, 5), 0, 0, 180, (80, 80, 170), 2)

    class Cam:
        def __init__(self, frame):
            self.data, self.n = cv2.imencode(".jpg", frame)[1].tobytes(), 0

        def frame_after(self, _seq, timeout=1.0):
            self.n += 1
            return self.data, self.n
    got, want = B._measure_frames(Cam(im), 180.0, 2.0), B.estimates(180.0)
    check("a man drawn 180 cm tall is measured within a fifth of his proportions", got and all(
        abs(got[k] - want[k]) <= 0.2 * want[k] for k in ("shoulder_width", "torso", "thigh", "shank", "upper_arm")), got)
    check("an empty room measures nobody", B._measure_frames(Cam(np.full((H, W, 3), 200, np.uint8)), 180.0, 1.0) is None)


def retelling() -> None:
    print("\n-- the same facts in a sentence are not an update --")
    d = SD.ScannerDesk()
    old = {"label": "a fire alarm", "address": "39 Frederick St", "details": [], "units": ["Engine 5", "Engine 3"],
           "summary": "Framingham Fire is at a fire alarm."}

    def inc(summary, **more):
        return {"id": 1, "label": "a fire alarm", "address": "39 Frederick St", "details": [], "units": ["Engine 5", "Engine 3"],
                "tier": "fyi", "channel": FD, "town": "Framingham", "types": ["fire_alarm"], "said": [{"text": summary, "ts": time.time()}],
                "summary": summary, "status": "active", **more}
    for s in ("Framingham Fire sent Engine 5 and Engine 3 to a fire alarm at 39 Frederick Street.",
              "Fire alarm at 39 Frederick St. Engine five and Engine three responding.",
              "Engine 3 and Engine 5 were dispatched to the alarm at 39 Frederick Street."):
        check(f"no news: {s[:52]!r}", d.news(old, inc(s)) == "", d.news(old, inc(s)))
    for s in ("Fire alarm at 39 Frederick St, possibly a fire on the second floor hallway.",
              "Fire alarm at 39 Frederick St, box 5324.",
              "Engine 5 is at a fire alarm near the Bradford building.",
              "Fire alarm at 39 Frederick St, the garage.",
              "A caller says smoke and a burning smell upstairs."):
        check(f"news: {s[:55]!r}", bool(d.news(old, inc(s))), d.news(old, inc(s)))
    got = d.news(old, inc(old["summary"], units=["Engine 5", "Engine 3", "Ladder 3"]))
    check("another engine is still told", "also sent Ladder 3" in got, got)


def the_rest() -> None:
    print("\n-- the wake, the recogniser, the nights --")
    orch = (ROOT / "orchestrator.py").read_text(encoding="utf-8")
    loop = orch[orch.index("wake word detected (%.2f)"):]
    i = loop.index("if not dark:\n                        # THE CHIME FIRST")
    check("with the screen on, the chime comes before the window",
          i < loop.index('await self.play_sound("chime")') < loop.index("await self.wake_if_sleeping()"))
    from audio import tts
    check("'Standing by, sir.' is kept ready", {"Standing by.", "Standing by, sir."}
          <= set([p for p in tts.WARM_PHRASES if len(p) <= 17][:18]))
    stt = (ROOT / "audio" / "stt.py").read_text(encoding="utf-8")
    check("the recogniser's threads do not spin", 'allow_spinning", "0")' in stt and "sess_options=opts" in stt)
    import onnxruntime as ort
    o = ort.SessionOptions()
    o.add_session_config_entry("session.intra_op.allow_spinning", "0")
    check("...by a setting this runtime knows", o.get_session_config_entry("session.intra_op.allow_spinning") == "0")
    from brain.facts import facts
    from brain.night_school import night_school as ns
    q = "how many energy drinks a week can i have"
    try:
        check("a question never looked up may be", not ns._tried_lately(q))
        ns._mark_tried(q)
        check("...and once looked up is left alone for a fortnight", ns._tried_lately(q))
        facts.db.execute("UPDATE night_meta SET value=? WHERE key=?", (str(time.time() - 15 * 86400), f"tried:{q}"))
        check("...then may be again", not ns._tried_lately(q))
    finally:
        facts.db.execute("DELETE FROM night_meta WHERE key LIKE 'tried:%'")
        facts.db.commit()


async def main() -> int:
    addresses()
    await membership()
    wording()
    await lockout_path()
    await airtime()
    the_rest()
    retelling()
    measuring()
    await the_checkup()
    print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED: ' + '; '.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
