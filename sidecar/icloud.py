"""His iCloud calendar and Reminders, pulled from the PC over CalDAV.

The Shortcuts route (tools/phone.py) asked him to build three automations on
the phone, and he could not: "I can't do it." (2026-09-15). This needs nothing
on the phone. Apple exposes both the calendar (VEVENT) and the Reminders app
(VTODO) at caldav.icloud.com to an Apple ID with an app-specific password, so
JARVIS asks every quarter of an hour and writes what he gets into the same two
documents the phone would have sent - `get_agenda`, `get_phone_reminders` and
the morning brief do not know the difference.

The password is an APP-SPECIFIC one (account.apple.com -> Sign-In and Security),
revocable on its own, and it is kept the way the bot token is: DPAPI-encrypted
on disk, never in config.json, never in the log. `/icloud <email> <password>`
on Telegram stores it and deletes his message from the chat.

No iCalendar library is bundled, so the parser here is small and deliberate:
the server EXPANDS recurrences for us (RFC 4791 `expand`), which leaves DTSTART
/ DTEND / DUE / SUMMARY / LOCATION / STATUS / PRIORITY with their TZID, VALUE
and Z variants. Everything is converted to his clock.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from config import APP_DIR, config

log = logging.getLogger("jarvis.icloud")

CRED_PATH = APP_DIR / "icloud.bin"
BASE = "https://caldav.icloud.com"
DAV = "{DAV:}"
CAL = "{urn:ietf:params:xml:ns:caldav}"
TIMEOUT = 25.0


# ------------------------------------------------------------ credentials
def save_credentials(email: str, password: str) -> None:
    import win32crypt
    blob = win32crypt.CryptProtectData(
        json.dumps({"email": email.strip(), "password": password.strip()}).encode(),
        "jarvis-icloud", None, None, None, 0)
    CRED_PATH.write_bytes(blob)
    try:
        _state["calendars"] = None          # a new account's calendars, fetched afresh
    except NameError:
        pass


def load_credentials() -> tuple[str, str] | None:
    try:
        if not CRED_PATH.exists():
            return None
        import win32crypt
        _, data = win32crypt.CryptUnprotectData(CRED_PATH.read_bytes(), None, None, None, 0)
        d = json.loads(data.decode())
        return str(d.get("email") or ""), str(d.get("password") or "")
    except Exception:
        log.exception("icloud credentials unreadable")
        return None


def forget_credentials() -> bool:
    try:
        if CRED_PATH.exists():
            CRED_PATH.unlink()
        return True
    except Exception:
        log.exception("could not remove the icloud credentials")
        return False


def connected() -> bool:
    return CRED_PATH.exists()


# --------------------------------------------------------- iCalendar, small
def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _unescape(s: str) -> str:
    return (s.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",")
             .replace("\\;", ";").replace("\\\\", "\\")).strip()


def _prop(line: str) -> tuple[str, dict, str] | None:
    """'DTSTART;TZID=America/New_York:20260916T150000' -> (name, params, value)."""
    if ":" not in line:
        return None
    head, _, value = line.partition(":")
    parts = head.split(";")
    name = parts[0].upper()
    params = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        params[k.upper()] = v.strip('"')
    return name, params, value


def components(text: str, kind: str) -> list[dict]:
    """Every VEVENT (or VTODO) in an iCalendar text, as {name: (params, value)}."""
    out: list[dict] = []
    cur: dict | None = None
    depth = 0
    for line in _unfold(text):
        if line.upper() == f"BEGIN:{kind}":
            cur, depth = {}, 1
            continue
        if cur is None:
            continue
        if line.upper().startswith("BEGIN:"):
            depth += 1                      # VALARM inside: skip its lines
            continue
        if line.upper().startswith("END:"):
            depth -= 1
            if depth == 0:
                out.append(cur)
                cur = None
            continue
        if depth != 1:
            continue
        p = _prop(line)
        if p:
            name, params, value = p
            cur.setdefault(name, (params, value))
    return out


def to_local(value: str, params: dict) -> tuple[dt.datetime | None, bool]:
    """(local naive datetime, all_day). Handles DATE, floating, TZID and Z."""
    v = value.strip()
    try:
        if params.get("VALUE", "").upper() == "DATE" or (len(v) == 8 and v.isdigit()):
            return dt.datetime.strptime(v, "%Y%m%d"), True
        if v.endswith("Z"):
            d = dt.datetime.strptime(v[:-1], "%Y%m%dT%H%M%S").replace(tzinfo=dt.timezone.utc)
            return d.astimezone().replace(tzinfo=None), False
        d = dt.datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
        tzid = params.get("TZID")
        if tzid:
            try:
                d = d.replace(tzinfo=ZoneInfo(tzid)).astimezone().replace(tzinfo=None)
            except Exception:
                pass                        # an unknown zone: treat as his clock
        return d, False
    except ValueError:
        return None, False


def _text(comp: dict, name: str) -> str:
    got = comp.get(name)
    return _unescape(got[1]) if got else ""


def event_dict(comp: dict, calendar: str = "") -> dict | None:
    """A VEVENT as the phone would have sent it (see tools/phone.py)."""
    st = comp.get("DTSTART")
    if not st:
        return None
    start, all_day = to_local(st[1], st[0])
    if start is None:
        return None
    end = None
    en = comp.get("DTEND")
    if en:
        end, _ = to_local(en[1], en[0])
    title = _text(comp, "SUMMARY") or "(untitled)"
    if _text(comp, "STATUS").upper() == "CANCELLED":
        return None
    return {"title": title, "start": start.isoformat(timespec="minutes"),
            "end": end.isoformat(timespec="minutes") if end else "",
            "location": _text(comp, "LOCATION"), "all_day": all_day, "calendar": calendar}


def todo_dict(comp: dict, list_name: str = "") -> dict | None:
    """A VTODO as the phone would have sent it. Completed ones are not his list."""
    if comp.get("COMPLETED") or _text(comp, "STATUS").upper() == "COMPLETED":
        return None
    title = _text(comp, "SUMMARY")
    if not title:
        return None
    due = ""
    d = comp.get("DUE")
    if d:
        when, all_day = to_local(d[1], d[0])
        if when:
            due = when.isoformat(timespec="minutes")
    pri = 0
    try:
        pri = int((comp.get("PRIORITY") or ({}, "0"))[1] or 0)
    except ValueError:
        pri = 0
    return {"title": title, "due": due, "list": list_name, "priority": max(0, min(9, pri)),
            "notes": _text(comp, "DESCRIPTION")[:200]}


# ----------------------------------------------------------------- CalDAV
def _ical_dt(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class Client:
    """The four CalDAV calls, over httpx with Basic auth. `request` is the one
    seam the tests replace."""

    def __init__(self, email: str, password: str) -> None:
        self.email, self.password = email, password
        self._http = None

    async def request(self, method: str, url: str, body: str = "", depth: str = "0") -> tuple[int, str]:
        import httpx
        if self._http is None:
            self._http = httpx.AsyncClient(auth=(self.email, self.password), timeout=TIMEOUT,
                                           follow_redirects=True,
                                           headers={"User-Agent": "JARVIS/1 (CalDAV)"})
        r = await self._http.request(method, url, content=body.encode("utf-8"),
                                     headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"})
        return r.status_code, r.text

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    @staticmethod
    def _abs(href: str, against: str) -> str:
        """A relative href is relative to the HOST THAT ANSWERED. iCloud puts the
        principal on caldav.icloud.com and the calendars on pNN-caldav.icloud.com,
        and every href after the move is relative to the new host."""
        return urljoin(against, href.strip())

    async def principal(self) -> str:
        code, xml = await self.request("PROPFIND", BASE + "/",
                                       '<?xml version="1.0"?><d:propfind xmlns:d="DAV:">'
                                       '<d:prop><d:current-user-principal/></d:prop></d:propfind>')
        if code == 401:
            raise PermissionError(
                "Apple refused that sign-in. Two things to check: the email must be the one you sign in "
                "to iCloud with, and the password must be a freshly generated app-specific one, typed "
                "with its dashes. Send /icloud again when you have them.")
        if code >= 400:
            raise RuntimeError(f"iCloud answered {code} to the principal lookup")
        href = ET.fromstring(xml).find(f".//{DAV}current-user-principal/{DAV}href")
        if href is None or not (href.text or "").strip():
            raise RuntimeError("iCloud did not say who you are")
        return self._abs(href.text.strip(), BASE + "/")

    async def home(self, principal: str) -> str:
        code, xml = await self.request("PROPFIND", principal,
                                       '<?xml version="1.0"?><d:propfind xmlns:d="DAV:" '
                                       'xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>'
                                       '<c:calendar-home-set/></d:prop></d:propfind>')
        if code >= 400:
            raise RuntimeError(f"iCloud answered {code} to the calendar-home lookup")
        href = ET.fromstring(xml).find(f".//{CAL}calendar-home-set/{DAV}href")
        if href is None:
            raise RuntimeError("iCloud did not say where your calendars are")
        return self._abs(href.text.strip(), principal)

    async def calendars(self, home: str) -> list[dict]:
        """[{url, name, kinds}] - kinds is {'VEVENT'} / {'VTODO'} / both."""
        code, xml = await self.request(
            "PROPFIND", home,
            '<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            '<d:prop><d:displayname/><d:resourcetype/><c:supported-calendar-component-set/>'
            '</d:prop></d:propfind>', depth="1")
        if code >= 400:
            raise RuntimeError(f"iCloud answered {code} to the calendar list")
        out = []
        for resp in ET.fromstring(xml).findall(f"{DAV}response"):
            href = resp.find(f"{DAV}href")
            rtype = resp.find(f".//{DAV}resourcetype")
            if href is None or rtype is None or rtype.find(f"{CAL}calendar") is None:
                continue
            name_el = resp.find(f".//{DAV}displayname")
            kinds = {c.get("name", "").upper()
                     for c in resp.findall(f".//{CAL}supported-calendar-component-set/{CAL}comp")}
            out.append({"url": self._abs(href.text.strip(), home),
                        "name": (name_el.text or "").strip() if name_el is not None else "",
                        "kinds": kinds or {"VEVENT"}})
        return out

    async def events(self, cal_url: str, start: dt.datetime, end: dt.datetime) -> str:
        s, e = _ical_dt(start), _ical_dt(end)
        body = (
            '<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            f'<d:prop><c:calendar-data><c:expand start="{s}" end="{e}"/></c:calendar-data></d:prop>'
            '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
            f'<c:time-range start="{s}" end="{e}"/></c:comp-filter></c:comp-filter></c:filter>'
            '</c:calendar-query>')
        code, xml = await self.request("REPORT", cal_url, body, depth="1")
        if code >= 400:
            raise RuntimeError(f"iCloud answered {code} to the events query")
        return _calendar_data(xml)

    async def raw_events(self, cal_url: str, start: dt.datetime, end: dt.datetime) -> list[tuple[str, str]]:
        """[(absolute href, calendar-data)] for the events in a window, NOT
        expanded - the hrefs are what a DELETE needs."""
        s, e = _ical_dt(start), _ical_dt(end)
        body = (
            '<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            '<d:prop><d:getetag/><c:calendar-data/></d:prop>'
            '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
            f'<c:time-range start="{s}" end="{e}"/></c:comp-filter></c:comp-filter></c:filter>'
            '</c:calendar-query>')
        code, xml = await self.request("REPORT", cal_url, body, depth="1")
        if code >= 400:
            raise RuntimeError(f"iCloud answered {code} to the events query")
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            return []
        out = []
        for resp in root.findall(f"{DAV}response"):
            href = resp.find(f"{DAV}href")
            data = resp.find(f".//{CAL}calendar-data")
            if href is not None and data is not None and (href.text or "").strip():
                out.append((self._abs(href.text.strip(), cal_url), data.text or ""))
        return out

    async def delete(self, href: str) -> bool:
        """Remove one event. Gone already (404) counts as done."""
        code, _ = await self.request("DELETE", href)
        return code in (200, 204, 404)

    async def todos(self, cal_url: str) -> str:
        body = (
            '<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            '<d:prop><c:calendar-data/></d:prop>'
            '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VTODO">'
            '<c:prop-filter name="COMPLETED"><c:is-not-defined/></c:prop-filter>'
            '</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')
        code, xml = await self.request("REPORT", cal_url, body, depth="1")
        if code >= 400:
            raise RuntimeError(f"iCloud answered {code} to the reminders query")
        return _calendar_data(xml)


def _calendar_data(xml: str) -> str:
    """Every calendar-data blob in a multistatus, joined."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return ""
    return "\n".join((el.text or "") for el in root.iter(f"{CAL}calendar-data"))


