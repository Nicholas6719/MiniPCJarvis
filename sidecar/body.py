"""His body, against his own normal: the morning check-in from his watch.

E.V. notices Peter's body before he does (Spider-Man: Brand New Day). His
version, approved 2026-12-03. He wears his Apple Watch every day; a daily
Shortcut puts the readings in a "JARVIS Health" calendar event, the CalDAV
sync hands them to `tools.health`, and every reading also lands here, one
value per metric per day.

What it does with them is deliberately narrow:

  * Compare today with HIS OWN last 30 days (the median, not an average a
    single bad night can drag), and only once there are 7 days to compare
    against. Population norms are not his normal.
  * Say only what is clearly off: heart rate variability well under his usual,
    resting heart rate well over it, a short night, a raised breathing rate,
    low blood oxygen. Each threshold is a plain rule a person could check.
  * Late nights, from his own words: nights he was talking to me after 1 AM.
  * Then ASK. "Here's what I noticed - what's going on?" Never a diagnosis,
    never a number dressed up as a verdict, and nothing at all on a normal day.

Nothing here raises, and every database touch is closed and rolled back on
failure (bookkeeping must never kill a turn).
"""
from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import statistics
import time

log = logging.getLogger("jarvis.body")

_SCHEMA = ("CREATE TABLE IF NOT EXISTS health_daily (day TEXT NOT NULL, metric TEXT NOT NULL, "
           "value REAL NOT NULL, ts REAL NOT NULL, PRIMARY KEY (day, metric))")
BASELINE_DAYS = 30
MIN_DAYS = 7
LATE_HOUR = 1           # talking to me between 1 and 5 AM is a late night
LATE_NIGHTS = 3         # ...on this many of the last seven


def _connect() -> sqlite3.Connection:
    from config import DB_PATH
    con = sqlite3.connect(str(DB_PATH), timeout=5)
    con.execute(_SCHEMA)
    return con


def _day(ts: float) -> str:
    return dt.date.fromtimestamp(ts).isoformat()


def record(metric: str, value: float, ts: float | None = None) -> None:
    """Today's value for one metric (the latest reading of the day wins)."""
    ts = time.time() if ts is None else float(ts)
    con = None
    try:
        con = _connect()
        con.execute("INSERT INTO health_daily (day, metric, value, ts) VALUES (?,?,?,?) "
                    "ON CONFLICT(day, metric) DO UPDATE SET value=excluded.value, ts=excluded.ts "
                    "WHERE excluded.ts >= health_daily.ts", (_day(ts), metric, float(value), ts))
        con.commit()
    except Exception:
        log.warning("could not keep a health reading", exc_info=True)
        try:
            if con is not None:
                con.rollback()
        except Exception:
            pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _rows(metric: str, since_day: str, before_day: str) -> list[float]:
    con = None
    try:
        con = _connect()
        return [r[0] for r in con.execute(
            "SELECT value FROM health_daily WHERE metric=? AND day>=? AND day<?",
            (metric, since_day, before_day)).fetchall()]
    except Exception:
        log.warning("could not read health history", exc_info=True)
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def today_value(metric: str, day: str) -> float | None:
    con = None
    try:
        con = _connect()
        r = con.execute("SELECT value FROM health_daily WHERE metric=? AND day=?", (metric, day)).fetchone()
        return float(r[0]) if r else None
    except Exception:
        return None
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def latest(metric: str) -> tuple[str, float, float] | None:
    """(day, value, when) of the newest day kept for one metric, or None."""
    con = None
    try:
        con = _connect()
        r = con.execute("SELECT day, value, ts FROM health_daily WHERE metric=? ORDER BY day DESC LIMIT 1",
                        (metric,)).fetchone()
        return (str(r[0]), float(r[1]), float(r[2])) if r else None
    except Exception:
        log.debug("could not read the latest health value", exc_info=True)
        return None
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def baseline(metric: str, day: str) -> float | None:
    """The median of the 30 days BEFORE `day`, or None under 7 days of data."""
    d = dt.date.fromisoformat(day)
    vals = _rows(metric, (d - dt.timedelta(days=BASELINE_DAYS)).isoformat(), day)
    return statistics.median(vals) if len(vals) >= MIN_DAYS else None


def _n(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".") if abs(x - round(x)) > 0.05 else str(int(round(x)))


