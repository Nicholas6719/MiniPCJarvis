"""E.V., step 3 (2026-12-03): his watch, against his own normal.

The road: a daily Shortcut writes the readings as JSON into the notes of an
event in his "JARVIS Health" iCloud calendar; the CalDAV sync hands them to
tools.health and never shows them as agenda. (The Telegram road could never
have worked - a bot is not handed its own sendMessage.)

The judgement: today against HIS last 30 days, only past 7 days of history,
only what is clearly off, and always a question, never a diagnosis.

And the failure that hid it all: Apple refusing the sign-in, logged nowhere.

Offline: no network, a fresh database. Run: python tests/test_ev_body.py
"""
import asyncio
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("JARVIS_DB", os.path.join(tempfile.mkdtemp(), "body.db"))

fails = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")
    if not cond:
        fails.append(name)


def ics(events):
    """events: [(start datetime, summary, description)] -> VCALENDAR text."""
    out = ["BEGIN:VCALENDAR", "VERSION:2.0"]
    for start, summary, desc in events:
        out += ["BEGIN:VEVENT", "UID:" + str(abs(hash((start, summary)))),
                "DTSTART:" + start.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                "DTEND:" + (start + dt.timedelta(minutes=5)).astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                "SUMMARY:" + summary,
                "DESCRIPTION:" + desc.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;"),
                "END:VEVENT"]
    return "\r\n".join(out + ["END:VCALENDAR"]) + "\r\n"


async def routing() -> None:
    from brain.router import brain
    await brain.load()
    print("\n-- where his words land --")
    for text, want in (("how am i doing physically", "how_am_i"), ("check in on my health", "how_am_i"),
                       ("am i run down", "how_am_i"), ("how did i sleep", "health"),
                       ("what's my heart rate", "health"), ("how's my hrv", "health"),
                       ("run diagnostics", "diagnostics")):
        d = await brain.decide(text)
        got = d[0].name if d else None
        check(f"{text!r} -> {want}", got == want, f"got {got}")