# -------------------------------------------------------------------- sync
_state = {"last_ok": 0.0, "last_error": "", "last_error_at": 0.0, "calendars": None,
          "events": 0, "reminders": 0, "refused_logged_at": 0.0, "health_events": 0}

# HIS WATCH, BY WAY OF HIS CALENDAR (E.V., 2026-12-03). The Telegram road for
# health data could never have worked: a Shortcut calling the Bot API's
# sendMessage posts AS THE BOT, and a bot is never handed its own messages by
# getUpdates. Adding a calendar event needs no confirmation on the phone and no
# token there at all, and this sync already reads his calendars - so a daily
# Shortcut writes the readings as JSON into the notes of an event in a calendar
# named "JARVIS Health". Those events are telemetry, never agenda.
HEALTH_CALENDAR = "jarvis health"
HEALTH_LOOKBACK_DAYS = 3
KEY_HEALTH_SEEN = "icloud:health_last_event"


def is_health_calendar(name: str) -> bool:
    return HEALTH_CALENDAR in (name or "").strip().lower()


def ingest_health_events(comps: list[dict]) -> int:
    """Each health event's notes into tools.health, oldest first, each once."""
    from tools import health
    import volatile
    seen = volatile.get(KEY_HEALTH_SEEN)
    last = float(((seen or {}).get("value") or {}).get("ts") or 0.0)
    got = []
    for comp in comps:
        st = comp.get("DTSTART")
        if not st:
            continue
        when, _ = to_local(st[1], st[0])
        if when is None:
            continue
        ts = when.timestamp()
        if ts <= last:
            continue
        got.append((ts, _text(comp, "DESCRIPTION")))
    n = 0
    for ts, notes in sorted(got):
        res = health.ingest_payload(notes.strip(), when=ts)
        if res.get("error"):
            log.warning("icloud: a JARVIS Health event could not be read: %s", res["error"])
        else:
            n += int(res.get("stored") or 0)
        last = max(last, ts)
    if got:
        volatile.put(KEY_HEALTH_SEEN, {"ts": last}, source="icloud")
        log.info("icloud: %d watch readings from %d JARVIS Health events", n, len(got))
    return n


