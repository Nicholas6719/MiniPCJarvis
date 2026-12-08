"""Focus mode: hold everything that can wait, then tell him what came in.

E.V. step 4 (Spider-Man: Brand New Day, approved 2026-12-03). "Focus for 45
minutes" / "hold my notifications" engages it; "disengage" or the clock ends it.

While it is on, `delivery` hands every message here instead of speaking it or
sending it, EXCEPT:

  * URGENT - an emergency is never held (the scanner, a fire, a smoke alarm);
  * his own reminders (supplements, retainers) - he set those for a time;
  * watches he asked for ("tell me when the render finishes") - he asked;
  * the police scanner's danger calls (kinds `scanner` and `scanner_local`,
    delivered at ALERT): life-and-death is not "can wait". Only its quiet FYI
    lines (`scanner_fyi`) are held.

When it ends he hears one summary of what was held: how many things, the first
sentence of the latest three, and where the rest are ("what did I miss").

What it does NOT do is touch Windows. Windows' own Do Not Disturb lives in a
registry value Windows only re-reads after a sign-out or a notification-service
restart, and changing system settings behind his back is not JARVIS's call. He
is told the one-key way to do it himself: Windows+N, Do not disturb.

Nothing here raises; a broken focus mode must never cost him a message.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

log = logging.getLogger("jarvis.focus")

DEFAULT_MINUTES = 45
MIN_MINUTES = 5
MAX_MINUTES = 240
MAX_HELD = 30
PASS_KINDS = frozenset({"reminder", "watch", "scanner", "scanner_local"})
WINDOWS_TIP = ("For Windows' own pop-ups, press Windows and N and turn on Do not disturb.")


def _first_sentence(text: str) -> str:
    first = re.split(r"(?<=[.!?])\s+", (text or "").strip(), maxsplit=1)[0]
    return first.strip().rstrip(".!?")


def summary(held: list[dict]) -> str:
    """What came in, as he will hear it. "" when nothing did."""
    if not held:
        return ""
    n = len(held)
    parts = [p for p in (_first_sentence(h.get("text", "")) for h in held[-3:]) if p]
    head = "one thing came in" if n == 1 else f"{n} things came in"
    text = f"While you were focused, {head}: " + ". ".join(parts) + "."
    if n > 3:
        text += f" There are {n - 3} more if you ask what you missed."
    return text


class Focus:
    def __init__(self) -> None:
        self.until = 0.0
        self.started = 0.0
        self.held: list[dict] = []
        self._token = 0

    # ------------------------------------------------------------ state
    def active(self, now: float | None = None) -> bool:
        return (time.time() if now is None else now) < self.until

    def minutes_left(self) -> int:
        return max(0, int(round((self.until - time.time()) / 60.0)))

    def should_hold(self, tier: str, kind: str) -> bool:
        """The one rule delivery asks: does this wait until he is done?"""
        if not self.active():
            return False
        return tier != "urgent" and kind not in PASS_KINDS

    def hold(self, text: str, tier: str = "", subject: str = "") -> None:
        text = (text or "").strip()
        if not text:
            return
        norm = re.sub(r"\s+", " ", text.lower())
        self.held = [h for h in self.held if h.get("norm") != norm]   # the latest copy wins
        self.held.append({"ts": time.time(), "text": text, "tier": tier,
                          "subject": subject, "norm": norm})
        del self.held[:-MAX_HELD]

    # ------------------------------------------------------------ on / off
    def engage(self, minutes: int | None = None) -> dict:
        try:
            m = int(minutes or DEFAULT_MINUTES)
        except (TypeError, ValueError):
            m = DEFAULT_MINUTES
        m = max(MIN_MINUTES, min(MAX_MINUTES, m))
        now = time.time()
        extended = self.active(now)
        if not extended:
            self.held = []
            self.started = now
        self.until = now + m * 60
        self._token += 1
        token = self._token
        try:
            asyncio.get_running_loop()
            from events import spawn
            spawn(self._timer(token, m * 60.0), name="focus-timer")
        except RuntimeError:
            log.debug("no event loop for the focus timer")      # offline tests
        end = time.strftime("%I:%M", time.localtime(self.until)).lstrip("0")
        if extended:
            spoken = f"Focus extended to {end}, sir."
        else:
            spoken = (f"Focus mode until {end}, sir. I'll hold everything but emergencies "
                      f"and your reminders. {WINDOWS_TIP}")
        log.info("focus mode on for %d min (extended=%s)", m, extended)
        return {"minutes": m, "until": self.until, "spoken": spoken}

    def end(self) -> str:
        """Turn it off and return what he should hear about what was held."""
        held, since = self.held, self.started
        was_on = self.active() or bool(since)
        self.until = 0.0
        self.started = 0.0
        self.held = []
        self._token += 1
        if not was_on:
            return ""
        text = summary(held)
        if held:
            self._mark_told(since, held[-3:])
        log.info("focus mode off: %d held", len(held))
        return text

    def disengage(self) -> dict:
        on, n = self.active(), len(self.held)
        text = self.end()
        if not on and not text:
            return {"spoken": "Focus mode wasn't on, sir.", "held": 0}
        return {"spoken": "Focus mode off, sir. " + (text or "Nothing came in."), "held": n}

    async def _timer(self, token: int, secs: float) -> None:
        await asyncio.sleep(secs)
        if token != self._token:
            return                      # ended or extended since
        started = self.started
        had = bool(self.held)
        text = self.end()
        try:
            from delivery import ALERT, delivery, is_present
            if not had and not is_present():
                return                  # nothing to tell, and nobody to tell it to
            line = "Focus time's up, sir. " + (text or "Nothing came in.")
            await delivery.deliver(line, ALERT, key=f"focus-end:{int(started)}",
                                   subject="focus")
        except Exception:
            log.warning("could not say that focus time ended", exc_info=True)

    @staticmethod
    def _mark_told(since: float, spoken: list[dict]) -> None:
        """The three he heard are not read again by "what did I miss"."""
        try:
            from delivery import delivery
            texts = {h["text"][:300] for h in spoken}
            rows = [e for e in delivery.entries(since)
                    if e.get("outcome") == "held for focus"
                    and str(e.get("text") or "") in texts]
            delivery.consume(rows)
        except Exception:
            log.debug("could not mark the focus summary as told", exc_info=True)


focus = Focus()


# ---------------------------------------------------------------- tools
async def _focus_on(minutes: int | None = None, **_kw) -> dict:
    return focus.engage(minutes)


async def _focus_off(**_kw) -> dict:
    return focus.disengage()


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="_focus_on",
        description="(internal) focus mode: hold non-urgent messages for N minutes.",
        parameters={"type": "object", "properties": {"minutes": {"type": "integer"}},
                    "required": []},
        risk=Risk.SAFE, handler=_focus_on, timeout=5))
    registry.register(Tool(
        name="_focus_off",
        description="(internal) end focus mode and summarise what was held.",
        parameters={"type": "object", "properties": {}, "required": []},
        risk=Risk.SAFE, handler=_focus_off, timeout=5))
