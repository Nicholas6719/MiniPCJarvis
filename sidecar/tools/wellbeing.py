"""Screen time, a loud room, and the two together - said with the reason why.

E.V. step 3b (Spider-Man: Brand New Day, approved 2026-12-03). E.V. warns
Peter of sensory overload before he notices it himself. His version:

  * SCREEN TIME. Two hours at the machine without a five-minute break (no
    keyboard or mouse for five minutes counts as a break) -> one nudge that
    says how long and what helps: twenty seconds looking twenty feet away,
    standing up, a glass of water. Again ninety minutes later if he carries on.

  * A LOUD ROOM. The microphone keeps one number a minute - how loud the room
    was, never what was said (audio/io.py `minute_levels`). His quiet is the
    20th percentile of the last day. Sixteen of the last twenty minutes at
    least LOUD_DB over that quiet -> one line, at most every three hours.

  * BOTH AT ONCE is the overload case, said as one message, not two.

Only spoken when he is at the machine, never sent to his phone (a nudge about
the room he has left is noise), never during focus mode (it would only be
read back stale), and never twice for the same stretch. Nothing here raises.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger("jarvis.wellbeing")

SAMPLE_S = 60
BREAK_IDLE_S = 5 * 60
SCREEN_FIRST_MIN = 120
SCREEN_REPEAT_MIN = 90
LOUD_DB = 18.0
LOUD_WINDOW_MIN = 20
LOUD_NEEDED_MIN = 16
LOUD_EVERY_S = 3 * 3600
MIN_BASELINE_MIN = 120          # two hours of readings before "his quiet" means anything
SILENCE_DB = -100.0             # a muted mic reads about -120: not a quiet room


def _percentile(values: list[float], pct: float) -> float:
    s = sorted(values)
    if not s:
        return 0.0
    k = (len(s) - 1) * pct / 100.0
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def room_state(levels, now: float) -> dict:
    """{loud, over_db, baseline, minutes} from (minute_ts, dbfs) pairs. Pure."""
    day = [(t, d) for t, d in levels if now - t <= 24 * 3600 and d > SILENCE_DB]
    if len(day) < MIN_BASELINE_MIN:
        return {"loud": False, "why": "not enough readings yet", "minutes": len(day)}
    baseline = _percentile([d for _t, d in day], 20)
    recent = [d for t, d in day if now - t <= LOUD_WINDOW_MIN * 60 + 30]
    loud = [d for d in recent if d >= baseline + LOUD_DB]
    over = (sum(loud) / len(loud) - baseline) if loud else 0.0
    return {"loud": len(loud) >= LOUD_NEEDED_MIN, "over_db": round(over),
            "baseline": round(baseline, 1), "minutes": len(loud)}


def _hours(minutes: float) -> str:
    h = minutes / 60.0
    if h < 2.25:
        return "two hours"
    if h < 2.75:
        return "two and a half hours"
    if h < 3.25:
        return "three hours"
    return f"about {int(round(h))} hours"


def message(screen_min: float | None, room: dict | None) -> str:
    """What he hears. Every line says WHY it is being said."""
    loud = bool(room and room.get("loud"))
    if screen_min and loud:
        return (f"You've been at the screen for {_hours(screen_min)} and the room has been "
                f"loud for the last twenty minutes, sir. That's a lot coming in at once. "
                f"A few minutes somewhere quiet, away from the screen, would reset things.")
    if screen_min:
        return (f"You've been at the screen for {_hours(screen_min)} without a break, sir. "
                f"Twenty seconds looking at something twenty feet away rests your eyes, "
                f"and standing up for a glass of water would do the rest.")
    if loud:
        return (f"It's been loud in here for the last twenty minutes, sir, about "
                f"{room.get('over_db', LOUD_DB):.0f} decibels over your usual quiet. "
                f"If it's wearing on you, headphones or another room might help.")
    return ""


class Wellbeing:
    def __init__(self) -> None:
        self.streak_start: float | None = None
        self.next_screen_at: float | None = None
        self.last_loud_at = 0.0
        self.last_said = ""

    # ------------------------------------------------------------ screen
    def note_activity(self, now: float, idle_s: float) -> None:
        # Sampled once a minute: a five-and-a-half-minute break can end between
        # two samples (idle 270 s, then 0 s), so the bar at a sample is one
        # sample short of five minutes.
        if idle_s >= BREAK_IDLE_S - SAMPLE_S:
            self.streak_start = None            # a real break: the clock starts again
            self.next_screen_at = None
            return
        if self.streak_start is None:
            self.streak_start = now - idle_s
            self.next_screen_at = self.streak_start + SCREEN_FIRST_MIN * 60

    def screen_minutes(self, now: float) -> float:
        return 0.0 if self.streak_start is None else (now - self.streak_start) / 60.0

    def screen_due(self, now: float) -> bool:
        return self.next_screen_at is not None and now >= self.next_screen_at

    # ------------------------------------------------------------ one sample
    def decide(self, now: float, idle_s: float, levels) -> tuple[str, str]:
        """(text, key) to say now, or ("", "")."""
        self.note_activity(now, idle_s)
        screen = self.screen_minutes(now) if self.screen_due(now) else None
        room = room_state(levels, now) if levels else None
        loud = bool(room and room.get("loud")) and now - self.last_loud_at >= LOUD_EVERY_S
        if not screen and not loud:
            return "", ""
        text = message(screen, room if loud else None)
        if screen:
            self.next_screen_at = now + SCREEN_REPEAT_MIN * 60
        if loud:
            self.last_loud_at = now
        key = (f"wellbeing:{'screen' if screen else ''}{'loud' if loud else ''}:"
               f"{int(self.streak_start or 0)}:{int(now // 600)}")
        return text, key

    async def step(self) -> None:
        from delivery import ALERT, delivery, is_present, user_idle_seconds
        now = time.time()
        idle = user_idle_seconds()
        try:
            import focus as _focus
            focused = _focus.focus.active(now)
        except Exception:
            focused = False
        if focused:
            self.note_activity(now, idle)       # keep counting; speak afterwards
            return
        try:
            from audio.io import mic
            levels = list(mic.minute_levels)
        except Exception:
            levels = []
        text, key = self.decide(now, idle, levels)
        if not text:
            return
        if not is_present():
            return                              # the room he has left is not news
        self.last_said = text
        log.info("wellbeing: %s", key)
        await delivery.deliver(text, ALERT, key=key, subject="wellbeing")

    async def run(self) -> None:
        await asyncio.sleep(90)
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("wellbeing sample failed", exc_info=True)
            await asyncio.sleep(SAMPLE_S)


wellbeing = Wellbeing()


async def _room_report(**_kw) -> dict:
    """Debug/HUD: the room and the screen clock right now."""
    try:
        from audio.io import mic
        levels = list(mic.minute_levels)
    except Exception:
        levels = []
    now = time.time()
    try:
        from delivery import user_idle_seconds
        wellbeing.note_activity(now, user_idle_seconds())
    except Exception:
        pass
    mins = wellbeing.screen_minutes(now)
    room = room_state(levels, now)
    return {"screen_minutes": round(mins), "room": room, "readings": len(levels),
            "last_said": wellbeing.last_said, "spoken": status_line(mins, room, levels, now)}


def status_line(mins: float, room: dict, levels, now: float) -> str:
    """The screen clock and the room, as he asked for them."""
    if mins < 1:
        screen = "You've had a break in the last five minutes, sir."
    elif mins < 60:
        screen = f"You've been at the screen for {int(mins)} minutes since your last break, sir."
    else:
        h, m = divmod(int(mins), 60)
        hours = "an hour" if h == 1 else f"{h} hours"
        screen = f"You've been at the screen for {hours}{f' and {m} minutes' if m else ''} since your last break, sir."
    if room.get("why"):
        noise = "I don't have enough readings yet to know your usual quiet."
    elif room.get("loud"):
        noise = (f"The room has been loud: about {room.get('over_db', 0)} decibels over your usual quiet "
                 f"for {room.get('minutes', 0)} of the last twenty minutes.")
    else:
        last = [d for t, d in levels if now - t <= 180 and d > SILENCE_DB]
        over = (sum(last) / len(last) - float(room.get("baseline", 0))) if last else 0.0
        noise = (f"It's about {int(round(over))} decibels over your usual quiet right now, but not for long."
                 if over >= LOUD_DB else "The room is at about its usual level.")
    return screen + " " + noise


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="_wellbeing_status",
        description="(internal) screen-time streak and room loudness against his usual quiet.",
        parameters={"type": "object", "properties": {}, "required": []},
        risk=Risk.SAFE, handler=_room_report, timeout=5))
