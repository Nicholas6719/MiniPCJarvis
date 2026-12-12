"""Where JARVIS reaches him, and whether it is worth interrupting for.

One decision, made in one place. Everything he says on his own initiative — a
brief, a market move, breaking news, a reminder — comes through here, and the
answer to "speak it or send it" is always the same question: **is he there?**

  at the PC   -> say it out loud
  away        -> Telegram
  no idea     -> Telegram, because a message waiting on a phone costs nothing and
                 a sentence spoken to an empty room is lost

Tiers decide whether it is worth interrupting for, not where it goes:

  BRIEF     the scheduled digest. Waits for a quiet moment; never interrupts.
  NOTABLE   worth knowing, not worth stopping for. Rolled into the next brief.
  ALERT     breaking news, a large move in something of his. Goes immediately,
            quiet hours included, and may interrupt him at the PC.
  URGENT    life-safety, or an extraordinary market event. Same as ALERT, plus
            it keeps asking until he acknowledges.

Explicitly agreed with Nicholas 2026-08-30: interrupting a spreadsheet to say
"there is breaking news" is welcome when it is urgent. That is what being
present means. What is never acceptable is waking a dark screen, or talking to a
room he left.

Since 2026-11-07 a message that goes to his phone is SILENT unless
`notify_policy` says it may sound (an URGENT, his own reminders, the watches he
asked for), and the sounding ones that are not reminders have a hard daily
budget: past it they still arrive, silently, and the log says so once.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time

from config import config
from events import bus

log = logging.getLogger("jarvis.delivery")

BRIEF = "brief"
NOTABLE = "notable"
ALERT = "alert"
URGENT = "urgent"
_TIERS = (BRIEF, NOTABLE, ALERT, URGENT)


def user_idle_seconds() -> float:
    from proactive import user_idle_seconds as _idle
    try:
        return _idle()
    except Exception:
        return 1e9          # unknown means away, which routes to the phone


def _in_quiet_hours() -> bool:
    """His night, as proactive already defines it (default 22:00-08:00)."""
    try:
        from proactive import proactive
        return bool(proactive.in_quiet_hours())
    except Exception:
        return False        # unknown is treated as daytime: never silently mute him


def workstation_locked() -> bool:
    try:
        from tools.input_tools import _locked
        return bool(_locked())
    except Exception:
        return False


def _camera_sees_him() -> bool:
    """Does the webcam currently have a face in front of it? Never raises.

    Only ever consulted while the camera is already on — this does not open it,
    and with the camera off it is simply False and nothing changes.
    """
    try:
        from camera import camera
        if not camera.is_on:
            return False
        from vision_presence import presence
        return bool(presence.present)
    except Exception:
        return False


def is_present() -> bool:
    """Is he actually at the machine right now?

    Keyboard and mouse, plus the camera when it happens to be open.

    The camera is used in ONE DIRECTION only: it can say "he is here" when the
    idle clock had given up on him, and it can never say "he is not". Reading a
    long answer on screen without touching the mouse used to look identical to
    having left the room, and sent his own reply to his phone. A face in front
    of the lens settles that.

    It cannot vote the other way because it is not evidence of absence: he may
    be leaning out of frame, the room may be dark, the camera is usually off.
    And it is not authentication — a photograph would satisfy it, which is
    exactly why nothing dangerous hangs on it.
    """
    if workstation_locked():
        return False        # locked is away, whatever the camera sees
    away_after = float(config.get("presence", "away_after_seconds", default=180))
    if user_idle_seconds() < away_after:
        return True
    return _camera_sees_him()


def telegram_available() -> bool:
    return bool(config.get("remote", "telegram_chat_id", default=None))


def _remember_proactive(text: str) -> None:
    """Put what he was just told into the conversation, wherever it went.

    Without this a follow-up has nothing to attach to: "Any updates on that?"
    reached back past a Nepal alert to a weather question twenty minutes older,
    because only the weather had ever been part of the conversation.
    """
    if not (text or "").strip():
        return          # nothing was said, so there is nothing to remember
    try:
        from orchestrator import orchestrator
        orchestrator.note_proactive(text)
    except Exception:
        log.debug("could not record the proactive item", exc_info=True)


class Delivery:
    """Routes everything JARVIS says on his own initiative."""

    def __init__(self) -> None:
        self.orchestrator = None      # set at startup
        # key -> (when it was last sent, at what tier). The tier is kept so an
        # escalation on the same subject is never mistaken for a repeat.
        self._last: dict[str, tuple[float, str]] = {}
        # timestamps of everything actually sent, for the hourly ceiling
        self._sent: list[float] = []
        # ...and of the scanner's quiet feed, which has a ceiling of its own
        # so it can never spend the room his reminders need
        self._quiet_sent: list[float] = []
        self._quiet_capped_at = 0.0
        # ...and EMERGENCY MODE's local calls, which have their own again. On
        # 2026-12-11 busy-spell counts, recordings and updates filled the quiet
        # feed's twelve, and the call naming the fire's address (8 Mellon St,
        # his own town) was refused for want of room. The quiet feed can never
        # again spend what a real local call needs.
        self._local_sent: list[float] = []
        self._local_capped_at = 0.0
        # a test mute (/debug/silence): until then, nothing short of URGENT
        # is spoken OR sent - see _deliver
        self.mute_until: float = 0.0
        self._capped_at = 0.0
        # WHAT HAPPENED WHILE HE WAS AWAY. Every proactive outcome — spoken,
        # sent to the phone, held back, budget — with its subject, so the
        # first word after hours away can be "two things reached your phone,
        # sir" rather than nothing. In memory, this session, capped.
        self.ledger: list[dict] = []
        # Times today that his phone was made to SOUND by something other
        # than his own reminders (urgent chases included), for the daily cap.
        self._sounded: list[float] = []
        self._sounded_loaded = False
        self._sound_capped_day = ""

    # ------------------------------------------------------- the sound budget
    @staticmethod
    def _today_start(now: float | None = None) -> float:
        import datetime as _dt
        d = _dt.datetime.fromtimestamp(now or time.time())
        return _dt.datetime(d.year, d.month, d.day).timestamp()

    def _load_sounded(self) -> None:
        """Today's sounding pings from the ledger on disk, once: a restart
        (every release is one) must not hand him a fresh day's budget."""
        if self._sounded_loaded:
            return
        self._sounded_loaded = True
        try:
            import notify_policy
            from memory.store import memory
            for e in memory.recent_deliveries(self._today_start()):
                subj = str(e.get("subject") or "")
                if e.get("sound") and e.get("outcome") == "telegram" and \
                        notify_policy.counts_against_budget(notify_policy.kind_of(subj, subj)):
                    self._sounded.append(float(e.get("ts") or 0))
        except Exception:
            log.debug("could not read today's sounding pings", exc_info=True)

    def sound_budget_left(self) -> int:
        """How many more non-reminder sounding pings today. Never raises."""
        try:
            import notify_policy
            self._load_sounded()
            start = self._today_start()
            self._sounded = [t for t in self._sounded if t >= start]
            left = notify_policy.daily_sound_cap() - len(self._sounded)
            if left <= 0:
                day = time.strftime("%Y-%m-%d")
                if self._sound_capped_day != day:
                    self._sound_capped_day = day
                    log.warning("sounding budget spent: %d sounding pings today (cap %d) - "
                                "everything else today arrives silently",
                                len(self._sounded), notify_policy.daily_sound_cap())
            return max(0, left)
        except Exception:
            return 1            # unknown: this one may sound; the hourly ceiling still holds

    def note_sounded(self) -> None:
        """A message that made his phone sound (an urgent chase, say)."""
        self._sounded.append(time.time())

    def _key_for(self, key: str, text: str) -> str:
        """A cooldown key for every message, whether the caller supplied one or not.

        `if not key ... return False` used to mean "no key, no limit", which is
        exactly backwards: a caller that cannot name its message is the LEAST
        able to promise it will not repeat. `scheduler.announce` passes no key,
        so a stuck reminder had no rate limit whatsoever.
        """
        if key:
            return key
        norm = re.sub(r"\s+", " ", (text or "").lower()).strip()[:160]
        return "text:" + hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]

    def _too_soon(self, key: str, tier: str) -> bool:
        """Don't say the same thing twice in a row.

        URGENT still repeats — "it keeps asking until he acknowledges" is the
        point of the tier — but it is no longer EXEMPT. On 2026-08-31 a reminder
        whose schedule could not be written re-fired every ten seconds, and with
        no key and no cap that became about 2,600 Telegram messages overnight.
        Repeating every few minutes still gets his attention; repeating six
        times a minute is how he ends up shutting JARVIS off.
        """
        gap = float(config.get("proactive", "repeat_cooldown_minutes", default=45)) * 60
        if tier == URGENT:
            gap = float(config.get("proactive", "urgent_repeat_minutes", default=10)) * 60
        # Prune first. Before today the keys here were a handful of named ones
        # ("story-1", "market-NVDA"); now an unnamed caller gets a key derived
        # from its message text, so every distinct thing JARVIS ever says on his
        # own initiative would add an entry that never left. Anything older than
        # the longest window this function can enforce cannot affect a decision,
        # so it is simply gone.
        now = time.time()
        if len(self._last) > 512:
            cutoff = now - max(gap, 3600.0)
            self._last = {k: v for k, v in self._last.items() if v[0] >= cutoff}

        when, last_tier = self._last.get(key, (0.0, BRIEF))
        # An ESCALATION is not a repeat. A story he was told about as an alert
        # that has since become urgent must reach him now, not in ten minutes —
        # this is the difference between "the same message again" and "this got
        # worse". Only a message at the same tier or lower waits.
        escalating = _TIERS.index(tier) > _TIERS.index(last_tier)
        if not escalating and now - when < gap:
            return True
        self._last[key] = (now, tier)
        return False

    def note_sent(self, kind: str = "") -> None:
        """Record a message that reached him by a route outside `deliver()`.

        The urgent chase in remote_telegram sends straight through the Telegram
        API, so until now its follow-ups were invisible to the ceiling below: a
        cap of 12 an hour really meant up to 48, because every alert could carry
        three chases behind it. They reach his phone, so they count. `kind`
        files it under its own ceiling when it has one (the scanner's clips).
        """
        self._bucket(kind).append(time.time())

    def _bucket(self, kind: str) -> list[float]:
        import notify_policy
        if kind == "scanner_local":
            return self._local_sent
        return self._quiet_sent if kind in notify_policy.OWN_CEILING else self._sent

    def has_budget(self, tier: str = ALERT, kind: str = "") -> bool:
        """Whether another message may reach him right now. Never raises."""
        try:
            return not self._over_budget(tier, kind)
        except Exception:
            return True         # unknown is treated as allowed: never mute him by accident

    def _over_budget(self, tier: str, kind: str = "") -> bool:
        import notify_policy
        if kind == "scanner_local":
            now = time.time()
            self._local_sent = [t for t in self._local_sent if now - t < 3600.0]
            cap = int(config.get("proactive", "max_local_per_hour",
                                 default=notify_policy.DEFAULT_LOCAL_PER_HOUR))
            if len(self._local_sent) < cap:
                return False
            if now - self._local_capped_at > 3600.0:
                self._local_capped_at = now
                log.warning("emergency-mode budget spent: %d local calls in the last hour (cap %d) - "
                            "holding the rest until there is room", len(self._local_sent), cap)
            return True
        if kind in notify_policy.OWN_CEILING:
            now = time.time()
            self._quiet_sent = [t for t in self._quiet_sent if now - t < 3600.0]
            cap = int(config.get("proactive", "max_quiet_per_hour",
                                 default=notify_policy.DEFAULT_QUIET_PER_HOUR))
            if len(self._quiet_sent) < cap:
                return False
            if now - self._quiet_capped_at > 3600.0:
                self._quiet_capped_at = now
                log.warning("quiet feed budget spent: %d in the last hour (cap %d) - holding the rest",
                            len(self._quiet_sent), cap)
            return True
        return self._over_shared(tier)

    def _over_shared(self, tier: str) -> bool:
        """The backstop: a hard ceiling on unprompted messages per hour.

        Every specific fix here addresses a specific bug. This one exists
        because there will be another bug. Whatever goes wrong upstream — a
        stuck scheduler, a retry loop, a feed that suddenly reports everything
        as an emergency — it cannot cost him more than this many messages before
        JARVIS stops and says so once.
        """
        now = time.time()
        self._sent = [t for t in self._sent if now - t < 3600.0]
        cap = int(config.get("proactive", "max_messages_per_hour", default=12))
        # At night the ceiling is much lower. The 2,600-message flood ran from
        # 23:59 to gone 07:00 — entirely inside quiet hours — and every one of
        # those messages arrived on a phone next to a sleeping man. An URGENT
        # still gets through; the tiers are unchanged. There is simply far less
        # room for a mistake to spend while he is asleep.
        if _in_quiet_hours():
            cap = min(cap, int(config.get("proactive", "quiet_max_messages_per_hour",
                                          default=3)))
        if len(self._sent) < cap:
            return False
        if now - self._capped_at > 3600.0:
            self._capped_at = now
            log.error("proactive budget spent: %d messages in the last hour "
                      "(cap %d) — holding everything else back", len(self._sent), cap)
        return True

    async def deliver(self, text: str, tier: str = NOTABLE, *, key: str = "",
                      subject: str = "", written: str = "",
                      image: str = "", buttons: list | None = None) -> dict:
        """Say it, send it, or hold it — and remember what was done (ledger).

        `buttons` are Telegram inline buttons, [(label, callback_data), ...]
        - the reminder's "Done". Ignored when the message is spoken."""
        r = await self._deliver(text, tier, key=key, subject=subject,
                                written=written, image=image, buttons=buttons)
        outcome = str(r.get("delivered") or "nothing")
        if outcome != "nothing" or r.get("why") not in ("empty", "said recently"):
            row = {"ts": time.time(), "tier": r.get("tier", tier),
                   "outcome": outcome, "why": r.get("why", ""),
                   "subject": (subject or key or "").strip(),
                   "text": (text or "").strip()[:300], "replayed": False,
                   "sound": bool(r.get("sound"))}
            self._load_ledger()
            self.ledger.append(row)
            del self.ledger[:-200]
            # ...and on disk, so a restart - every release is one - does not
            # empty "what did I miss".
            try:
                from memory.store import memory
                row["id"] = memory.log_delivery(row)
            except Exception:
                log.debug("could not persist a delivery", exc_info=True)
        return r

    def _load_ledger(self) -> None:
        """The last day's ledger from the database, once, on first use."""
        if getattr(self, "_ledger_loaded", False):
            return
        self._ledger_loaded = True
        try:
            from memory.store import memory
            rows = memory.recent_deliveries(time.time() - 24 * 3600)
            known = {(round(e.get("ts", 0), 3), e.get("text")) for e in self.ledger}
            merged = [e for e in rows if (round(e.get("ts", 0), 3), e.get("text")) not in known]
            self.ledger[:0] = merged
            del self.ledger[:-200]
        except Exception:
            log.debug("could not load the delivery ledger", exc_info=True)

    def entries(self, since: float) -> list[dict]:
        """What was said, sent or held since `since` - restarts included."""
        self._load_ledger()
        return [e for e in self.ledger if e.get("ts", 0) >= since]

    # ------------------------------------------------------------ told once
    def consume(self, entries: list[dict]) -> int:
        """He has now been told about these. In memory and on disk, so a second
        "what did I miss" says "nothing new" instead of reading them again."""
        n = 0
        for e in entries:
            if e.get("replayed"):
                continue
            e["replayed"] = True
            n += 1
            rid = e.get("id")
            if rid is not None:
                try:
                    from memory.store import memory
                    memory.mark_delivery(int(rid), True)
                except Exception:
                    log.debug("could not mark delivery %s", rid, exc_info=True)
        return n

    def catch_up(self) -> tuple[list[dict], list[dict]]:
        """For "what did I miss": (entries not yet told, entries already told).
        The window is since he went away, or twelve hours."""
        since = float(getattr(self, "away_since", 0.0) or 0.0) or (time.time() - 12 * 3600)
        all_since = self.entries(since)
        fresh = [e for e in all_since if not e.get("replayed")]
        told = [e for e in all_since if e.get("replayed")]
        return fresh, told

    def _take_held(self, since: float, lead: str = "") -> tuple[str, str]:
        """What was held back since `since` and never reached him, as at most
        three first sentences, marked replayed before anything is spoken.
        Returns (text, key); ("", "") when there is nothing.

        Held means held: not what reached his phone, not what was spoken to
        the room, not a test mute, and never URGENT — an emergency is chased
        on its own terms and is not read back as a courtesy."""
        self._load_ledger()
        rows = [e for e in self.ledger
                if e.get("ts", 0) >= since and e.get("outcome") == "held"
                and not e.get("replayed") and e.get("tier") != URGENT
                and "test" not in str(e.get("why") or "")]
        if not rows:
            return "", ""
        rows = rows[-3:]
        parts = []
        for e in rows:
            first = re.split(r"(?<=[.!?])\s+", str(e.get("text") or "").strip(), maxsplit=1)[0]
            first = first.strip().rstrip(".!?")
            if first:
                parts.append(first + ".")
        self.consume(rows)
        if not parts:
            return "", ""
        if not lead:
            lead = "While you were out, sir: " if len(parts) > 1 else "While you were out, sir, "
        key = f"held:{int(rows[-1].get('ts', 0))}"
        text = lead + " ".join(parts)
        return text[0].upper() + text[1:], key

    def held_line(self, since: float) -> str:
        """The same, for a caller that is already speaking (the wake
        acknowledgement, which has just said how many things were held):
        claims the dedup key so the watcher cannot read the same three things
        out a minute later."""
        text, key = self._take_held(since, lead="Namely: ")
        if text:
            self._too_soon(key, ALERT)          # claim before you speak
            self.take_return()                  # ...and the watcher stands down
        return text

    async def replay_held(self, since: float) -> dict:
        """Say what was held, once, through the normal path. `_too_soon` on the
        `held:<ts>` key blocks a second reading even if the marking failed."""
        text, key = self._take_held(since)
        if not text:
            return {"delivered": "nothing", "why": "nothing held"}
        return await self.deliver(text, ALERT, key=key, subject="held")

    # ------------------------------------------------------------ the return
    # A 30-second presence watcher, so a return after an absence is a moment
    # JARVIS can act on rather than one he only notices when spoken to.
    # Two consecutive present samples before "back": one keystroke on the way
    # past the desk is not a return.
    _present_streak = 0
    _away_started: float | None = None
    _returned: tuple[float, float] | None = None     # (returned_at, away_for)

    def note_presence(self, present: bool, now: float | None = None) -> bool:
        """Feed one sample. True on the sample that completes a return."""
        now = now or time.time()
        if present:
            self._present_streak += 1
            if self._present_streak >= 2 and self._away_started is not None:
                away_for = now - self._away_started
                self._away_started = None
                self._returned = (now, away_for)
                self.away_since = now - away_for
                log.info("he is back after %.0f minutes away", away_for / 60)
                return True
            return False
        self._present_streak = 0
        if self._away_started is None:
            self._away_started = now
        return False

    def take_return(self) -> float | None:
        """Seconds he was away, exactly once per return; None otherwise."""
        r = self._returned
        self._returned = None
        return r[1] if r else None

    async def presence_watch(self, every: float = 30.0) -> None:
        """Runs for the life of the process (events.spawn). On a return after
        at least presence.away_after_seconds, with him idle and the hour not
        quiet, what was held while he was out is read back, once."""
        while True:
            try:
                await asyncio.sleep(every)
                if not self.note_presence(is_present()):
                    continue
                away_for = self.take_return()
                if away_for is None:
                    continue
                away_after = float(config.get("presence", "away_after_seconds", default=180))
                if away_for < away_after or _in_quiet_hours():
                    continue
                orch = self.orchestrator
                if orch is not None:
                    from state_machine import State
                    if orch.sm.state is not State.IDLE:
                        continue
                await self.replay_held(time.time() - away_for)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.debug("presence watch tick failed", exc_info=True)

    async def _deliver(self, text: str, tier: str = NOTABLE, *, key: str = "",
                       subject: str = "", written: str = "",
                       image: str = "", buttons: list | None = None) -> dict:
        """Say it, send it, or hold it. Returns what was actually done.

        `image` is a picture to send WITH the message when it goes to his phone —
        a render he cannot otherwise see. It is ignored when the message is
        spoken, because he is at the machine and the stage is already in front
        of him.

        `written` is the same message shaped for a screen. Speech wants flowing
        sentences; a phone wants short lines you can scan. He was sent a 300-word
        spoken paragraph and told us so: "way too cluttered and not easy to read".
        When a caller supplies both, the ear gets `text` and the eye gets
        `written`; when it does not, nothing changes.
        """
        text = (text or "").strip()
        written = (written or "").strip()
        if not text:
            return {"delivered": "nothing", "why": "empty"}
        if tier not in _TIERS:
            tier = NOTABLE
        if self._too_soon(self._key_for(key, text), tier):
            return {"delivered": "nothing", "why": "said recently", "tier": tier}
        import notify_policy
        kind = notify_policy.kind_of(subject, key)
        # NOTABLE is only ever held for the brief, so it costs him nothing and
        # is not charged against the budget; anything that actually reaches him
        # is. Checked before we decide speech vs phone, so neither route leaks.
        if tier != NOTABLE and self._over_budget(tier, kind):
            # NOT said, so not "said recently". The claim taken just above used
            # to stand, and a scanner call the ceiling held was then refused as
            # a repeat for 45 minutes after room came back (2026-12-11: the
            # 8 Mellon St fire, and 48 "said recently" rows in 17 minutes).
            self._last.pop(self._key_for(key, text), None)
            await bus.emit("proactive_held", text=text, tier=tier, subject=subject)
            return {"delivered": "nothing", "why": "hourly message budget spent",
                    "tier": tier}
        # A TEST MUTE HOLDS THE PHONE TOO. /debug/silence quietened the speaker
        # and nothing else, so a render finished by a test while he was out
        # went to Telegram as "your duck is ready" (2026-09-05 12:03). While
        # muted, everything short of an emergency is held; an URGENT alert is
        # the one thing a test must never be able to swallow.
        if tier != URGENT and time.time() < self.mute_until:
            self._last.pop(self._key_for(key, text), None)      # held, not said
            await bus.emit("proactive_held", text=text, tier=tier, subject=subject)
            return {"delivered": "nothing", "why": "muted for a test", "tier": tier}
        # FOCUS MODE (E.V., 2026-12-07). He asked not to be interrupted: held
        # for the summary he hears when it ends. Never an emergency, never his
        # own reminders or a watch he asked for (focus.PASS_KINDS). NOTABLE is
        # already held for the brief, so it keeps going there.
        if tier != NOTABLE:
            try:
                from focus import focus as _focus
                if _focus.should_hold(tier, kind):
                    _focus.hold(text, tier, subject)
                    await bus.emit("proactive_held", text=text, tier=tier, subject=subject)
                    return {"delivered": "held for focus", "why": "focus mode", "tier": tier}
            except Exception:
                log.debug("focus check failed; delivering normally", exc_info=True)

        present = is_present()
        # NOTABLE never interrupts and is not worth a message on its own: it
        # waits for the next brief. Everything else goes now.
        if tier == NOTABLE:
            await bus.emit("proactive_held", text=text, tier=tier, subject=subject)
            return {"delivered": "held for the next brief", "tier": tier}

        if present and kind in notify_policy.NIGHT_SILENT and _in_quiet_hours():
            present = False                     # at night it waits on his phone, unspoken
        if present:
            spoke = await self._speak(text, interrupt=notify_policy.interrupts(tier, kind))
            if spoke:
                self._bucket(kind).append(time.time())
                _remember_proactive(text)
                await bus.emit("proactive", text=text, tier=tier, channel="voice",
                               subject=subject)
                return {"delivered": "spoken", "tier": tier}
            # he looked present but could not be spoken to (mid-turn, asleep,
            # audio gone) — the phone is better than losing it
        if telegram_available():
            from remote_telegram import telegram
            # SILENT UNLESS IT HAS EARNED A SOUND (2026-11-07). What sounds and
            # is not one of his reminders spends the daily budget; past it, it
            # still arrives - silently.
            sound = notify_policy.audible(tier, kind)
            if sound and notify_policy.counts_against_budget(kind) and self.sound_budget_left() <= 0:
                sound = False
            sent_photo = False
            telegram.last_sent_id = None        # read back below: the id of THIS message
            if image:
                # The picture IS the message for a finished render. Sent first
                # so the caption arrives with it rather than after it.
                try:
                    sent_photo = await telegram._upload(
                        image, kind="photo", caption=(written or text)[:900], silent=not sound)
                except Exception:
                    log.warning("could not send the render photo", exc_info=True)
            sent = sent_photo or await telegram.send_proactive(
                written or text, tier=tier, subject=subject, silent=not sound,
                buttons=buttons)
            if not sent:
                # NOT delivered, and it must not be filed as if it were. This
                # path used to append to _sent, remember the text as told and
                # return "telegram" whatever the bridge said — so with the
                # network down while he was away, an ALERT vanished, the hourly
                # budget was charged for it, and "any update on that?" later
                # got an answer that assumed he had heard it.
                log.warning("telegram did not accept a %s message; holding it", tier)
                # Release the dedup claim taken before the send (claim-before-
                # speak is the rule from the 2,600-message night, and it is
                # right) — but a claim on a message that never left would stop
                # the retry too, which is the other half of losing it.
                self._last.pop(self._key_for(key, text), None)
                await bus.emit("proactive_held", text=text, tier=tier, subject=subject)
                return {"delivered": "held", "why": "telegram did not accept it",
                        "tier": tier}
            # taken before anything below can await: the scanner edits this
            # message as the call develops
            message_id = None if sent_photo else getattr(telegram, "last_sent_id", None)
            self._bucket(kind).append(time.time())
            if sound and notify_policy.counts_against_budget(kind):
                self.note_sounded()
            _remember_proactive(text)
            await bus.emit("proactive", text=text, tier=tier, channel="telegram",
                           subject=subject)
            return {"delivered": "telegram", "tier": tier, "sound": sound,
                    "photo": bool(image and sent_photo), "message_id": message_id,
                    "why": "he is not at the machine" if not present else "could not speak"}

        # nowhere to send it: keep it for the next time he is here
        await bus.emit("proactive_held", text=text, tier=tier, subject=subject)
        return {"delivered": "held", "why": "not present and no Telegram", "tier": tier}

    async def _speak(self, text: str, interrupt: bool) -> bool:
        """Say it at the PC. False if he could not be spoken to."""
        orch = self.orchestrator
        if orch is None:
            return False
        from state_machine import State
        state = orch.sm.state
        if state is State.SLEEPING:
            # asleep means he put himself away; do not start talking to a
            # minimised window in a room he may have left
            return False
        if state is not State.IDLE:
            if not interrupt:
                return False
            try:
                await orch.interrupt()
            except Exception:
                log.debug("could not interrupt for an alert", exc_info=True)
            for _ in range(40):                    # up to 4 s for the turn to yield
                if orch.sm.state in (State.IDLE, State.INTERRUPTED):
                    break
                await asyncio.sleep(0.1)
            if orch.sm.state not in (State.IDLE, State.INTERRUPTED):
                return False
        try:
            await orch.announce(text)
            return True
        except Exception:
            log.exception("could not speak a proactive message")
            return False


delivery = Delivery()