# ------------------------------------------------- the Shortcut's feed (v2)
# apple/make_shortcut.py (2026-12-08): every time he opens Messages, the
# "JARVIS Health" Shortcut writes his readings into his DEFAULT calendar as
# events titled "JARVIS Health", dated 3,650 days in the past so they never
# show in a calendar view, a widget or on his watch. Every few minutes this
# finds them in whichever calendar they landed, hands the notes to
# tools.health, and DELETES them, so nothing piles up. Only events whose title
# is exactly "JARVIS Health" AND whose notes carry the JARVIS-HEALTH marker are
# ever touched - nothing of his can match both.
FEED_AGO_DAYS = 3650
FEED_TITLE = "jarvis health"
KEY_FEED_SEEN = "icloud:health_feed_seen"       # sent stamps already taken
KEY_FEED_TOLD = "icloud:health_feed_told"       # what he has been told is arriving
_feed_lock = asyncio.Lock()


def _feed_window(now: dt.datetime | None = None) -> tuple[dt.datetime, dt.datetime]:
    """The Shortcut dates its events now minus 3,650 days; ten days of slack
    back (JARVIS was off) and two forward (clocks, time zones)."""
    now = now or dt.datetime.now()
    anchor = now - dt.timedelta(days=FEED_AGO_DAYS)
    return anchor - dt.timedelta(days=10), anchor + dt.timedelta(days=2)