def noticed(day: str | None = None) -> list[str]:
    """Plain phrases for what is clearly off today against his own normal."""
    day = day or dt.date.today().isoformat()
    out: list[str] = []

    def pair(metric):
        return today_value(metric, day), baseline(metric, day)

    v, b = pair("sleep_hours")
    if v is not None and (v < 5.0 or (b is not None and v <= b - 1.5)):
        out.append(f"you slept about {_n(v)} hours" + (f", against your usual {_n(b)}" if b else ""))
    v, b = pair("resting_heart_rate")
    if v is not None and b is not None and v >= b + 5:
        out.append(f"your resting heart rate is {_n(v)}, about {_n(v - b)} above your normal")
    v, b = pair("hrv")
    if v is not None and b is not None and v <= b * 0.75:
        out.append(f"your heart rate variability is {_n(v)}, well under your usual {_n(b)}")
    v, b = pair("respiratory_rate")
    if v is not None and b is not None and v >= b + 2:
        out.append(f"you're breathing about {_n(v)} times a minute while resting, more than your usual {_n(b)}")
    v, b = pair("blood_oxygen")
    if v is not None and (v < 93 or (b is not None and v <= b - 3)):
        out.append(f"your blood oxygen read {_n(v)} percent")
    return out


def late_nights(now: float | None = None) -> int:
    """Of the last seven nights, how many he was talking to me between 1 and 5 AM."""
    now = time.time() if now is None else now
    con = None
    try:
        con = _connect()
        rows = con.execute("SELECT ts FROM transcript WHERE role='user' AND ts>?",
                           (now - 7 * 86400,)).fetchall()
    except Exception:
        return 0
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    nights = set()
    for (ts,) in rows:
        t = dt.datetime.fromtimestamp(ts)
        if LATE_HOUR <= t.hour < 5:
            nights.add(t.date())
    return len(nights)


def _join(bits: list[str]) -> str:
    return bits[0] if len(bits) == 1 else ", ".join(bits[:-1]) + " and " + bits[-1]


def check_in(day: str | None = None, now: float | None = None) -> str:
    """The sentence, or "" on a normal day. Gentle, specific, and a question."""
    bits = noticed(day)
    late = late_nights(now)
    if late >= LATE_NIGHTS:
        bits.append(f"you've been up past one on {late} of the last seven nights")
    if not bits:
        return ""
    s = "Here's what I noticed, sir: " + _join(bits) + ". "
    if len(bits) >= 2:
        return s + "Anything going on? If it's been a rough stretch, a call to someone you trust might help."
    return s + "Anything going on?"


KEY_TOLD = "body:told_day"      # the day the check-in was said, by the brief or after it


def _told_today() -> bool:
    try:
        import volatile
        got = volatile.get(KEY_TOLD)
        return bool(got and (got.get("value") or {}).get("day") == dt.date.today().isoformat())
    except Exception:
        return False


def _mark_told() -> None:
    try:
        import volatile
        volatile.put(KEY_TOLD, {"day": dt.date.today().isoformat()}, source="body")
    except Exception:
        log.debug("body: could not mark the check-in told", exc_info=True)


def lines() -> list[tuple[str, str]]:
    """For the morning brief: one (spoken, written) line, or nothing."""
    try:
        said = check_in()
    except Exception:
        log.debug("body check-in failed", exc_info=True)
        return []
    if said:
        _mark_told()
    return [(said, said)] if said else []


FIRST_BRIEF_DONE = (7, 55)      # the 07:30 brief plus its grace


def after_readings(now: float | None = None) -> str:
    """Readings now arrive whenever he opens Messages, so on many days they
    land AFTER the 07:30 brief has gone out without them. Then the check-in
    is owed once that day - only when something is clearly off - and the
    caller sends it as a NOTABLE (held for the next brief, never an
    interruption). Synchronous (SQLite); returns the sentence, or ""."""
    now = time.time() if now is None else now
    t = dt.datetime.fromtimestamp(now)
    if (t.hour, t.minute) < FIRST_BRIEF_DONE or _told_today():
        return ""
    said = check_in()
    if said:
        _mark_told()
    return said


async def _how_am_i(_: str = "") -> dict:
    """'How am I doing' on demand: the same comparison, plus an honest 'nothing
    from your watch' when there is nothing to compare. A dozen small SQLite
    reads, so it runs off the event loop."""
    import asyncio
    return await asyncio.to_thread(_how_am_i_sync)


def _how_am_i_sync() -> dict:
    try:
        said = check_in()
        if said:
            return {"spoken": said}
        day = dt.date.today().isoformat()
        have = [m for m in ("sleep_hours", "resting_heart_rate", "hrv", "respiratory_rate", "blood_oxygen")
                if today_value(m, day) is not None]
        if not have:
            return {"spoken": "Nothing from your watch today yet, sir, so I can't compare."}
        if baseline(have[0], day) is None:
            return {"spoken": "Your watch readings are in, but I need a week of them before I know your normal, sir."}
        return {"spoken": "Everything from your watch is in your normal range today, sir."}
    except Exception:
        log.exception("how am I doing failed")
        return {"error": "I couldn't read your watch history just now, sir."}


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="_how_am_i",
        description="(internal) compare today's watch readings with his own 30-day normal.",
        parameters={"type": "object", "properties": {}, "required": []},
        risk=Risk.SAFE, handler=_how_am_i, timeout=10))
