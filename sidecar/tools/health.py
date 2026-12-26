"""Apple Watch / HealthKit metrics, pushed from his phone.

iOS Shortcuts calls the Telegram Bot API directly into the already-paired chat,
as a message or a small JSON document. It rides the existing poller: no new
listening endpoint, no second entry point, the same allowed-chat check as
everything else inbound. Accepted trust boundary — the data transits Telegram in
flight exactly as remote control already does, which is not a regression to
relitigate.

THIS PARSES UNTRUSTED EXTERNAL JSON, so it is written like it. Size-capped before
parsing, never evaluated, every value type-checked, unknown keys ignored rather
than stored, and nothing in here raises into the poller — the poller carries
reminders, alerts and remote turns, and a malformed health payload must never be
able to take that down. A bad payload gets a plain sentence.

Readings expire. "Your heart rate is 58" from this morning is not his heart rate,
so every answer carries the age and a stale reading is labelled stale.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time

import volatile
from config import config
from tools.registry import Risk, Tool, registry

log = logging.getLogger("jarvis.tools.health")

KEY_PREFIX = "health:"

# What we accept, and how it is said aloud. Anything not on this list is ignored
# rather than stored: an allow-list, because the sender is outside this program.
METRICS: dict[str, tuple[str, str, float, float]] = {
    # key: (spoken name, unit, sane min, sane max)
    "heart_rate":        ("heart rate", "bpm", 20, 240),
    "resting_heart_rate": ("resting heart rate", "bpm", 25, 150),
    "hrv":               ("heart rate variability", "ms", 1, 400),
    "steps":             ("steps", "", 0, 200_000),
    "active_energy":     ("active energy", "calories", 0, 20_000),
    "exercise_minutes":  ("exercise", "minutes", 0, 1440),
    "stand_hours":       ("stand hours", "hours", 0, 24),
    "sleep_hours":       ("sleep", "hours", 0, 24),
    "blood_oxygen":      ("blood oxygen", "%", 50, 100),
    "respiratory_rate":  ("respiratory rate", "breaths a minute", 4, 60),
    "body_weight":       ("weight", "lb", 30, 800),
    "vo2_max":           ("VO2 max", "", 5, 100),
}

_ALIASES = {
    "heartrate": "heart_rate", "hr": "heart_rate", "bpm": "heart_rate",
    "restingheartrate": "resting_heart_rate", "resting_hr": "resting_heart_rate",
    "heart_rate_variability": "hrv", "step_count": "steps",
    "activeenergy": "active_energy", "active_calories": "active_energy",
    "exercise": "exercise_minutes", "sleep": "sleep_hours",
    "spo2": "blood_oxygen", "oxygen_saturation": "blood_oxygen",
    "weight": "body_weight", "respiration_rate": "respiratory_rate",
}


def _max_bytes() -> int:
    return int(config.get("health", "max_payload_bytes", default=65536))


def _window() -> float:
    return float(config.get("health", "stale_after_minutes", default=180))


def looks_like_payload(text: str) -> bool:
    """Cheap enough to run on every inbound message, strict enough not to hijack
    one. A sentence he actually said must never be swallowed as telemetry."""
    t = (text or "").lstrip()
    if not t.startswith("{") or len(t) > _max_bytes():
        return False
    try:
        obj = json.loads(t)
    except Exception:
        return False
    if not isinstance(obj, dict):
        return False
    if str(obj.get("type", "")).lower() in ("health", "healthkit"):
        return True
    return any(_canon(k) in METRICS for k in obj)


def _canon(key: str) -> str:
    k = str(key).strip().lower().replace(" ", "_").replace("-", "_")
    return _ALIASES.get(k, k)


import re as _re

# A Shortcut's Text action leaves a variable with no sample that day EMPTY, so
# '"hrv":,' arrives and json.loads throws the whole morning away. An empty value
# is a missing reading, not a broken document.
_EMPTY_VALUE = _re.compile(r'(:\s*)(?=[,}])')
_LEADING_NUMBER = _re.compile(r"^\s*(-?\d+(?:[.,]\d+)?)")


def _loads_lenient(raw: str):
    try:
        return json.loads(raw)
    except ValueError:
        return json.loads(_EMPTY_VALUE.sub(r"\1null", raw))


def _number(value) -> float:
    """58, "58", "58 count/min", "97%", "7,5": the number a person would read.
    Raises ValueError/TypeError for anything else (None included)."""
    if isinstance(value, str):
        m = _LEADING_NUMBER.match(value)
        if not m:
            raise ValueError(value)
        return float(m.group(1).replace(",", "."))
    if isinstance(value, bool):
        raise TypeError(value)
    return float(value)


def _normalise(name: str, num: float) -> float:
    """What a Shortcut actually hands over, in the units this file stores.
    Shortcuts gives blood oxygen as a FRACTION (0.97) and durations in seconds
    unless told otherwise; both would otherwise be thrown away as out of range."""
    if name == "blood_oxygen" and 0 < num <= 1.0:
        return num * 100.0
    if name == "sleep_hours":
        if 24 < num <= 1440:
            return num / 60.0           # minutes
        if 1440 < num <= 86400:
            return num / 3600.0         # seconds
    return num


def _store(name: str, num: float, when: float | None, source: str = "telegram") -> bool:
    """One validated reading into the 'now' store and the daily record. True if
    it was in range. `when` is when it was TAKEN (None = now)."""
    spec = METRICS.get(name)
    if not spec or num != num or num in (float("inf"), float("-inf")):
        return False
    _spoken, unit, lo, hi = spec
    num = _normalise(name, num)
    if not (lo <= num <= hi):
        log.warning("health: %s=%s outside %s-%s, ignored", name, num, lo, hi)
        return False
    # A reading more than six hours old is history, not "what my watch says
    # now": it goes to the daily record only.
    if when is None or time.time() - float(when) <= 6 * 3600:
        volatile.put(KEY_PREFIX + name, {"value": num, "unit": unit}, source=source, ts=when)
    try:
        import body
        body.record(name, num, when)
    except Exception:
        log.debug("health: could not keep the daily value", exc_info=True)
    return True


# ------------------------------------------------- the JARVIS Health Shortcut
# apple/make_shortcut.py writes these, as the notes of calendar events titled
# "JARVIS Health", every time he opens Messages (2026-12-08). Plain lines:
#
#   JARVIS-HEALTH 2
#   sent=2026-12-08T09:14:02
#   part=core
#   #heart_rate
#   2026-12-08T09:11:40;71          heart rate: ONE line, the newest sample
#   #resting_heart_rate
#   2026-12-07T00:00:00;58          the rest: one line per daily bucket, oldest first;
#   2026-12-08T00:00:00;0           Fill Missing makes an empty bucket a 0
#   #sleep
#   2026-12-07T23:41:10;2026-12-08T00:12:40;Core     start;end;stage per sample
#   end
#
# Written by a phone, read here, so it is parsed as untrusted text: size-capped,
# every number range-checked by _store, unknown sections ignored.
SHORTCUT_MARKER = "JARVIS-HEALTH"
_DT_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%b %d, %Y at %I:%M %p",
               "%b %d, %Y at %I:%M:%S %p", "%B %d, %Y at %I:%M %p", "%m/%d/%y, %I:%M %p")
_THOUSANDS = _re.compile(r"(?<=\d)[,  '](?=\d{3}\b)")
_SECTION_METRIC = {"heart_rate": "heart_rate", "resting_heart_rate": "resting_heart_rate",
                   "hrv": "hrv", "respiratory_rate": "respiratory_rate", "blood_oxygen": "blood_oxygen",
                   "steps": "steps", "active_energy": "active_energy"}
_DAILY = {"resting_heart_rate", "hrv", "respiratory_rate", "blood_oxygen"}
_TODAY_TOTAL = {"steps", "active_energy"}
SLEEP_GAP_S = 3 * 3600          # a gap this long ends one night's session
SLEEP_RECENT_S = 20 * 3600      # a session that ended longer ago than this is not "last night"


def _parse_dt(text: str):
    import datetime as dt
    t = (text or "").strip().replace(" ", " ").replace(" ", " ")
    if not t:
        return None
    for fmt in _DT_FORMATS:
        try:
            return dt.datetime.strptime(t, fmt)
        except ValueError:
            continue
    try:
        return dt.datetime.fromisoformat(t)
    except ValueError:
        return None


def _value(text: str) -> float | None:
    """'71.4', '8,432', '0.97', '72 count/min', '7,5' (a decimal comma) -> float."""
    t = _THOUSANDS.sub("", (text or "").strip())
    try:
        return _number(t)
    except (TypeError, ValueError):
        return None


def parse_shortcut(notes: str) -> dict | None:
    """{'sent': datetime, 'part': str, 'sections': {name: [[field, ...], ...]}}
    or None when this is not a JARVIS Health note."""
    if not isinstance(notes, str) or len(notes) > _max_bytes():
        return None
    text = notes.replace("\r\n", "\n").replace("\r", "\n")
    if SHORTCUT_MARKER not in text[:200]:
        return None
    sent, part, sections, cur = None, "", {}, None
    for raw in text.split("\n")[:4000]:
        line = raw.strip()
        if not line or line == "end" or line.startswith(SHORTCUT_MARKER):
            continue
        if line.startswith("sent="):
            sent = _parse_dt(line[5:])
        elif line.startswith("part="):
            part = line[5:].strip()[:32]
        elif line.startswith("#"):
            cur = line[1:].strip().lower()[:40]
            sections.setdefault(cur, [])
        elif cur is not None:
            sections[cur].append([f.strip() for f in line.split(";")][:4])
    return {"sent": sent, "part": part, "sections": sections}


def _buckets(rows: list) -> list:
    """[(datetime, value)] from "<start>;<value>" rows, unreadable rows dropped."""
    out = []
    for row in rows:
        if len(row) < 2:
            continue
        when, val = _parse_dt(row[0]), _value(row[1])
        if when is not None and val is not None:
            out.append((when, val))
    return sorted(out, key=lambda x: x[0])


def last_night(rows: list, now) -> tuple[float, object] | None:
    """(hours asleep, when it ended) for the latest night, from raw sleep
    samples, or None. Asleep = every stage but In Bed and Awake. Overlapping
    samples (the watch and the phone both writing) are merged, never added."""
    import datetime as dt
    spans = []
    for row in rows:
        if len(row) < 3:
            continue
        a, b, stage = _parse_dt(row[0]), _parse_dt(row[1]), row[2].lower()
        if a is None or b is None or b <= a or "bed" in stage or "awake" in stage:
            continue
        spans.append((a, min(b, now)))
    if not spans:
        return None
    spans.sort()
    merged = [list(spans[0])]
    for a, b in spans[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    # the latest session: walk back from the end while the gaps stay short
    session = [merged[-1]]
    for a, b in reversed(merged[:-1]):
        if (session[0][0] - b).total_seconds() > SLEEP_GAP_S:
            break
        session.insert(0, [a, b])
    ended = session[-1][1]
    if (now - ended).total_seconds() > SLEEP_RECENT_S:
        return None
    hours = sum((b - a).total_seconds() for a, b in session) / 3600.0
    return (round(hours, 2), ended) if hours >= 0.5 else None


def readings_from(parsed: dict, now=None) -> list[tuple[str, float, float]]:
    """[(metric, value, taken_at_epoch)] from one parsed note."""
    import datetime as dt
    now = now or dt.datetime.now()
    sent = parsed.get("sent") or now
    if sent > now + dt.timedelta(minutes=5):
        sent = now
    out = []
    for name, rows in (parsed.get("sections") or {}).items():
        if name == "sleep":
            got = last_night(rows, sent)
            if got:
                out.append(("sleep_hours", got[0], got[1].timestamp()))
            continue
        metric = _SECTION_METRIC.get(name)
        if not metric:
            continue
        buckets = [(w, v) for w, v in _buckets(rows) if w <= sent + dt.timedelta(minutes=1)]
        if metric in _TODAY_TOTAL:
            today = [v for w, v in buckets if w.date() == sent.date()]
            if today:
                out.append((metric, today[-1], sent.timestamp()))
            continue
        real = [(w, v) for w, v in buckets if v > 0]          # 0 = a filled, empty bucket
        if not real:
            continue
        w, v = real[-1]
        if metric == "heart_rate":
            # The first Shortcut grouped heart rate by the hour, and Shortcuts ADDS
            # the samples of an hour together (2026-12-25: 639 "bpm"). A quiet hour
            # of two samples would sum to a believable 140, so a list of hours is
            # refused whole; the corrected Shortcut sends one line, the newest sample.
            if len(buckets) != 1:
                log.info("health: %d hourly heart rate totals ignored (the older Shortcut)", len(buckets))
                continue
            taken = min(w, sent)
        elif metric in _DAILY:
            # today's daily value is "as of now"; an earlier day's, its midday
            taken = sent if w.date() == sent.date() else w + dt.timedelta(hours=12)
        else:
            taken = min(w, sent)
        out.append((metric, v, taken.timestamp()))
    return out


def _added_up(metric: str, value: float) -> bool:
    """Shortcuts ADDS the samples of a group, and a day can hold two resting heart
    rates (2026-12-26: his 12-24 came as 115, the 25th as 0). 115 is a believable
    number and would read as an illness, so a day near double his last kept one is
    refused; with nothing kept to compare, anything over 100 is. A real climb (58
    to 95) is still far below double and is kept."""
    if metric != "resting_heart_rate":
        return False
    import body
    known = body.latest(metric)
    return value >= 1.7 * known[1] if known else value > 100


def _keep_history(parsed: dict) -> int:
    """The phone sends the last two or three days of the once-a-day averages, not
    only today's. An earlier day with nothing kept is filled in, so his own normal is
    known sooner and a day he never opened Messages is not a hole in it. A day that
    HAS a value keeps it: today's is taken in the morning, when variability is mostly
    the night's (his 12-24: about 140 asleep, about 100 by day), and a normal rebuilt
    from whole days would not be the same measurement."""
    import body
    import datetime as dt
    sent = parsed.get("sent") or dt.datetime.now()
    kept = 0
    for name, rows in (parsed.get("sections") or {}).items():
        if name not in _DAILY:
            continue
        _spoken, _unit, lo, hi = METRICS[name]
        for w, v in _buckets(rows):
            v = _normalise(name, v)
            if (w.date() < sent.date() and v > 0 and lo <= v <= hi and not _added_up(name, v)
                    and body.today_value(name, w.date().isoformat()) is None):
                body.record(name, v, (dt.datetime.combine(w.date(), dt.time(12))).timestamp())
                kept += 1
    return kept


def ingest_shortcut(notes: str, source: str = "icloud") -> dict:
    """One JARVIS Health note into the stores. Never raises."""
    try:
        parsed = parse_shortcut(notes)
        if parsed is None:
            return {"error": "not a JARVIS Health note", "stored": 0}
        stored, readings = [], {}
        _keep_history(parsed)
        for metric, value, taken in readings_from(parsed):
            if _added_up(metric, value):
                log.info("health: %s %.0f ignored, two readings added together", metric, value)
                continue
            if _store(metric, value, taken, source=source):
                stored.append(metric)
                readings[metric] = _normalise(metric, value)
        return {"stored": len(stored), "metrics": stored, "readings": readings,
                "part": parsed.get("part", ""),
                "sent": parsed["sent"].timestamp() if parsed.get("sent") else None}
    except Exception as e:
        log.exception("health shortcut ingest failed")
        return {"error": f"that note could not be read: {e}", "stored": 0}


def ingest_payload(raw: str, when: float | None = None) -> dict:
    """Store what is recognisable. Never raises — called from the poller.

    Returns a report rather than throwing, so the caller can tell him what
    landed and what was ignored instead of failing silently.
    """
    try:
        if not isinstance(raw, str) or len(raw) > _max_bytes():
            return {"error": "that payload was too large to read", "stored": 0}
        obj = _loads_lenient(raw)
        if not isinstance(obj, dict):
            return {"error": "that payload was not an object", "stored": 0}
        body = obj.get("metrics") if isinstance(obj.get("metrics"), dict) else obj
        stored, ignored = [], []
        for key, value in list(body.items())[:64]:      # bounded, whatever arrives
            name = _canon(key)
            spec = METRICS.get(name)
            if not spec:
                ignored.append(str(key)[:32])
                continue
            try:
                num = _number(value)
            except (TypeError, ValueError):
                ignored.append(str(key)[:32])
                continue
            if num != num or num in (float("inf"), float("-inf")):
                ignored.append(str(key)[:32])       # NaN/inf from a bad sensor read
                continue
            _spoken, unit, lo, hi = spec
            num = _normalise(name, num)
            if not (lo <= num <= hi):
                # Out of physiological range is far more likely a unit mix-up or a
                # glitch than a medical emergency, and storing it would have JARVIS
                # calmly reporting a heart rate of 4,000.
                log.warning("health: %s=%s outside %s-%s, ignored", name, num, lo, hi)
                ignored.append(str(key)[:32])
                continue
            # An event from the calendar's three-day lookback is history, not
            # "what my watch says now": it goes to the daily record only.
            fresh = when is None or time.time() - float(when) <= 6 * 3600
            if fresh and volatile.put(KEY_PREFIX + name, {"value": num, "unit": unit},
                                      source="telegram"):
                stored.append(name)
            elif not fresh:
                stored.append(name)
            # ...and one value per day, for the comparison with his own
            # normal (body.py, E.V. 2026-12-03)
            try:
                import body
                body.record(name, num, when)
            except Exception:
                log.debug("health: could not keep the daily value", exc_info=True)
        return {"stored": len(stored), "metrics": stored, "ignored": ignored}
    except Exception as e:
        log.exception("health payload ingest failed")
        return {"error": f"that payload could not be read: {e}", "stored": 0}


# One value a day: today's stands all day, however long ago it arrived.
_ONE_A_DAY = _DAILY | {"sleep_hours"}


def _tidy(name: str, v):
    """The precision a person would use: 146, not 145.8613001876103."""
    if not isinstance(v, (int, float)):
        return v
    return round(float(v), 2 if name == "sleep_hours" else 1 if name in ("body_weight", "vo2_max") else 0)


def _newest(name: str) -> tuple[object, float] | None:
    """(value, when) of the newest reading. The daily record fills in for what the
    'now' store does not hold: a night that ended more than six hours before the
    phone sent it is kept there only, and 'how did I sleep' must still find it."""
    got = volatile.get(KEY_PREFIX + name)
    best = (got["value"].get("value"), got["ts"]) if got else None
    if name in _ONE_A_DAY or name in _TODAY_TOTAL:
        import body
        row = body.latest(name)
        if row and (best is None or row[2] > best[1]):
            best = (row[1], row[2])
    return best


async def get_health(metric: str = "") -> dict:
    want = _canon(metric) if metric else ""
    if want and want not in METRICS:
        return {"error": f"I don't track {metric}, sir"}
    names = [want] if want else list(METRICS)
    window, out = _window(), []
    for name in names:
        got = await asyncio.to_thread(_newest, name)
        if not got:
            continue
        spoken, unit, _lo, _hi = METRICS[name]
        value, ts = got
        age = round(max(0.0, time.time() - ts) / 60.0, 1)
        day = dt.date.fromtimestamp(ts)
        old = day != dt.date.today() if name in _ONE_A_DAY else age > window
        out.append({"metric": name, "spoken": spoken,
                    "value": _tidy(name, value), "unit": unit,
                    "as_of": volatile.spoken_age(age), "age_minutes": age,
                    "day": "today" if day == dt.date.today() else day.strftime("%A"),
                    "stale": old})
    if not out:
        return {"error": "I don't have anything from your watch yet, sir."
                if not want else f"I don't have a recent {METRICS[want][0]} reading, sir."}
    out.sort(key=lambda m: m["age_minutes"])
    return {"metrics": out, "count": len(out)}


def register_all() -> None:
    registry.register(Tool(
        name="get_health",
        description="The user's most recent health metrics from his watch — heart rate, "
                    "steps, sleep, blood oxygen and so on. Always answered with how old "
                    "the reading is. Never diagnose from these; report them.",
        parameters={"type": "object", "properties": {
            "metric": {"type": "string", "description": "empty = everything recent"}},
            "required": []},
        risk=Risk.SAFE, handler=get_health, timeout=20))
