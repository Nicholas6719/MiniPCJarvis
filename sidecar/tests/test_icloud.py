"""His iCloud calendar and Reminders, pulled over CalDAV (2026-09-15).

Hermetic: the CalDAV client's one seam (`request`) is replaced with canned
multistatus answers shaped like iCloud's; no network, temp database.

Run: python tests/test_icloud.py
"""
import asyncio
import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("JARVIS_DB", os.path.join(tempfile.mkdtemp(), "icloud.db"))

ROOT = Path(__file__).resolve().parent.parent
fails = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail if not cond else ''}")
    if not cond:
        fails.append(name)


ICS_EVENTS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:1
DTSTART;TZID=America/New_York:20260916T150000
DTEND;TZID=America/New_York:20260916T160000
SUMMARY:Dentist\\, cleaning
LOCATION:Natick
BEGIN:VALARM
TRIGGER:-PT15M
SUMMARY:should not leak
END:VALARM
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART;VALUE=DATE:20260919
DTEND;VALUE=DATE:20260920
SUMMARY:Holiday
END:VEVENT
BEGIN:VEVENT
UID:3
DTSTART:20260916T140000Z
SUMMARY:Standup
  (folded onto a second line)
STATUS:CONFIRMED
END:VEVENT
BEGIN:VEVENT
UID:4
DTSTART:20260917T090000
SUMMARY:Cancelled thing
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR
"""

ICS_TODOS = """BEGIN:VCALENDAR
BEGIN:VTODO
UID:t1
SUMMARY:Buy filament
DUE;TZID=America/New_York:20260916T180000
PRIORITY:1
END:VTODO
BEGIN:VTODO
UID:t2
SUMMARY:Done already
COMPLETED:20260914T120000Z
STATUS:COMPLETED
END:VTODO
BEGIN:VTODO
UID:t3
SUMMARY:Read chapter 3
DESCRIPTION:for Thursday
END:VTODO
END:VCALENDAR
"""


import icloud as I  # noqa: E402


def ms(*rows: str) -> str:
    return '<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">' + "".join(rows) + "</d:multistatus>"


class Fake(I.Client):
    """Answers like iCloud does, and records what was asked."""
    def __init__(self, fail_auth=False):
        super().__init__("him@icloud.com", "xxxx-xxxx-xxxx-xxxx")
        self.calls = []
        self.fail_auth = fail_auth
        self.closed = False

    async def request(self, method, url, body="", depth="0"):
        self.calls.append((method, url))
        if self.fail_auth:
            return 401, ""
        if method == "PROPFIND" and url.endswith("icloud.com/"):
            return 207, ms('<d:response><d:href>/</d:href><d:propstat><d:prop><d:current-user-principal>'
                           '<d:href>/123456/principal/</d:href></d:current-user-principal></d:prop></d:propstat></d:response>')
        if method == "PROPFIND" and url.endswith("/principal/"):
            return 207, ms('<d:response><d:href>/123456/principal/</d:href><d:propstat><d:prop>'
                           '<c:calendar-home-set><d:href>https://p01-caldav.icloud.com/123456/calendars/</d:href>'
                           '</c:calendar-home-set></d:prop></d:propstat></d:response>')
        if method == "PROPFIND" and url.endswith("/calendars/"):
            return 207, ms(
                '<d:response><d:href>/123456/calendars/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>',
                '<d:response><d:href>/123456/calendars/home/</d:href><d:propstat><d:prop><d:displayname>Home</d:displayname>'
                '<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>'
                '<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set></d:prop></d:propstat></d:response>',
                '<d:response><d:href>/123456/calendars/tasks/</d:href><d:propstat><d:prop><d:displayname>Errands</d:displayname>'
                '<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>'
                '<c:supported-calendar-component-set><c:comp name="VTODO"/></c:supported-calendar-component-set></d:prop></d:propstat></d:response>',
                '<d:response><d:href>/123456/calendars/inbox/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/><c:schedule-inbox/></d:resourcetype></d:prop></d:propstat></d:response>')
        if method == "REPORT" and url.endswith("/home/"):
            esc = ICS_EVENTS.replace("&", "&amp;").replace("<", "&lt;")
            return 207, ms(f'<d:response><d:href>/123456/calendars/home/1.ics</d:href><d:propstat><d:prop><c:calendar-data>{esc}</c:calendar-data></d:prop></d:propstat></d:response>')
        if method == "REPORT" and url.endswith("/tasks/"):
            esc = ICS_TODOS.replace("&", "&amp;").replace("<", "&lt;")
            return 207, ms(f'<d:response><d:href>/123456/calendars/tasks/t.ics</d:href><d:propstat><d:prop><c:calendar-data>{esc}</c:calendar-data></d:prop></d:propstat></d:response>')
        return 404, ""

    async def close(self):
        self.closed = True


def main() -> int:
    from tools import phone as P

    print("\n-- the small iCalendar parser --")
    evs = I.components(ICS_EVENTS, "VEVENT")
    print("\n-- setup that holds his hand --")
    import icloud as IC
    check("email and dashed code, in either order",
          IC.parse_credentials("/icloud nick@gmail.com abcd-efgh-ijkl-mnop") == ("nick@gmail.com", "abcd-efgh-ijkl-mnop")
          and IC.parse_credentials("abcd efgh ijkl mnop nick@gmail.com") == ("nick@gmail.com", "abcd-efgh-ijkl-mnop"))
    check("a bare code, no dashes", IC.parse_credentials("ABCDEFGHIJKLMNOP") == (None, "abcd-efgh-ijkl-mnop"))
    check("just the email", IC.parse_credentials("nick@icloud.com") == ("nick@icloud.com", None))
    check("ordinary speech has neither", IC.parse_credentials("what time is it tomorrow in tokyo") == (None, None))
    check("a sentence of four-letter words is not a code",
          not IC.only_a_code("tell them that they have left") and not IC.only_a_code("tell them that they"))
    check("...and Apple's own two forms are", IC.only_a_code(" abcd-efgh-ijkl-mnop ") and IC.only_a_code("ABCDEFGHIJKLMNOP"))
    g = IC.guide_text(None)
    check("the guide names the two steps and where the code lives", "account.apple.com" in g and "App-Specific Passwords" in g and "Paste it here" in g)
    check("...and uses a known email when there is one", "nick@icloud.com" in IC.guide_text("nick@icloud.com"))

    class _Refusing(IC.Client):
        async def request(self, method, url, body="", depth="0"):
            return 401, ""

    class _Fine(IC.Client):
        async def request(self, method, url, body="", depth="0"):
            return 207, '<d:multistatus xmlns:d="DAV:"><d:response><d:propstat><d:prop><d:current-user-principal><d:href>/123/principal/</d:href></d:current-user-principal></d:prop></d:propstat></d:response></d:multistatus>'

    real = IC.Client
    IC.Client = _Refusing
    r = asyncio.run(IC.probe("nick@icloud.com", "abcd-efgh-ijkl-mnop"))
    check("a refused sign-in is reported, nothing stored", r.get("refused") and "refused" in r["error"], r)
    IC.Client = _Fine
    check("a good sign-in probes clean", asyncio.run(IC.probe("nick@icloud.com", "abcd-efgh-ijkl-mnop")) == {"ok": True})
    IC.Client = real
    tg = (ROOT / "remote_telegram.py").read_text(encoding="utf-8")
    check("the Telegram handler probes before it stores", tg.index("await _ic.probe(") < tg.index("_ic.save_credentials, pending") and "deleteMessage" in tg)
    check("...remembers a setup in progress and times it out", "_icloud_pending" in tg and "> 1800" in tg)

    # the conversation itself, driven: what he is asked, what is deleted, what is stored
    import remote_telegram as RT

    def talk(*messages):
        class Bot(RT.TelegramBridge):
            def __init__(self):
                self.sent, self.gone = [], []

            async def _send(self, text, silent=False, reply_markup=None):
                self.sent.append(text)
                return True

            async def _api(self, method, http_timeout=30, _token=None, **params):
                if method == "deleteMessage":
                    self.gone.append(params["message_id"])

        stored = []
        keep = (IC.probe, IC.save_credentials, IC.sync)

        async def probe(email, code):
            stored.append(("probed", email, code))
            return {"ok": True}

        async def sync(*a):
            return {"events": 0, "reminders": 0}
        IC.probe, IC.sync = probe, sync
        IC.save_credentials = lambda e, c: stored.append(("saved", e, c))
        bot = Bot()

        async def go():
            return [await bot._icloud_setup(m, {"message_id": k}, 1) for k, m in enumerate(messages)]
        try:
            took = asyncio.run(go())
        finally:
            IC.probe, IC.save_credentials, IC.sync = keep
        return bot, took, stored

    bot, took, stored = talk("abcd-efgh-ijkl-mnop", "nick@icloud.com")
    check("the code first, then the address he is asked for: connected, the code never asked for twice",
          took == [True, True] and ("saved", "nick@icloud.com", "abcd-efgh-ijkl-mnop") in stored
          and not any("paste the sixteen-letter code" in s for s in bot.sent) and bot.gone == [0], (bot.sent, stored))
    bot, took, stored = talk("nick@icloud.com abcd-efgh-ijkl-mnop")
    check("both in one message still connects", ("saved", "nick@icloud.com", "abcd-efgh-ijkl-mnop") in stored, bot.sent)
    bot, took, stored = talk("tell them that they have left")
    check("an ordinary sentence of four-letter words is left alone: not taken, not deleted",
          took == [False] and not bot.gone and not bot.sent, (took, bot.gone, bot.sent))

    check("four events, the alarm inside one of them not counted", len(evs) == 4, len(evs))
    d = I.event_dict(evs[0], "Home")
    check("a TZID time lands on his clock", d["start"] == "2026-09-16T15:00" and d["end"] == "2026-09-16T16:00", d)
    check("...with the escaped comma unescaped", d["title"] == "Dentist, cleaning", d["title"])
    check("...and the location", d["location"] == "Natick" and d["calendar"] == "Home")
    check("a DATE is an all-day event", I.event_dict(evs[1])["all_day"] is True and I.event_dict(evs[1])["start"] == "2026-09-19T00:00")
    z = I.event_dict(evs[2])
    check("a Z time is converted, and a folded line rejoined",
          z["title"] == "Standup (folded onto a second line)" and z["start"] != "2026-09-16T14:00", z)
    check("a cancelled event is not his day", I.event_dict(evs[3]) is None)
    tds = I.components(ICS_TODOS, "VTODO")
    got = [I.todo_dict(t, "Errands") for t in tds]
    check("a completed reminder is left out", [g["title"] for g in got if g] == ["Buy filament", "Read chapter 3"], got)
    check("...a due time lands on his clock with its priority", got[0]["due"] == "2026-09-16T18:00" and got[0]["priority"] == 1, got[0])
    check("...and one without a due date is fine", got[2]["due"] == "" and got[2]["notes"] == "for Thursday", got[2])

    print("\n-- the sync, end to end against a fake iCloud --")
    I._state["calendars"] = None
    fake = Fake()
    fixed = dt.datetime(2026, 9, 15, 9, 0)
    P._now = lambda: fixed
    res = asyncio.run(I.sync(client=fake))
    check("it discovers, lists, and queries only the calendars that hold each kind",
          res.get("ok") and res["calendars"] == 2 and
          [c for c in fake.calls if c[0] == "REPORT"] == [("REPORT", "https://p01-caldav.icloud.com/123456/calendars/home/"),
                                                          ("REPORT", "https://p01-caldav.icloud.com/123456/calendars/tasks/")],
          (res, fake.calls))
    check("three events survive (one cancelled)", res["events"] == 3, res)
    check("two reminders survive (one done)", res["reminders"] == 2, res)
    ag = asyncio.run(P.get_agenda("tomorrow"))
    check("...and the phone tools read them unchanged",
          [e["title"] for e in ag["events"]] == ["Standup (folded onto a second line)", "Dentist, cleaning"]
          or [e["title"] for e in ag["events"]] == ["Dentist, cleaning", "Standup (folded onto a second line)"], ag)
    rm = asyncio.run(P.get_phone_reminders("errands"))
    check("...reminders too, by list", [x["title"] for x in rm["reminders"]] == ["Buy filament", "Read chapter 3"], rm)
    check("the calendar list is remembered for the next sync", I._state["calendars"] is not None)
    check("a client handed in is not closed by the sync", fake.closed is False)

    print("\n-- what goes wrong is said plainly --")
    I._state["calendars"] = None
    bad = asyncio.run(I.sync(client=Fake(fail_auth=True)))
    check("a wrong password is named as such, with what to check", "Apple refused that sign-in" in str(bad.get("error", ""))
          and "app-specific" in str(bad.get("error", "")), bad)
    check("...and the calendar list is forgotten so the next try discovers again", I._state["calendars"] is None)
    real_load = I.load_credentials
    I.load_credentials = lambda: None
    try:
        none = asyncio.run(I.sync())
        check("no credentials: the sentence says how to connect", "/icloud" in str(none.get("error", "")), none)
    finally:
        I.load_credentials = real_load

    print("\n-- the wiring --")
    rt = (ROOT / "remote_telegram.py").read_text(encoding="utf-8")
    blk = rt[rt.index('async def _icloud_setup'):][:6000]      # the conversation lives in its own method now
    check("/icloud stores the credentials off the loop", "to_thread(_ic.save_credentials" in blk)
    check("...deletes his message from the chat", '"deleteMessage"' in blk and "message_id=mid" in blk)
    check("...syncs at once and reports the counts", "await _ic.sync()" in blk and "Connected to iCloud" in blk)
    check("...and /icloud off forgets them", "forget_credentials()" in blk)
    check("the password never reaches config.json", "CRED_PATH" in (ROOT / "icloud.py").read_text(encoding="utf-8")
          and "CryptProtectData" in (ROOT / "icloud.py").read_text(encoding="utf-8"))
    main_py = (ROOT / "main.py").read_text(encoding="utf-8")
    check("the loop is started with a held reference", "spawn(icloud.sync_loop())" in main_py)
    P.register_all()
    from tools.registry import Risk, registry
    t = registry.get("sync_icloud")
    check("the force-it tool is registered at SAFE", t is not None and t.risk is Risk.SAFE)
    from brain.skills import say_sync_phone
    check("the sync is spoken with its counts",
          say_sync_phone({}, {"ok": True, "events": 3, "reminders": 1}) == "Synced, sir: 3 events this week and 1 open reminder.")

    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAILURES'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