def _keep_last_note(part: str, notes: str) -> None:
    """The newest raw note of each kind, on his PC only, so a reading that does
    not come through can be traced to the phone or to this parser."""
    try:
        safe = re.sub(r"[^a-z_]", "", (part or "unknown").lower())[:24] or "unknown"
        (APP_DIR / f"health_last_{safe}.txt").write_text(notes[:65536], encoding="utf-8")
    except Exception:
        log.debug("could not keep the last health note", exc_info=True)


def _ingest_feed(found: list[tuple[str, str]]) -> dict:
    """The notes of the feed events, oldest first; each (sent, part) once.
    Runs in a thread (SQLite)."""
    from tools import health
    import volatile
    seen_doc = volatile.get(KEY_FEED_SEEN)
    seen = list(((seen_doc or {}).get("value") or {}).get("keys") or [])
    got = []
    for href, notes in found:
        parsed = health.parse_shortcut(notes)
        sent = parsed["sent"].timestamp() if parsed and parsed.get("sent") else 0.0
        got.append((sent, href, notes, parsed))
    report = {"stored": 0, "parts": {}, "metrics": {}, "unreadable": 0}
    for sent, href, notes, parsed in sorted(got, key=lambda x: x[0]):
        if parsed is None:
            report["unreadable"] += 1
            continue
        part = parsed.get("part") or "unknown"
        _keep_last_note(part, notes)
        key = f"{int(sent)}:{part}"
        if key in seen:
            continue
        res = health.ingest_shortcut(notes)
        seen.append(key)
        report["stored"] += int(res.get("stored") or 0)
        report["parts"][part] = report["parts"].get(part, 0) + 1
        report["metrics"].update(res.get("readings") or {})
    volatile.put(KEY_FEED_SEEN, {"keys": seen[-400:]}, source="icloud")
    report["check_in"] = ""
    if report["stored"]:
        try:
            import body
            report["check_in"] = body.after_readings()
        except Exception:
            log.debug("body: after-readings check failed", exc_info=True)
    return report