def main() -> int:
    # Everything below writes to a database of its own: the build shares one
    # that outlives it (gates-share-one-database).
    import config
    from pathlib import Path
    shared = config.DB_PATH
    config.DB_PATH = Path(tempfile.mkdtemp()) / "body.db"
    import volatile
    volatile._db = None

    import body
    from tools import health as H
    import icloud as I
    from tools import diagnostics as D

    print("\n-- what a Shortcut actually sends --")
    r = H.ingest_payload(json.dumps({"type": "health", "blood_oxygen": 0.97, "sleep_hours": 25200}))
    check("blood oxygen as a fraction and sleep in seconds are understood, not thrown away",
          r.get("stored") == 2 and abs(body.today_value("blood_oxygen", dt.date.today().isoformat()) - 97) < 0.01
          and abs(body.today_value("sleep_hours", dt.date.today().isoformat()) - 7.0) < 0.01, r)

    r = H.ingest_payload('{"type":"health","resting_heart_rate":"58 count/min","hrv":,"blood_oxygen":"97%"}')
    check("a value with its unit and an EMPTY value (no sample that day) don't lose the morning",
          r.get("stored") == 2 and "hrv" in r.get("ignored", []), r)
    check("...and true/false is never a heart rate", H.ingest_payload('{"heart_rate": true}').get("stored") == 0)

    print("\n-- his own normal --")
    con = sqlite3.connect(str(config.DB_PATH))
    con.execute("DELETE FROM health_daily")
    con.commit()
    con.close()
    today = dt.date.today()
    day = today.isoformat()
    for i in range(1, 11):
        ts = time.mktime((today - dt.timedelta(days=i)).timetuple()) + 8 * 3600
        for m, v in (("sleep_hours", 7.5), ("resting_heart_rate", 58), ("hrv", 60),
                     ("respiratory_rate", 14), ("blood_oxygen", 97)):
            body.record(m, v + (0.2 if i % 2 else -0.2), ts)
    check("ten days in: a baseline exists", abs(body.baseline("resting_heart_rate", day) - 58) < 0.3)
    for m, v in (("sleep_hours", 7.3), ("resting_heart_rate", 59), ("hrv", 58), ("respiratory_rate", 14),
                 ("blood_oxygen", 97)):
        body.record(m, v)
    check("a normal day says nothing at all", body.check_in(now=time.time()) == "" and body.lines() == [])
    body.record("sleep_hours", 5.4, time.time() + 1)
    body.record("resting_heart_rate", 66, time.time() + 1)
    body.record("hrv", 40, time.time() + 1)
    said = body.check_in(now=time.time())
    check("a short night, a raised resting rate and a low HRV: said specifically, against HIS normal",
          said.startswith("Here's what I noticed, sir: you slept about 5.4 hours, against your usual 7.5, "
                          "your resting heart rate is 66, about 8 above your normal and your heart rate "
                          "variability is 40, well under your usual 60.") , said)
    check("...and asked, with a nudge toward a real person, never a diagnosis",
          said.endswith("Anything going on? If it's been a rough stretch, a call to someone you trust might help.")
          and not any(w in said.lower() for w in ("sick", "illness", "infection", "covid", "disease", "diagnos")), said)
    body.record("hrv", 58, time.time() + 2)
    body.record("resting_heart_rate", 59, time.time() + 2)
    one = body.check_in(now=time.time())
    check("one thing off: one gentle question", one == "Here's what I noticed, sir: you slept about 5.4 hours, "
                                                        "against your usual 7.5. Anything going on?", one)
    check("the morning brief carries it", body.lines() == [(one, one)])

    print("\n-- too little history: no invented normal --")
    con = sqlite3.connect(str(config.DB_PATH))
    con.execute("DELETE FROM health_daily WHERE day < ?", ((today - dt.timedelta(days=3)).isoformat(),))
    con.commit()
    con.close()
    body.record("sleep_hours", 6.0, time.time() + 3)
    body.record("resting_heart_rate", 70, time.time() + 3)
    check("three days of history: a raised resting rate is NOT called raised", body.noticed() == [], body.noticed())
    body.record("sleep_hours", 4.5, time.time() + 4)
    check("...but four and a half hours of sleep is short by anyone's measure",
          body.noticed() == ["you slept about 4.5 hours"], body.noticed())
    body.record("sleep_hours", 7.0, time.time() + 5)

    print("\n-- late nights, from his own words --")
    con = sqlite3.connect(str(config.DB_PATH))
    con.execute("CREATE TABLE IF NOT EXISTS transcript (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
                "role TEXT NOT NULL, content TEXT NOT NULL)")
    for d in (1, 2, 4):
        t = dt.datetime.combine(today - dt.timedelta(days=d), dt.time(2, 30)).timestamp()
        con.execute("INSERT INTO transcript (ts, role, content) VALUES (?,?,?)", (t, "user", "still up"))
    t = dt.datetime.combine(today - dt.timedelta(days=3), dt.time(23, 30)).timestamp()
    con.execute("INSERT INTO transcript (ts, role, content) VALUES (?,?,?)", (t, "user", "evening"))
    con.commit()
    con.close()
    check("three nights past one in a week are counted (an 11:30 PM one is not)", body.late_nights() == 3,
          body.late_nights())
    said = body.check_in(now=time.time())
    check("...and mentioned, gently", "you've been up past one on 3 of the last seven nights" in said, said)

    print("\n-- the road in: his JARVIS Health calendar --")
    now = dt.datetime.now().astimezone()
    comps = I.components(ics([
        (now - dt.timedelta(hours=2), "JARVIS Health", json.dumps({"type": "health", "hrv": 61, "steps": 4000})),
        (now - dt.timedelta(days=1), "JARVIS Health", json.dumps({"type": "health", "hrv": 55})),
    ]), "VEVENT")
    volatile.forget(I.KEY_HEALTH_SEEN)
    n = I.ingest_health_events(comps)
    check("both events read, oldest first, so the newest reading is the one kept",
          n == 3 and (H.volatile.get("health:hrv") or {}).get("value", {}).get("value") == 61, n)
    check("...each only once", I.ingest_health_events(comps) == 0)
    bad = I.components(ics([(now - dt.timedelta(minutes=5), "JARVIS Health", "not json at all")]), "VEVENT")
    check("an event with unreadable notes is logged, never raised", I.ingest_health_events(bad) == 0)

    class FakeClient:
        def __init__(self, refuse=False):
            self.refuse = refuse

        async def principal(self):
            if self.refuse:
                raise PermissionError("Apple refused that sign-in. Two things to check.")
            return "p"

        async def home(self, p):
            return "h"

        async def calendars(self, h):
            return [{"url": "health", "name": "JARVIS Health", "kinds": {"VEVENT"}},
                    {"url": "home", "name": "Home", "kinds": {"VEVENT"}}]

        async def events(self, url, s, e):
            if url == "health":
                # newer than the unreadable one above: that one rightly moved the mark
                return ics([(now - dt.timedelta(minutes=1), "JARVIS Health",
                             json.dumps({"type": "health", "resting_heart_rate": 57}))])
            return ics([(now + dt.timedelta(hours=3), "Chemistry lecture", "")])

        async def todos(self, url):
            return ""

        async def close(self):
            pass
    I._state["calendars"] = None
    r = asyncio.run(I.sync(FakeClient()))
    from tools import phone
    agenda = [e["title"] for e in (volatile.get(phone.KEY_CAL) or {}).get("value", {}).get("events", [])]
    check("a sync reads the watch and keeps it OUT of his agenda",
          r.get("ok") and agenda == ["Chemistry lecture"]
          and (volatile.get("health:resting_heart_rate") or {}).get("value", {}).get("value") == 57, (r, agenda))

    print("\n-- the failure that hid everything --")
    real_conn = I.connected
    I.connected = lambda: True
    try:
        st, _, said = D.check_icloud()
        check("a good sync: fine", st == "ok", (st, said))
        I._state["calendars"] = None
        r = asyncio.run(I.sync(FakeClient(refuse=True)))
        check("Apple refusing the sign-in is reported as refused", r.get("refused") is True, r)
        st, _, said = D.check_icloud()
        check("...and diagnostics leads with it, saying what to do", st == "fault"
              and "app-specific password needs replacing" in said, (st, said))
        src = open(I.__file__, encoding="utf-8").read()
        blk = src[src.index("except PermissionError as e:"):][:900]
        check("...and the log says so (it said nothing for weeks)", "log.warning(" in blk)
    finally:
        I.connected = real_conn
    rep = D.report([("warn", "temperatures", "the processor is at 90 degrees"), ("ok", "x", "fine")])
    check("one problem reads as one sentence: no capital after the colon",
          rep == "One thing needs attention, sir: the processor is at 90 degrees. Everything else is normal.", rep)

    print("\n-- 'how am I doing' on demand --")
    con = sqlite3.connect(str(config.DB_PATH))
    con.execute("DELETE FROM health_daily")
    con.execute("DELETE FROM transcript")
    con.commit()
    con.close()
    r = asyncio.run(body._how_am_i())
    check("no watch data: says so, never 'you're fine'", r["spoken"] == "Nothing from your watch today yet, sir, "
                                                                         "so I can't compare.", r)
    body.record("sleep_hours", 7.0)
    r = asyncio.run(body._how_am_i())
    check("data but no week of history: says it needs a week", "need a week" in r["spoken"], r)

    from pathlib import Path as P
    root = P(__file__).resolve().parents[1]
    brief = (root / "briefing.py").read_text(encoding="utf-8")
    check("the morning brief has a Body section", 'out.append(("Body", mine))' in brief)
    main_src = (root / "main.py").read_text(encoding="utf-8")
    check("registered at boot", "body.register_all()" in main_src)

    config.DB_PATH = shared
    volatile._db = None
    asyncio.run(routing())
    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAILURES'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
