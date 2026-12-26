"""His watch, all day (2026-12-08): the JARVIS Health Shortcut and its feed.

He asked for readings "repeatedly throughout the day, at least every 15, 20,
30 minutes", and for a setup he cannot get wrong. iOS will not let anything
read Health while the phone is locked, so the Shortcut runs each time he
opens Messages; it writes plain lines into events in his default calendar,
dated ten years back so he never sees them; JARVIS reads and deletes them.

Judged here by what he would get:
  * the Shortcut file itself - every variable wired, every lookup that could
    come back empty (a blocking alert on his phone) kept out of the every-run
    block, every type name in that block one seen in a phone-built shortcut;
  * what the Shortcut's text turns into - the right number, with the age it
    really has, for each reading;
  * that JARVIS deletes exactly his feed events and nothing else of his;
  * that he is told, once, that it works - and which readings do not.

Offline: no network, no phone, a fresh database. Run: python tests/test_health_feed.py
"""
import asyncio
import datetime as dt
import os
import plistlib
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parents[2] / "apple"))
os.environ.setdefault("JARVIS_DB", os.path.join(tempfile.mkdtemp(), "healthfeed.db"))

fails = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")
    if not cond:
        fails.append(name)


# ------------------------------------------------------------ the Shortcut
def _refs(obj, out):
    if isinstance(obj, dict):
        if obj.get("Type") == "ActionOutput" and "OutputUUID" in obj:
            out.append(obj["OutputUUID"])
        for v in obj.values():
            _refs(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _refs(v, out)
    return out


def _texts(obj, out):
    if isinstance(obj, dict):
        if obj.get("WFSerializationType") == "WFTextTokenString":
            out.append(obj["Value"])
        for v in obj.values():
            _texts(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _texts(v, out)
    return out


def shortcut_file() -> None:
    print("\n-- the Shortcut file --")
    import make_shortcut as M
    wf = M.build()
    acts = wf["WFWorkflowActions"]
    ids = [a["WFWorkflowActionIdentifier"] for a in acts]
    P = [a["WFWorkflowActionParameters"] for a in acts]

    defined, bad_order = set(), []
    for p in P:
        for r in _refs(p, []):
            if r not in defined:
                bad_order.append(r)
        if p.get("UUID"):
            defined.add(p["UUID"])
    check("every variable refers to an action that ran before it", not bad_order, bad_order[:3])

    misplaced = []
    for t in _texts(P, []):
        for rng in (t.get("attachmentsByRange") or {}):
            pos = int(re.match(r"\{(\d+), 1\}", rng).group(1))
            units = t["string"].encode("utf-16-le")
            if units[pos * 2:pos * 2 + 2].decode("utf-16-le") != "￼":
                misplaced.append((rng, t["string"][:40]))
    check("every variable sits on its placeholder (UTF-16 positions)", not misplaced, misplaced[:3])

    depth, groups_ok = 0, True
    stack = []
    for i, p in zip(ids, P):
        if i.endswith((".repeat.each", ".conditional")):
            mode = p["WFControlFlowMode"]
            if mode == 0:
                stack.append((i, p["GroupingIdentifier"]))
            elif mode == 2:
                groups_ok &= bool(stack) and stack[-1] == (i, p["GroupingIdentifier"])
                stack.pop() if stack else None
    check("every Repeat and If is closed, in order", groups_ok and not stack)

    # where each Find Health Samples sits: inside the once-a-day If or not
    finds, in_daily = [], False
    for i, p in zip(ids, P):
        if i.endswith(".conditional"):
            in_daily = p["WFControlFlowMode"] != 2
        if i.endswith("filter.health.quantity"):
            rows = p["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"]
            label = rows[0]["Values"]["Enumeration"]["Value"]
            finds.append((label, in_daily, p))
    core = [f for f in finds if not f[1]]
    daily = [f for f in finds if f[1]]
    check("a lookup that could come back empty (a blocking alert on his phone) never runs every time",
          all((p.get("WFHKSampleFilteringGroupBy") and p.get("WFHKSampleFilteringFillMissing") is True)
              or int(p["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][1]["Values"]["Number"]) >= 7
              for _l, _d, p in core), [l for l, _d, p in core if not p.get("WFHKSampleFilteringFillMissing")])
    hr = next(p for l, _d, p in core if l == "Heart Rate")
    check("heart rate is the newest single sample, never grouped (Shortcuts ADDS a group's heart rates up)",
          "WFHKSampleFilteringGroupBy" not in hr and hr["WFContentItemSortOrder"] == "Latest First"
          and hr["WFContentItemLimitEnabled"] is True and hr["WFContentItemLimitNumber"] == 1, hr)
    proven = {"Heart Rate", "Resting Heart Rate", "Steps", "Active Calories"}
    check("the every-run block uses only type names seen in phone-built shortcuts",
          {l for l, _d, _p in core} <= proven, [l for l, _d, _p in core])
    check("...and the rest wait for the once-a-day block, each on its own",
          [l for l, _d, _p in daily] == ["Heart Rate Variability", "Sleep", "Respiratory Rate", "Oxygen Saturation"],
          [l for l, _d, _p in daily])
    check("sleep looks back with 'in the last 1 day' (no filter and 'between' find nothing)",
          any(l == "Sleep" and p["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][1]
              == {"Bounded": True, "Operator": 1001, "Property": "Start Date", "Removable": False,
                  "Values": {"Number": "1", "Unit": 16}} for l, _d, p in daily))
    check("every 'in the last N days' row is Operator 1001, Unit 16, the number as text",
          all(f[2]["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][1]["Operator"] == 1001
              and f[2]["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][1]["Values"]["Unit"] == 16
              and isinstance(f[2]["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][1]
                             ["Values"]["Number"], str) for f in finds))
    check("the type is a locked 'Type is' row, the form the phone writes",
          all(f[2]["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][0]
              ["Values"]["Enumeration"]["WFSerializationType"] == "WFStringSubstitutableState"
              and f[2]["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][0]["Removable"] is False
              for f in finds))

    events = [p for i, p in zip(ids, P) if i.endswith("addnewevent")]
    check("five kinds of event: the core every run, four once a day", len(events) == 5, len(events))
    check("every event has an END date (unset, it would run from ten years ago to now)",
          all(e.get("WFCalendarItemEndDate") for e in events))
    check("no alert, no compose sheet, no calendar picker to get wrong",
          all(e["WFAlertTime"] == "None" and e["ShowWhenRun"] is False and "WFCalendarItemCalendar" not in e
              and "WFCalendarDescriptor" not in e for e in events))
    adj = [p for i, p in zip(ids, P) if i.endswith("adjustdate")]
    check("the events are dated 3,650 days back, ending an hour later",
          adj[0]["WFAdjustOperation"] == "Subtract" and adj[0]["WFDuration"]["Value"] == {"Unit": "days", "Magnitude": "3650"}
          and adj[1]["WFAdjustOperation"] == "Add" and adj[1]["WFDuration"]["Value"] == {"Unit": "hr", "Magnitude": "1"})

    # the once-a-day block marks the day BEFORE the first lookup that can be empty
    order = [i.split(".")[-1] for i in ids]
    first_if = order.index("conditional")
    save_at = order.index("save")
    sleep_at = next(k for k, (i, p) in enumerate(zip(ids, P)) if i.endswith("filter.health.quantity")
                    and p["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][0]
                    ["Values"]["Enumeration"]["Value"] == "Sleep")
    check("the day is marked before sleep is looked up (a watchless night: one alert, not one per open)",
          first_if < save_at < sleep_at, (first_if, save_at, sleep_at))
    rx = re.compile(M.DAY_PATTERN)
    check("the day test: the same day twice matches, anything else runs the block",
          bool(rx.search("2026-12-08|2026-12-08")) and bool(rx.search(" 2026-12-08\n|2026-12-08"))
          and not rx.search("|2026-12-08") and not rx.search("2026-12-07|2026-12-08"))

    on_disk = (HERE.parents[2] / "apple" / "JARVIS Health.shortcut").read_bytes()
    fresh = plistlib.dumps(M.build(), fmt=plistlib.FMT_XML, sort_keys=True)
    check("the committed Shortcut file is exactly what the generator builds (rebuilt after every change)",
          on_disk == fresh, "run: python apple/make_shortcut.py")
    check("...and building twice gives the same bytes", fresh == plistlib.dumps(M.build(), fmt=plistlib.FMT_XML,
                                                                                  sort_keys=True))

    sh = (HERE.parents[2] / "apple" / "install_on_mac.sh").read_text(encoding="utf-8")
    check("the Mac script signs with Apple's own tool and asks for nothing",
          "shortcuts sign --mode anyone" in sh and "set -euo pipefail" in sh
          and not re.search(r"password\s*=|read -s|sudo ", sh, re.I))
    check("...and fetches the file from where it is committed",
          "raw.githubusercontent.com/Nicholas6719/MiniPCJarvis/main/apple" in sh)
    return wf


def render(wf, values: dict, sent: str) -> list[str]:
    """What the phone would put in each event's notes: each event's Text
    template with its variables filled. `values` maps a type label to the
    lines its Repeat would produce."""
    acts = wf["WFWorkflowActions"]
    by_uid = {a["WFWorkflowActionParameters"].get("UUID"): a for a in acts}
    find_label = {}
    for a in acts:
        p = a["WFWorkflowActionParameters"]
        if a["WFWorkflowActionIdentifier"].endswith("filter.health.quantity"):
            find_label[p["UUID"]] = p["WFContentItemFilter"]["Value"]["WFActionParameterFilterTemplates"][0][
                "Values"]["Enumeration"]["Value"]
    # a Repeat's end action -> the find its start iterates
    repeat_of, open_rep = {}, {}
    for a in acts:
        p = a["WFWorkflowActionParameters"]
        if a["WFWorkflowActionIdentifier"].endswith("repeat.each"):
            if p["WFControlFlowMode"] == 0:
                open_rep[p["GroupingIdentifier"]] = p["WFInput"]["Value"]["OutputUUID"]
            else:
                repeat_of[p["UUID"]] = open_rep[p["GroupingIdentifier"]]
    notes = []
    for a in acts:
        if not a["WFWorkflowActionIdentifier"].endswith("addnewevent"):
            continue
        text_uid = a["WFWorkflowActionParameters"]["WFCalendarItemNotes"]["Value"]["attachmentsByRange"]["{0, 1}"][
            "OutputUUID"]
        t = by_uid[text_uid]["WFWorkflowActionParameters"]["WFTextActionText"]["Value"]
        s, att = t["string"], t.get("attachmentsByRange", {})
        out, pos = "", 0
        for k in sorted(att, key=lambda r: int(re.match(r"\{(\d+)", r).group(1))):
            at = int(re.match(r"\{(\d+)", k).group(1))
            out += s[pos:at]
            ref = att[k]["OutputUUID"]
            if ref in repeat_of:
                out += "\n".join(values.get(find_label[repeat_of[ref]], []))
            else:
                out += sent                                  # the formatted Current Date
            pos = at + 1
        notes.append(out + s[pos:])
    return notes


# ------------------------------------------------------------ the parser
def parser(wf) -> None:
    print("\n-- what the Shortcut's text turns into --")
    from tools import health as H
    now = dt.datetime.now().replace(microsecond=0)
    today = now.date()
    sent = now.strftime("%Y-%m-%dT%H:%M:%S")
    hour = now.replace(minute=0, second=0)
    midnight = dt.datetime.combine(today, dt.time())
    yday = midnight - dt.timedelta(days=1)
    f = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S")
    values = {
        "Heart Rate": [f"{f(now - dt.timedelta(minutes=30))};74"],       # the newest sample, alone
        "Resting Heart Rate": [f"{f(yday)};57", f"{f(midnight)};59"],
        "Steps": [f"{f(yday)};3,120", f"{f(midnight)};8,432"],
        "Active Calories": [f"{f(yday)};120.5", f"{f(midnight)};402.25"],
        "Heart Rate Variability": [f"{f(yday)};48", f"{f(midnight)};0"],
        "Sleep": [  # the watch and the phone overlapping, an awake gap, In Bed ignored
            f"{f(yday + dt.timedelta(hours=22, minutes=50))};{f(midnight + dt.timedelta(hours=7))};In Bed",
            f"{f(yday + dt.timedelta(hours=23))};{f(midnight + dt.timedelta(hours=2))};Asleep Core",
            f"{f(midnight + dt.timedelta(hours=1, minutes=30))};{f(midnight + dt.timedelta(hours=3))};Asleep Deep",
            f"{f(midnight + dt.timedelta(hours=3))};{f(midnight + dt.timedelta(hours=3, minutes=30))};Awake",
            f"{f(midnight + dt.timedelta(hours=3, minutes=30))};{f(midnight + dt.timedelta(hours=6, minutes=30))};Asleep REM",
        ],
        "Respiratory Rate": [f"{f(yday)};14.5", f"{f(midnight)};15"],
        "Oxygen Saturation": [f"{f(yday)};0.96", f"{f(midnight)};0.97"],
    }
    notes = render(wf, values, sent)
    check("five notes, one per event", len(notes) == 5, len(notes))
    parsed = [H.parse_shortcut(n) for n in notes]
    check("each note is recognised, with its send time and part",
          all(p and p["sent"] == now for p in parsed)
          and [p["part"] for p in parsed] == ["core", "hrv", "sleep", "respiratory_rate", "blood_oxygen"],
          [p and p["part"] for p in parsed])
    got = {}
    for p in parsed:
        for m, v, ts in H.readings_from(p, now=now):
            got[m] = (v, ts)
    check("heart rate: the newest sample, with the moment it was taken",
          got.get("heart_rate") == (74, (now - dt.timedelta(minutes=30)).timestamp()), got.get("heart_rate"))
    # what his phone really sent on 2026-12-25: each hour's samples ADDED UP
    sums = H.parse_shortcut("JARVIS-HEALTH 2\nsent=2026-12-25T14:21:25\npart=core\n#heart_rate\n"
                            "2026-12-25T12:00:17;3009.156178913492\n2026-12-25T13:01:20;1722.7019151794\n"
                            "2026-12-25T14:00:50;639.1434659112446\nend")
    check("a list of hourly totals gives no heart rate at all",
          H.readings_from(sums, now=dt.datetime(2026, 12, 25, 14, 22)) == [])
    quiet = H.parse_shortcut(f"JARVIS-HEALTH 2\nsent={sent}\n#heart_rate\n{f(hour - dt.timedelta(hours=1))};1100\n"
                             f"{f(hour)};141.2")
    check("...not even when a quiet hour's total looks like a believable 141", H.readings_from(quiet, now=now) == [])
    check("steps and calories: TODAY's bucket, thousands separators understood",
          got.get("steps", (0,))[0] == 8432 and got.get("active_energy", (0,))[0] == 402.25,
          (got.get("steps"), got.get("active_energy")))
    check("resting heart rate: today's, as of now",
          got.get("resting_heart_rate", (0, 0)) == (59, now.timestamp()), got.get("resting_heart_rate"))
    check("HRV with nothing today yet: yesterday's, dated yesterday midday",
          got.get("hrv", (0, 0)) == (48, (yday + dt.timedelta(hours=12)).timestamp()), got.get("hrv"))
    check("sleep: overlaps merged, In Bed and Awake left out (23:00-03:00 + 03:30-06:30 = 7 h)",
          got.get("sleep_hours", (0,))[0] == 7.0
          and got["sleep_hours"][1] == (midnight + dt.timedelta(hours=6, minutes=30)).timestamp(), got.get("sleep_hours"))
    check("blood oxygen comes through as the fraction the phone gives", got.get("blood_oxygen", (0,))[0] == 0.97)
    check("breathing rate", got.get("respiratory_rate", (0,))[0] == 15)

    print("\n-- what the phone might send instead --")
    odd = ("JARVIS-HEALTH 2\r\nsent=Dec 8, 2026 at 9:14 AM\r\npart=core\r\n#heart_rate\r\n"
           "Dec 8, 2026 at 8:00 AM;72,5\r\ngarbage line\r\n;;;\r\n#mystery\r\n1;2\r\nend")
    p = H.parse_shortcut(odd)
    r = H.readings_from(p, now=dt.datetime(2026, 12, 8, 9, 20))
    check("Apple's default date style, CRLF lines and a decimal comma are all understood",
          p["sent"] == dt.datetime(2026, 12, 8, 9, 14) and r == [("heart_rate", 72.5,
                                                                  dt.datetime(2026, 12, 8, 8, 0).timestamp())], r)
    check("a note without the marker is not his feed", H.parse_shortcut("sent=2026-12-08T09:00:00\n#steps\nx;1") is None)
    check("an enormous note is refused, not parsed", H.parse_shortcut("JARVIS-HEALTH 2\n" + "x" * 200000) is None)
    future = H.readings_from(H.parse_shortcut(
        f"JARVIS-HEALTH 2\nsent={f(now + dt.timedelta(days=2))}\n#steps\n{f(midnight)};500"), now=now)
    check("a phone clock two days fast is clamped to now", future == [("steps", 500.0, now.timestamp())], future)
    no_sleep = H.last_night([[f(yday - dt.timedelta(days=1)), f(yday - dt.timedelta(hours=18)), "Asleep Core"]], now)
    check("a night that ended more than 20 hours ago is not 'last night'", no_sleep is None, no_sleep)
    two = H.last_night([[f(yday + dt.timedelta(hours=1)), f(yday + dt.timedelta(hours=2)), "Asleep Core"],
                        [f(midnight + dt.timedelta(hours=1)), f(midnight + dt.timedelta(hours=6)), "Asleep Core"]], now)
    check("a nap yesterday is not added to last night", two and two[0] == 5.0, two)

    print("\n-- into the stores, with the age it really has --")
    import volatile
    rep = H.ingest_shortcut(notes[0])
    check("the core note stores four readings", rep.get("stored") == 4 and rep.get("part") == "core", rep)
    v = volatile.get(H.KEY_PREFIX + "heart_rate")
    check("'what my watch says' carries the reading's own age, not the moment it arrived",
          v and v["value"]["value"] == 74 and v["age_minutes"] >= 29, v)
    rep = H.ingest_shortcut(notes[4])
    v = volatile.get(H.KEY_PREFIX + "blood_oxygen")
    check("blood oxygen stored as a percentage", v and abs(v["value"]["value"] - 97) < 0.01, v)
    H.ingest_shortcut(f"JARVIS-HEALTH 2\nsent={f(now - dt.timedelta(hours=3))}\npart=core\n#heart_rate\n"
                      f"{f(hour - dt.timedelta(hours=4))};99")
    v = volatile.get(H.KEY_PREFIX + "heart_rate")
    check("an OLDER reading arriving late never replaces a newer one", v["value"]["value"] == 74, v)
    r = H.ingest_shortcut(f"JARVIS-HEALTH 2\nsent={sent}\n#heart_rate\n{f(hour)};4000")
    check("a heart rate of 4,000 is a glitch, not stored", r.get("stored") == 0, r)


# ------------------------------------------------------------ the feed
def ics(summary: str, desc: str, start: dt.datetime) -> str:
    esc = desc.replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT", f"UID:{abs(hash((summary, desc)))}",
             f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}", f"SUMMARY:{summary}"]
    # fold the long DESCRIPTION the way servers do (75 octets, continuation lines start with a space)
    d = f"DESCRIPTION:{esc}"
    lines.append(d[:75])
    for k in range(75, len(d), 74):
        lines.append(" " + d[k:k + 74])
    return "\r\n".join(lines + ["END:VEVENT", "END:VCALENDAR"]) + "\r\n"


def feed(wf) -> None:
    print("\n-- the feed: found, read, deleted - and nothing else of his touched --")
    import icloud as I
    import volatile
    now = dt.datetime.now().replace(microsecond=0)
    sent = now.strftime("%Y-%m-%dT%H:%M:%S")
    mid = dt.datetime.combine(now.date(), dt.time()).strftime("%Y-%m-%dT%H:%M:%S")
    core = render(wf, {"Heart Rate": [f"{now.replace(minute=0, second=0):%Y-%m-%dT%H:%M:%S};70"],
                       "Resting Heart Rate": [f"{mid};58"], "Steps": [f"{mid};1,204"],
                       "Active Calories": [f"{mid};88"]}, sent)[0]
    ago = now - dt.timedelta(days=3650)
    windows, deleted = [], []

    class Client:
        def __init__(self):
            self.cal = {
                "https://p1/home/": [("https://p1/home/feed1.ics", ics("JARVIS Health", core, ago)),
                                     ("https://p1/home/dentist.ics", ics("Dentist", "bring forms", ago))],
                "https://p1/work/": [("https://p1/work/x.ics", ics("JARVIS Health", "my own note, no marker", ago))],
            }

        async def raw_events(self, url, s, e):
            windows.append((s, e))
            return list(self.cal.get(url, []))

        async def delete(self, href):
            deleted.append(href)
            for rows in self.cal.values():
                rows[:] = [r for r in rows if r[0] != href]
            return True

    cals = [{"url": "https://p1/home/", "name": "Home", "kinds": {"VEVENT"}},
            {"url": "https://p1/work/", "name": "Work", "kinds": {"VEVENT"}},
            {"url": "https://p1/rem/", "name": "Reminders", "kinds": {"VTODO"}}]
    c = Client()
    rep = asyncio.run(I.pull_health(c, cals))
    check("the feed event is read", rep.get("found") == 1 and rep.get("parts") == {"core": 1}
          and rep.get("metrics", {}).get("steps") == 1204, rep)
    check("...and deleted - and ONLY it: not his dentist, not his own 'JARVIS Health' note",
          deleted == ["https://p1/home/feed1.ics"], deleted)
    s, e = windows[0]
    check("it looks where the Shortcut puts them: ten years back, with slack for a JARVIS that was off",
          s <= ago - dt.timedelta(days=9) and e >= ago + dt.timedelta(days=1) and e <= now - dt.timedelta(days=3000),
          (s, e))
    check("a Reminders list is never queried for events", len(windows) == 2, len(windows))
    check("the raw note is kept on his PC for tracing", (I.APP_DIR / "health_last_core.txt").exists())

    # the same note again (a delete that failed, a second pull) is not counted twice
    deleted.clear()
    c2 = Client()
    rep2 = asyncio.run(I.pull_health(c2, cals))
    check("a note already taken is not taken twice, but is still cleaned up",
          rep2.get("stored") == 0 and deleted == ["https://p1/home/feed1.ics"], (rep2, deleted))

    class Broken(Client):
        async def raw_events(self, url, s, e):
            if "work" in url:
                raise RuntimeError("503")
            return await super().raw_events(url, s, e)

        async def delete(self, href):
            raise RuntimeError("network down")

    volatile.put(I.KEY_FEED_SEEN, {"keys": []}, source="test")
    rep3 = asyncio.run(I.pull_health(Broken(), cals))
    check("one calendar failing and the delete failing lose nothing and raise nothing",
          rep3.get("found") == 1 and rep3.get("deleted") == 0 and rep3.get("stored") == 4, rep3)

    print("\n-- he is told it works, once - and what does not come through --")
    t0 = 1_000_000.0
    msg, told = I.feed_message({"parts": {"core": 1}, "metrics": {"heart_rate": 70, "resting_heart_rate": 58,
                                                                   "steps": 1204, "active_energy": 88}}, {}, now=t0)
    check("the first core readings: one message with the numbers",
          msg == "Your watch is connected, sir. Right now: heart rate 70 bpm, resting heart rate 58, steps today "
                 "1,204, active calories 88. I'll get fresh readings each time you open Messages.", msg)
    msg2, told = I.feed_message({"parts": {"core": 1}, "metrics": {"heart_rate": 72}}, told, now=t0 + 600)
    check("...and never again", msg2 == "", msg2)
    msg3, told = I.feed_message({"parts": {"hrv": 1, "sleep": 1}, "metrics": {"hrv": 48, "sleep_hours": 7.0}},
                                told, now=t0 + 3600)
    check("the morning parts: it waits, in case the rest land on the next pull", msg3 == "", msg3)
    msg4, told = I.feed_message({"parts": {"respiratory_rate": 1}, "metrics": {"respiratory_rate": 15}},
                                told, now=t0 + 3600 + 300)
    check("...still waiting inside the settling time", msg4 == "", msg4)
    msg5, told = I.feed_message({}, told, now=t0 + 3600 + I.DAILY_SETTLE_S + 1)
    check("then one message: what came, and what did NOT (so a wrong type name shows on day one)",
          msg5 == "Your once-a-day readings came through: heart rate variability 48 ms, last night's sleep 7.0 "
                  "hours, breathing 15 a minute. Not coming through yet: blood oxygen. Sleep and breathing need "
                  "the watch on overnight. If one stays missing for a few days, tell Claude which.", msg5)
    msg6, _ = I.feed_message({"parts": {"blood_oxygen": 1}, "metrics": {"blood_oxygen": 97}}, told, now=t0 + 99999)
    check("...and then silence", msg6 == "", msg6)
    _m, t2 = I.feed_message({"parts": {"core": 1, "hrv": 1, "sleep": 1, "respiratory_rate": 1, "blood_oxygen": 1},
                             "metrics": {"heart_rate": 70, "hrv": 48, "sleep_hours": 7, "respiratory_rate": 15,
                                         "blood_oxygen": 97}}, {}, now=t0)
    check("all of them at once: both messages straight away", "connected" in _m and "Not coming" not in _m
          and "once-a-day" in _m, _m)


# ------------------------------------------------------------ the late check-in
def late_check_in() -> None:
    print("\n-- readings after the brief: the check-in still reaches him, once --")
    import body
    import config
    con = sqlite3.connect(str(config.DB_PATH))
    con.execute("DELETE FROM health_daily")
    con.commit()
    con.close()
    import volatile
    volatile.put(body.KEY_TOLD, {"day": "1999-01-01"}, source="test")
    today = dt.date.today()
    for i in range(1, 11):
        ts = time.mktime((today - dt.timedelta(days=i)).timetuple()) + 8 * 3600
        body.record("sleep_hours", 7.5, ts)
    body.record("sleep_hours", 4.2)
    at7 = time.mktime(dt.datetime.combine(today, dt.time(7, 10)).timetuple())
    at9 = time.mktime(dt.datetime.combine(today, dt.time(9, 0)).timetuple())
    check("before the 07:30 brief has gone: nothing (the brief will say it)", body.after_readings(at7) == "")
    said = body.after_readings(at9)
    check("after it: the check-in is owed", said.startswith("Here's what I noticed, sir: you slept about 4.2 hours"),
          said)
    check("...once a day", body.after_readings(at9 + 600) == "")
    volatile.put(body.KEY_TOLD, {"day": "1999-01-01"}, source="test")
    body.lines()
    check("and the brief saying it counts as told", body.after_readings(at9) == "")


def aloud() -> None:
    """2026-12-25, his first real readings: what he hears when he asks."""
    print("\n-- what he hears --")
    import body
    import volatile
    from brain.skills import say_health, slots_health
    from tools import health as H
    con = body._connect()
    con.execute("DELETE FROM health_daily")
    con.commit()
    con.close()
    for m in H.METRICS:
        volatile.forget(H.KEY_PREFIX + m)
    now = dt.datetime.now().replace(microsecond=0)
    mid = dt.datetime.combine(now.date(), dt.time())
    f = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S")
    sent = f(now)

    def ask(q):
        s = slots_health(q)
        return say_health(s, asyncio.run(H.get_health(s.get("metric", ""))))

    d1, d2 = mid - dt.timedelta(days=1), mid - dt.timedelta(days=2)
    H.ingest_shortcut(f"JARVIS-HEALTH 2\nsent={sent}\npart=core\n#heart_rate\n{f(now - dt.timedelta(minutes=23))};82\n"
                      f"#resting_heart_rate\n{f(d2)};61\n{f(d1)};59\n{f(mid)};58\n#steps\n{f(d1)};19761\n{f(mid)};3574\n"
                      f"#active_energy\n{f(d1)};833.7\n{f(mid)};154.084\nend")
    for part, rows in (("hrv", ("105.918", "127.99", "145.8613001876103")),
                       ("respiratory_rate", ("13.83", "12.74", "13.29591836734694")),
                       ("blood_oxygen", ("96.33", "96.57", "96.42857142857143"))):
        H.ingest_shortcut(f"JARVIS-HEALTH 2\nsent={sent}\npart={part}\n#{part}\n"
                          + "\n".join(f"{f(d)};{v}" for d, v in zip((d2, d1, mid), rows)) + "\nend")
    # a night that ended long before the phone sent it lives in the daily record only
    body.record("sleep_hours", 8.04, (mid + dt.timedelta(seconds=1)).timestamp())

    check("one reading is rounded the way a person says it",
          ask("how's my hrv") == "Your heart rate variability is 146 ms today.", ask("how's my hrv"))
    check("sleep is found however early the night ended", ask("how did i sleep")
          == "You slept 8 hours and 2 minutes last night.", ask("how did i sleep"))
    check("steps, with a comma", ask("how many steps today").startswith("3,574 steps, as of "), ask("how many steps today"))
    check("'how active have i been' answers with what his watch does send",
          ask("how active have i been today").startswith("You've burned 154 active calories"), ask("how active have i been today"))
    check("breathing", ask("what's my breathing rate") == "Your breathing rate is 13 a minute today.")
    al = ask("what does my watch say")
    check("asked for everything, he gets all eight, the moment first",
          al == "Your heart rate is 82 bpm, as of 23 minutes ago; your resting heart rate is 58 bpm; 3,574 steps; "
                "you've burned 154 active calories; you slept 8 hours and 2 minutes last night; your heart rate "
                "variability is 146 ms; your breathing rate is 13 a minute; your blood oxygen is 96%.", al)

    con = body._connect()
    rows = {(d, m): v for d, m, v in con.execute("SELECT day, metric, value FROM health_daily")}
    check("the earlier days the phone sends are kept too, so his normal is known sooner",
          rows.get((d1.date().isoformat(), "resting_heart_rate")) == 59
          and rows.get((d2.date().isoformat(), "resting_heart_rate")) == 61
          and abs(rows.get((d1.date().isoformat(), "hrv"), 0) - 127.99) < 0.01
          and rows.get((mid.date().isoformat(), "resting_heart_rate")) == 58, rows)
    H.ingest_shortcut(f"JARVIS-HEALTH 2\nsent={sent}\npart=hrv\n#hrv\n{f(d1)};99\n{f(mid)};140\nend")
    kept = con.execute("SELECT value FROM health_daily WHERE metric='hrv' AND day=?", (d1.date().isoformat(),)).fetchone()
    check("...but a day that already has its morning value keeps it", kept and abs(kept[0] - 127.99) < 0.01, kept)
    con.execute("DELETE FROM health_daily WHERE metric='sleep_hours'")
    con.commit()
    con.close()
    body.record("sleep_hours", 6.5, (d1 + dt.timedelta(hours=8)).timestamp())
    check("a night from another day is said to be that day's", ask("how did i sleep")
          == f"The last I have is from {d1.strftime('%A')}: you slept 6 hours and 30 minutes.", ask("how did i sleep"))


def two_resting_readings() -> None:
    """2026-12-26, his real note: two resting readings of the 24th arrived added up."""
    print("\n-- two resting heart rates in one day --")
    import body
    from tools import health as H
    now = dt.datetime.now().replace(microsecond=0)
    mid = now.replace(hour=0, minute=0, second=20)
    f = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S")
    d = [mid - dt.timedelta(days=i) for i in range(4)]

    def send(rows):
        return H.ingest_shortcut(f"JARVIS-HEALTH 2\nsent={f(now)}\npart=core\n#resting_heart_rate\n"
                                 + "".join(f"{f(w)};{v}\n" for w, v in rows) + "end")

    def kept(w):
        return body.today_value("resting_heart_rate", w.date().isoformat())

    con = body._connect()
    con.execute("DELETE FROM health_daily WHERE metric='resting_heart_rate'")
    con.commit()
    con.close()
    send([(d[2], 115), (d[1], 0)])
    check("the very first one, added up, is not believed", kept(d[2]) is None and kept(d[1]) is None, kept(d[2]))
    r = send([(d[2], 115), (d[1], 0), (d[0], 52)])
    check("today's own reading is still taken", kept(d[0]) == 52 and r["readings"].get("resting_heart_rate") == 52, r)
    check("...and the added-up day stays empty", kept(d[2]) is None and kept(d[1]) is None, kept(d[2]))
    r = send([(d[0], 104)])
    check("today's added up is refused too, and the good one kept", kept(d[0]) == 52 and r["stored"] == 0, (kept(d[0]), r))
    send([(d[3], 80)])
    check("a real raised day is still kept", kept(d[3]) == 80, kept(d[3]))


def docs() -> None:
    print("\n-- his instructions --")
    doc = (HERE.parents[2] / "docs" / "APPLE_WATCH_SETUP.md").read_text(encoding="utf-8")
    mac = (HERE.parents[2] / "apple" / "MAC_SETUP_FOR_CLAUDE.md").read_text(encoding="utf-8")
    check("the trigger is opening Messages, never a time of day",
          "Messages" in doc and "Time of Day" not in doc and "7:00 AM" not in doc)
    check("nobody builds Health actions by hand any more", "Find Health Samples" not in doc)
    check("the Mac brief never has Claude type or paste a password",
          re.search(r"never (type|enter|paste)", mac, re.I) is not None and "install_on_mac.sh" in mac)


def main() -> int:
    import config
    config.DB_PATH = Path(tempfile.mkdtemp()) / "healthfeed.db"       # never the shared gate database
    import volatile
    volatile._db = None
    import icloud
    icloud.APP_DIR = Path(tempfile.mkdtemp())                         # never his real folder
    wf = shortcut_file()
    parser(wf)
    feed(wf)
    late_check_in()
    aloud()
    two_resting_readings()
    docs()
    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