async def pull_health(client: "Client", cals: list[dict]) -> dict:
    """Find, read and delete the Shortcut's events. Never raises."""
    found: list[tuple[str, str]] = []
    start, end = _feed_window()
    async with _feed_lock:
        for cal in cals:
            if "VEVENT" not in cal.get("kinds", ()):
                continue
            try:
                rows = await client.raw_events(cal["url"], start, end)
            except Exception as e:
                log.debug("icloud: feed query failed for %s: %s", cal.get("name"), e)
                continue
            for href, ics in rows:
                for comp in components(ics, "VEVENT"):
                    if _text(comp, "SUMMARY").strip().lower() != FEED_TITLE:
                        continue
                    notes = _text(comp, "DESCRIPTION")
                    if "JARVIS-HEALTH" not in notes[:200]:
                        continue
                    found.append((href, notes))
                    break
        if not found:
            return {"found": 0}
        report = await asyncio.to_thread(_ingest_feed, found)
        deleted = 0
        for href, _ in found:
            try:
                deleted += 1 if await client.delete(href) else 0
            except Exception as e:
                log.warning("icloud: could not delete a JARVIS Health event: %s", e)
        report.update({"found": len(found), "deleted": deleted})
        _state["feed_last"] = time.time()
        if report.get("check_in"):
            try:
                from delivery import NOTABLE, delivery
                await delivery.deliver(report["check_in"], NOTABLE,
                                       key=f"body:{dt.date.today().isoformat()}", subject="body")
            except Exception:
                log.debug("icloud: could not queue the body check-in", exc_info=True)
        log.info("icloud: watch feed - %d events (%s), %d readings, %d deleted",
                 len(found), ",".join(f"{k}x{v}" for k, v in report["parts"].items()),
                 report["stored"], deleted)
        return report


_SPOKEN = {"heart_rate": ("heart rate", "{:.0f} bpm"), "resting_heart_rate": ("resting heart rate", "{:.0f}"),
           "steps": ("steps today", "{:,.0f}"), "active_energy": ("active calories", "{:,.0f}"),
           "hrv": ("heart rate variability", "{:.0f} ms"), "sleep_hours": ("last night's sleep", "{:.1f} hours"),
           "respiratory_rate": ("breathing", "{:.0f} a minute"), "blood_oxygen": ("blood oxygen", "{:.0f}%")}
_DAILY_PARTS = ("hrv", "sleep", "respiratory_rate", "blood_oxygen")


_METRIC_OF_PART = {"hrv": "hrv", "sleep": "sleep_hours", "respiratory_rate": "respiratory_rate",
                   "blood_oxygen": "blood_oxygen"}
DAILY_SETTLE_S = 15 * 60        # the once-a-day events can straddle two pulls; wait them out


def feed_message(report: dict, told: dict, now: float | None = None) -> tuple[str, dict]:
    """The one-time confirmations, so he knows on day one that it works: the
    first time the every-run readings arrive, and - once the first morning's
    events have had time to land - which once-a-day readings came through and
    which did NOT (a type name the phone does not know shows up here)."""
    now = time.time() if now is None else now
    told = dict(told)
    parts = set(report.get("parts") or {})
    metrics = dict(told.get("metrics") or {})
    metrics.update(report.get("metrics") or {})
    told["metrics"] = metrics

    def listing(names):
        return ", ".join(f"{_SPOKEN[n][0]} {_SPOKEN[n][1].format(metrics[n])}" for n in names if n in metrics)

    lines = []
    if "core" in parts and not told.get("core"):
        told["core"] = now
        cur = listing(["heart_rate", "resting_heart_rate", "steps", "active_energy"])
        lines.append("Your watch is connected, sir." + (f" Right now: {cur}." if cur else "") +
                     " I'll get fresh readings each time you open Messages.")
    if parts & set(_DAILY_PARTS) and not told.get("daily_first"):
        told["daily_first"] = now
    if told.get("daily_first") and not told.get("daily"):
        wanted = [_METRIC_OF_PART[p] for p in _DAILY_PARTS]
        complete = all(m in metrics for m in wanted)
        if complete or now - float(told["daily_first"]) >= DAILY_SETTLE_S:
            told["daily"] = now
            have = listing(wanted)
            missing = [_SPOKEN[m][0] for m in wanted if m not in metrics]
            msg = "Your once-a-day readings came through" + (f": {have}." if have else ".")
            if missing:
                msg += (" Not coming through yet: " + ", ".join(missing) + ". Sleep and breathing need "
                        "the watch on overnight. If one stays missing for a few days, tell Claude which.")
            lines.append(msg)
    return "\n\n".join(lines), told


async def _tell_when_arriving(report: dict) -> None:
    import volatile
    told_doc = volatile.get(KEY_FEED_TOLD)
    told = dict(((told_doc or {}).get("value") or {}))
    if told.get("core") and told.get("daily"):
        return                                         # both said, ever after: silent
    text, new = feed_message(report, told)
    if text:
        from remote_telegram import telegram
        await telegram.send_proactive(text, tier="brief")   # raises -> not marked told, said next time
    if new != told:
        volatile.put(KEY_FEED_TOLD, new, source="icloud")


async def health_loop() -> None:
    """The feed, every few minutes while iCloud is connected - so a reading
    taken when he opens Messages is with JARVIS within about five minutes."""
    await asyncio.sleep(90)
    while True:
        minutes = float(config.get("phone", "icloud_health_minutes", default=5))
        try:
            if connected():
                creds = load_credentials()
                if creds:
                    client = Client(*creds)
                    try:
                        cals = _state.get("calendars")
                        if not cals:
                            principal = await client.principal()
                            cals = await client.calendars(await client.home(principal))
                            _state["calendars"], _state["calendars_at"] = cals, time.time()
                        report = await pull_health(client, cals)
                        await _tell_when_arriving(report)
                    except PermissionError:
                        pass                         # sync() says so, once every six hours
                    except Exception as e:
                        log.debug("icloud: watch feed pull failed: %s", e)
                    finally:
                        await client.close()
        except Exception:
            log.exception("icloud health loop")
        await asyncio.sleep(max(60.0, minutes * 60))


def _window_days() -> int:
    return int(config.get("phone", "icloud_days_ahead", default=7))


async def sync(client: Client | None = None) -> dict:
    """Pull the week's events and the open reminders into the phone documents.
    Never raises; the loop and the tool both read the dict."""
    from tools import phone
    import volatile

    creds = load_credentials()
    own = False
    if client is None:
        if not creds:
            return {"error": "iCloud is not connected. Send /icloud <email> <app-specific password> on Telegram.",
                    "connected": False}
        client = Client(*creds)
        own = True                      # made here, closed here; one handed in is the caller's
    try:
        # THE LIST OF CALENDARS GOES STALE. It was fetched once and kept until
        # an error, so a calendar he created later was never seen until a
        # restart. Fetched again hourly. (The v2 feed needs no calendar of its
        # own - it uses his default one - so there is nothing to wait for.)
        cached = _state["calendars"]
        if cached is None or time.time() - float(_state.get("calendars_at") or 0.0) > 3600:
            principal = await client.principal()
            home = await client.home(principal)
            _state["calendars"] = await client.calendars(home)
            _state["calendars_at"] = time.time()
        cals = _state["calendars"]
        now = dt.datetime.now()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + dt.timedelta(days=_window_days() + 1)
        events: list[dict] = []
        todos: list[dict] = []
        for cal in cals:
            if "VEVENT" in cal["kinds"] and is_health_calendar(cal["name"]):
                comps = components(await client.events(
                    cal["url"], start - dt.timedelta(days=HEALTH_LOOKBACK_DAYS), now), "VEVENT")
                _state["health_events"] = len(comps)
                await asyncio.to_thread(ingest_health_events, comps)    # SQLite, off the loop
                continue                    # telemetry, never agenda
            if "VEVENT" in cal["kinds"]:
                for comp in components(await client.events(cal["url"], start, end), "VEVENT"):
                    ev = event_dict(comp, cal["name"])
                    if ev:
                        events.append(ev)
            if "VTODO" in cal["kinds"]:
                for comp in components(await client.todos(cal["url"]), "VTODO"):
                    td = todo_dict(comp, cal["name"])
                    if td:
                        todos.append(td)
        # de-duplicate what the expand can hand back twice (a master and its
        # instance on the same day), then the same shape the phone sends
        seen = set()
        uniq = []
        for ev in sorted(events, key=lambda x: x["start"]):
            k = (ev["title"], ev["start"])
            if k not in seen:
                seen.add(k)
                uniq.append(ev)
        todos.sort(key=lambda x: (x["due"] == "", x["due"], -x["priority"]))
        volatile.put(phone.KEY_CAL, {"events": uniq[:phone.MAX_EVENTS], "count": len(uniq)}, source="icloud")
        volatile.put(phone.KEY_REM, {"items": todos[:phone.MAX_REMINDERS], "count": len(todos)}, source="icloud")
        _state.update({"last_ok": time.time(), "last_error": "", "events": len(uniq), "reminders": len(todos)})
        log.info("icloud: %d events in the next %d days, %d open reminders, from %d calendars",
                 len(uniq), _window_days(), len(todos), len(cals))
        return {"ok": True, "events": len(uniq), "reminders": len(todos), "calendars": len(cals)}
    except PermissionError as e:
        # QUIET IS NOT SILENT. This branch logged nothing, so from some day in
        # November every sync was refused and the log never said so: his
        # calendar and Reminders simply stopped arriving (found 2026-12-03).
        if time.time() - float(_state.get("refused_logged_at") or 0.0) > 6 * 3600:
            _state["refused_logged_at"] = time.time()
            log.warning("icloud: Apple refused the sign-in (401) - the app-specific password needs "
                        "replacing; his calendar, Reminders and watch readings are not arriving")
        _state.update({"last_error": str(e), "last_error_at": time.time(), "calendars": None})
        return {"error": str(e), "connected": True, "refused": True}
    except Exception as e:
        _state.update({"last_error": f"{type(e).__name__}: {e}", "last_error_at": time.time(),
                       "calendars": None})
        log.warning("icloud sync failed: %s", e)
        return {"error": f"I couldn't reach iCloud: {e}", "connected": True}
    finally:
        if own:
            await client.close()


async def sync_loop() -> None:
    """Every quarter of an hour, while credentials exist. Quiet when they do not."""
    await asyncio.sleep(45)                 # after the boot, not during it
    while True:
        minutes = float(config.get("phone", "icloud_sync_minutes", default=15))
        try:
            if connected():
                await sync()
        except Exception:
            log.exception("icloud sync loop")
        await asyncio.sleep(max(60.0, minutes * 60))


# ---------------------------------------------------------------- setup
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CODE = re.compile(r"\b([a-z]{4})[\s-]?([a-z]{4})[\s-]?([a-z]{4})[\s-]?([a-z]{4})\b", re.I)


def parse_credentials(text: str) -> tuple[str | None, str | None]:
    """(email, app-specific code) found anywhere in what he typed. The code
    is Apple's four groups of four letters, accepted with dashes, spaces or
    nothing between them, and returned in Apple's dashed form."""
    t = (text or "").strip()
    t = re.sub(r"^/icloud\b", " ", t, flags=re.I)
    email = None
    m = _EMAIL.search(t)
    if m:
        email = m.group(0).lower()
        t = t.replace(m.group(0), " ")
    code = None
    m = _CODE.search(t)
    if m:
        groups = [g.lower() for g in m.groups()]
        if all(g.isalpha() for g in groups):
            code = "-".join(groups)
    return email, code


def only_a_code(text: str) -> bool:
    """True when the whole message is one code as Apple writes it: dashed, or the
    sixteen letters run together. Four spaced words may be a sentence of his, and
    outside a setup a sentence must never be taken for a code and deleted."""
    return bool(re.fullmatch(r"[a-z]{4}-[a-z]{4}-[a-z]{4}-[a-z]{4}|[a-z]{16}", (text or "").strip(), re.I))


def guide_text(known_email: str | None) -> str:
    """The two steps, in his hand."""
    who = (f"I'll use {known_email} as your Apple ID; if that's wrong, send the right email with the code."
           if known_email else
           "Send the code with the email you sign in to iCloud with, like: you@icloud.com abcd-efgh-ijkl-mnop.")
    return ("Let's connect your calendar and reminders, sir. Two steps.\n\n"
            "1. On your phone open account.apple.com, sign in, then Sign-In and Security, "
            "App-Specific Passwords, the plus sign. Name it JARVIS and copy the sixteen-letter code.\n\n"
            f"2. Paste it here as your next message. {who}\n\n"
            "I delete any message with a code in it the moment I've read it, and I check the "
            "sign-in before I keep anything.")


async def probe(email: str, password: str) -> dict:
    """Try the sign-in without storing anything. {'ok': True} or {'error': why}."""
    c = Client(email, password)
    try:
        await c.principal()
        return {"ok": True}
    except PermissionError as e:
        return {"error": str(e), "refused": True}
    except Exception as e:
        return {"error": f"I couldn't reach iCloud: {e}"}
    finally:
        try:
            await c.close()
        except Exception:
            pass


def refused_text() -> str:
    return ("Apple refused that sign-in, sir. Two things it is nearly always: the code was your normal "
            "password rather than a NEW app-specific one (make another on account.apple.com and send "
            "it), or the email isn't the one you sign in to iCloud with (send the right email with the "
            "code). Send /icloud off if you'd rather stop.")


def status() -> dict:
    return {"connected": connected(), "last_ok": _state["last_ok"], "last_error": _state["last_error"],
            "last_error_at": _state["last_error_at"], "events": _state["events"],
            "reminders": _state["reminders"], "health_events": _state.get("health_events", 0)}
