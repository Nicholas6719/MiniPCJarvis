"""The shift JARVIS works while nobody is asking him anything.

Four briefs a day at fixed times, and between them a quiet watch on the things
that would not wait: breaking news near home, a large move in something he owns,
a market that has fallen out of bed.

Two rules govern the whole thing.

**Quiet hours suppress BRIEFS, never alerts.** He was explicit: "if there is
breaking news in the quiet hours, he messages me on Telegram... if there is
breaking national news at 3 a.m., I want to know about it." A digest can wait
until morning. An emergency cannot.

**Nothing here decides where to send anything.** delivery.py owns that, and its
answer is always the same question — is he there? This module decides only what
is worth saying at all, using significance.py, and hands it over.

Anything judged NOTABLE is not sent on its own; it is kept and folded into the
next brief, which is what makes the briefs worth reading and the alerts worth
noticing.

**2026-11-07, after ten days he mostly ignored** (41+ briefs, Friday's close
recited six times over a weekend, the 20:00 market section repeating 16:15, and
"take my supplements at 7 PM; wear my retainers at 9 PM" every morning though
those reminders fire anyway):
  * News reaches him on its own only as an URGENT that passed
    `significance.urgent_gate` AND the local model's confirmation
    (`news_check.py`). What would have been an ALERT waits for the next brief.
  * The market sections ride only on NYSE trading days (`market_calendar`) and
    only when the numbers changed since the last brief that carried them; a
    session's close is told once.
  * A brief with nothing new since the previous one is not sent at all.
  * The morning "Today" lists one-off things only - his recurring reminders
    announce themselves.
  * If the scanner desk exists (`scanner_desk.brief_line`), its line rides in
    the morning brief; it is optional and can never break a brief.
  * Everything here arrives on his phone silently (notify_policy).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import time

import market_calendar
from config import config
from delivery import ALERT, BRIEF, URGENT, delivery
from significance import NONE, NOTABLE, classify_market, classify_news

log = logging.getLogger("jarvis.briefing")

TICK_S = 60                    # how often the clock is checked
DEFAULT_TIMES = ["07:30", "12:30", "16:15", "20:00"]
# The market group: carried together, dropped together.
MARKET_TITLES = ("Markets", "Yours", "Worth a look", "The story", "Experts", "Ahead")
HELD_IN_BRIEF = 3              # held news items one brief will carry


def _now() -> dt.datetime:
    return dt.datetime.now()


def _in_quiet_hours(now: dt.datetime | None = None) -> bool:
    """The window in which a DIGEST would be an intrusion.

    Briefing keeps its own window rather than borrowing the one the system
    alerts use. Those end at 08:00, and his first brief is at 07:30 — sharing
    the setting meant the morning brief was suppressed every single day, which
    the gate caught and I had not.
    """
    now = now or _now()
    try:
        start = dt.datetime.strptime(
            str(config.get("briefing", "quiet_start", default="22:00")), "%H:%M").time()
        end = dt.datetime.strptime(
            str(config.get("briefing", "quiet_end", default="07:00")), "%H:%M").time()
    except ValueError:
        return False
    t = now.time()
    return (start <= t or t < end) if start > end else (start <= t < end)


async def move_reason(symbol, name: str) -> str:
    """" In the news: <headline> (<source>)." for a big move in one of his
    names, or "". "Nvidia is down 14.06%" reached his phone on 2026-11-12
    with no reason, while the reason sat in the feed as a headline that was
    rightly not breaking news on its own. The headline must name the company
    (a feed's top item is as often "3 stocks to buy now"), is quoted, never
    paraphrased, and never holds the alert up for more than a few seconds."""
    try:
        from tools.market_tools import get_company_news
        got = await asyncio.wait_for(get_company_news(str(symbol), days=2, count=10), timeout=6.0)
    except Exception:
        log.debug("no company news for the move in %s", symbol, exc_info=True)
        return ""
    words = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", str(name or ""))[:1]] + [str(symbol or "").lower()]
    for it in (got or {}).get("items") or []:
        head = re.sub(r"\s+", " ", str(it.get("headline") or "")).strip()
        low = head.lower()
        if 20 <= len(head) <= 160 and any(w and re.search(rf"\b{re.escape(w)}\b", low) for w in words):
            src = str(it.get("source") or "").strip()
            return f" In the news: {head.rstrip('.')}" + (f" ({src})." if src else ".")
    return ""


BRIEF_TOLD_KEY = "brief:news-told"
BRIEF_TOLD_DAYS = 7


def story_key(story: dict) -> str:
    """A story's headline as the same story carries it tomorrow: its words,
    without case or punctuation."""
    head = str((story or {}).get("headline") or (story or {}).get("title") or "")
    return " ".join("".join(ch.lower() if ch.isalnum() else " " for ch in head).split())[:120]


def brief_told() -> set:
    """The headlines a news brief has already told him this week."""
    try:
        import volatile
        got = (volatile.get(BRIEF_TOLD_KEY) or {}).get("value") or {}
        cut = time.time() - BRIEF_TOLD_DAYS * 86400
        return {k for k, ts in got.items() if isinstance(ts, (int, float)) and ts >= cut}
    except Exception:
        log.debug("could not read what the briefs have told", exc_info=True)
        return set()


def briefs_sent_text() -> str:
    """Every brief delivered this week, as one normalised string: the record of
    what he was actually told. The told-list above only began on 2026-11-12,
    and a story already told on the 10th and 11th was lined up for a third
    night; the ledger of deliveries remembers further back than the list."""
    try:
        from memory.store import memory
        rows = memory.recent_deliveries(time.time() - BRIEF_TOLD_DAYS * 86400, limit=400)
    except Exception:
        log.debug("could not read the briefs already sent", exc_info=True)
        return ""
    texts = [str(r.get("text") or "") for r in rows
             if str(r.get("subject") or "").startswith("brief") and str(r.get("outcome") or "") != "nothing"]
    return " | ".join(" ".join("".join(ch.lower() if ch.isalnum() else " " for ch in t).split()) for t in texts)


def already_briefed(story: dict, told: set, sent_text: str) -> bool:
    k = story_key(story)
    return bool(k) and (k in told or (len(k) >= 20 and k in sent_text))


def note_brief_told(stories: list) -> None:
    try:
        import volatile
        got = (volatile.get(BRIEF_TOLD_KEY) or {}).get("value") or {}
        cut = time.time() - BRIEF_TOLD_DAYS * 86400
        got = {k: ts for k, ts in got.items() if isinstance(ts, (int, float)) and ts >= cut}
        for s in stories or []:
            k = story_key(s)
            if k:
                got[k] = time.time()
        volatile.put(BRIEF_TOLD_KEY, got, source="brief")
    except Exception:
        log.debug("could not record what the brief told", exc_info=True)


def _judged(story: dict, tier: str, why: str, stage: str = "headline") -> None:
    """Log and keep a news decision with the text it was judged on: every
    URGENT, everything held for the brief instead, and the model's verdict
    (stage "llm"). The caller decides what is worth keeping; nothing here is
    allowed to fail a sweep."""
    try:
        if not tier:
            return
        head = str(story.get("headline") or story.get("title") or "")[:160]
        desc = str(story.get("summary") or story.get("description") or "")[:400]
        log.info("news %s (%s, %s): %r | %s | judged: %r", tier.upper(), stage, why, head[:80],
                 str(story.get("source") or "")[:30], desc[:160])
        from memory.store import memory
        memory.db.execute("CREATE TABLE IF NOT EXISTS news_judged (ts REAL, stage TEXT, tier TEXT, why TEXT, "
                          "source TEXT, headline TEXT, text TEXT)")
        memory.db.execute("INSERT INTO news_judged VALUES (?,?,?,?,?,?,?)",
                          (time.time(), stage, tier, why, str(story.get("source") or "")[:60], head, desc))
        memory.db.execute("DELETE FROM news_judged WHERE ts < ?", (time.time() - 14 * 86400,))
        memory.db.commit()
    except Exception:
        try:
            from memory.store import memory
            memory.db.rollback()
        except Exception:
            pass
        log.debug("could not record the news decision", exc_info=True)


class Briefing:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._held: list[dict] = []          # NOTABLE items awaiting a brief
        self._seen: dict[str, float] = {}    # headline -> when it was judged
        self._last_brief: str = ""           # kept for anything still reading it
        # Slots already delivered, as "2026-08-31 12:30". A set rather than one
        # value: two slots can come due close together after a restart, and the
        # single value let the second overwrite the first.
        self._done_slots: set[str] = self._load_state("done_slots")
        # Priming exists so a restart does not dump the whole feed at him as
        # breaking news. Kept on DISK, because a process restarting more often
        # than the 5-minute lane gap primed for ever and silently sent nothing.
        self._seen.update(self._load_state("seen_keys", as_dict=True))
        # ...and the SUMMARY that went with each key, so the same event in
        # another outlet's words is caught by what the two articles SAY (town +
        # a death), not only by their headlines. The Maynard pedestrian death
        # went out twice an hour apart from two desks (2026-10-17).
        self._seen_text: dict[str, str] = self._load_state("seen_text", as_dict=True) or {}
        # headlines refused as features/trials/settlements, logged once each
        self._junk_logged: dict[str, float] = {}
        self._last_watch: float = 0.0
        # Two clocks: emergencies are checked more often than prices are.
        self._last_news: float = 0.0
        self._last_market: float = 0.0
        # Consecutive failed news sweeps, used to back off rather than hammer a
        # feed that is refusing us.
        self._feed_fails: int = 0
        # "Breaking" means new since he last looked, not everything in the feed
        # right now. On the first pass after a restart the watch only LEARNS what
        # is already out there — otherwise every restart dumps the day's news at
        # him as though it had all just happened.
        self._primed = False

    # ---------- what survives a restart ----------
    #
    # `_done_slots` and `_seen` were memory only, so a restart at 07:40 saw the
    # 07:30 slot ten minutes late, inside the grace window, and sent the brief a
    # second time - and every story already sent became new again.

    @staticmethod
    def _state_path():
        # Beside the DATABASE, not in AppData: JARVIS_DB is what the gates
        # redirect, and a state file outside it meant the tests read and wrote
        # his real briefing state - one run's saved slots made the next run's
        # "a missed brief is still delivered" check fail against nothing.
        from config import DB_PATH
        return DB_PATH.parent / "briefing_state.json"

    # The same 400 that is written to disk, applied in memory too. Without it
    # this dict grew for as long as JARVIS stayed up: every headline judged, all
    # day, kept forever, while only the newest 400 were ever persisted. Small,
    # but it is a leak, and the cap already existed one line away.
    _SEEN_MAX = 400

    def _remember_seen(self, key: str) -> None:
        self._seen[key] = time.time()
        if len(self._seen) > self._SEEN_MAX * 2:
            keep = sorted(self._seen.items(), key=lambda kv: kv[1])[-self._SEEN_MAX:]
            self._seen = dict(keep)

    def _load_state(self, key: str, as_dict: bool = False):
        try:
            import json
            raw = json.loads(self._state_path().read_text(encoding="utf-8"))
            today = _now().strftime("%Y-%m-%d")
            if raw.get("day") != today:
                return {} if as_dict else set()     # yesterday is not today
            val = raw.get(key) or ({} if as_dict else [])
            return dict(val) if as_dict else set(val)
        except Exception:
            return {} if as_dict else set()

    def _save_state(self) -> None:
        try:
            import json
            self._state_path().write_text(json.dumps({
                "day": _now().strftime("%Y-%m-%d"),
                "done_slots": sorted(self._done_slots),
                "seen_keys": {k: v for k, v in list(self._seen.items())[-400:]},
                "seen_text": {k: v for k, v in list(getattr(self, "_seen_text", {}).items())[-200:]},
            }), encoding="utf-8")
        except Exception:
            log.debug("could not save briefing state", exc_info=True)

    # ---------- what the last brief said (across days) ----------
    #
    # The daily state above forgets at midnight on purpose. What the last
    # brief SAID must not: the 20:00 market section is what the next 07:30
    # would otherwise repeat, and Friday's close what Saturday would.

    @staticmethod
    def _memory_path():
        from config import DB_PATH
        return DB_PATH.parent / "brief_memory.json"

    def _memory(self) -> dict:
        try:
            import json
            data = json.loads(self._memory_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _remember_brief(self, **kv) -> None:
        try:
            import json
            mem = self._memory()
            mem.update(kv)
            self._memory_path().write_text(json.dumps(mem), encoding="utf-8")
        except Exception:
            log.debug("could not save what the brief said", exc_info=True)

    @staticmethod
    def _brief_lines(written: str) -> list[str]:
        """The bullet lines of a written brief - what 'nothing new' is judged
        on. A brief with no bullets is judged as one line."""
        lines = [ln.strip() for ln in str(written or "").splitlines() if ln.strip()]
        bullets = [ln for ln in lines if ln.startswith("•")]
        return bullets or (["\n".join(lines)] if lines else [])

    def _market_due(self, now: dt.datetime) -> bool:
        """May this brief carry the market at all? Only on an NYSE trading day,
        and a session's close only once: a brief after the last one that
        carried the close (the 20:00 after the 16:15, the next morning's
        07:30, a whole weekend) has nothing new to say about it."""
        if not market_calendar.is_trading_day(now):
            return False
        state, session = market_calendar.session_state(now)
        if state == "closed" and self._memory().get("market_key") == f"closed:{session}":
            return False
        return True

    @staticmethod
    def _market_fingerprint(sections) -> list:
        """The index and holding moves, rounded so a cent of drift is not news."""
        fp = []
        for title, lines in sections or []:
            if title in ("Markets", "Yours"):
                for _spoken, written in lines:
                    fp.append(re.sub(r"(-?\d+\.\d+)%",
                                     lambda m: f"{round(float(m.group(1)) * 4) / 4:.2f}%", written))
        return fp

    def _drop_unchanged_market(self, sections, now: dt.datetime):
        """Mid-session, a second brief carries the market only if it moved."""
        state, session = market_calendar.session_state(now)
        mem = self._memory()
        if (state == "open" and mem.get("market_key") == f"open:{session}"
                and mem.get("market_fp") == self._market_fingerprint(sections)):
            return [(t, ls) for t, ls in sections if t not in MARKET_TITLES]
        return sections

    # ---------- lifecycle ----------

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="briefing")

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    @property
    def enabled(self) -> bool:
        return bool(config.get("briefing", "enabled", default=True))

    # ---------- the loop ----------

    async def _loop(self) -> None:
        await asyncio.sleep(30)              # let the app finish waking up
        while True:
            try:
                if self.enabled:
                    await self._maybe_brief()
                    await self._maybe_watch()
                    await self._maybe_warm_market()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("briefing tick failed")
            # Sleep to the next minute BOUNDARY. A flat sleep(60) after work
            # that takes 30-60s drifts, and a drifting clock is what stopped his
            # 12:30 brief being noticed at all.
            now_t = time.time()
            await asyncio.sleep(max(5.0, TICK_S - (now_t % TICK_S)))

    async def _maybe_warm_market(self) -> None:
        """Keep the market story warm by day, so "what's the market doing" is
        never the 16-second first call. Every half hour outside quiet hours;
        the story's own cache (35 min) makes the ask itself instant."""
        now = time.time()
        if now - getattr(self, "_last_story_warm", 0.0) < 1800 or _in_quiet_hours():
            return
        self._last_story_warm = now
        try:
            from market_intel import intel
            await intel.story()
        except Exception:
            log.debug("market story warm failed", exc_info=True)

    async def _maybe_brief(self) -> None:
        """Has a brief come due since the last look?

        NOT "is the clock reading exactly 12:30". That was the old test, and on
        2026-08-31 his 12:30 brief never arrived: the loop was alive - alerts
        went out at 12:35 and 12:46 - but it never OBSERVED the minute. The tick
        does its work and then sleeps 60s, and once the watch started reading and
        summarising articles that work took 30-60s, so the real period became 90
        to 120 seconds and every other minute went unseen. A schedule that has to
        be looked at during the right sixty seconds is a schedule that will
        eventually be missed.

        So a slot fires if it is PAST and has not been done today. `grace_minutes`
        bounds how late is still worth sending - a 12:30 brief at 12:47 is fine,
        at four o'clock it is history.
        """
        now = _now()
        times = config.get("briefing", "times", default=DEFAULT_TIMES) or DEFAULT_TIMES
        grace = float(config.get("briefing", "grace_minutes", default=25) or 25)
        today = now.strftime("%Y-%m-%d")
        due = None
        for slot in times:
            stamp = f"{today} {slot}"
            if stamp in self._done_slots:
                continue
            try:
                at = dt.datetime.combine(
                    now.date(), dt.datetime.strptime(str(slot), "%H:%M").time())
            except ValueError:
                continue
            late = (now - at).total_seconds() / 60.0
            if 0 <= late <= grace:
                due = (stamp, slot, late)
                break
            if late > grace:
                # missed it entirely (asleep, restarting, a long outage). Mark it
                # done so it cannot ambush him hours later.
                self._done_slots.add(stamp)
        if due is None:
            return
        stamp, slot, late = due
        self._done_slots.add(stamp)
        self._save_state()
        if len(self._done_slots) > 40:
            self._done_slots = set(list(self._done_slots)[-20:])
        if late > 1.5:
            log.info("brief for %s is %.0f min late - sending anyway", slot, late)
        if _in_quiet_hours(now):
            log.info("brief due at %s but it is quiet hours - holding", stamp)
            return
        # The market only on a trading day, and a session's close only once.
        market = self._market_due(now)
        # Composed once, shaped twice: sentences for the ear, bullets for the eye.
        sections = await self._sections(final=self.is_final_slot(slot, times),
                                        first=self.is_first_slot(slot, times),
                                        market=market)
        if market and isinstance(sections, list):
            sections = self._drop_unchanged_market(sections, now)
        text = await self.compose_brief(sections)
        written = await self.compose_brief_written(sections)
        # NOTHING NEW, NOTHING SENT. Saturday 10-31 and Sunday 11-01 each got
        # four briefs that said the same thing; "Nothing worth reporting" is
        # not a message either.
        lines = self._brief_lines(written)
        before = set(self._memory().get("last_lines") or [])
        if not sections or not text or not [ln for ln in lines if ln not in before]:
            log.info("brief for %s not sent: nothing new since the last one", stamp)
            return
        # ON SCREEN as well as in his ear. A brief read aloud at 07:30 is
        # gone by 07:31; the written form went only to his phone until
        # 2026-09-05. The HUD shows the same sections he would get there.
        try:
            from events import bus
            hour = now.hour
            title = ("Morning brief" if hour < 11 else "Midday brief" if hour < 15
                     else "Afternoon brief" if hour < 18 else "Evening brief")
            await bus.emit("brief", title=title, eyebrow="THE BRIEF",
                           sections=[{"title": t, "lines": [w for _s, w in lines_ if w]}
                                     for t, lines_ in sections if lines_],
                           gauges=self._gauges_of(sections))
        except Exception:
            log.debug("could not put the brief on screen", exc_info=True)
        r = await delivery.deliver(text, tier=BRIEF, key=f"brief:{stamp}",
                                   written=written)
        if str((r or {}).get("delivered") or "nothing") == "nothing":
            return                       # not said (budget, a test mute): it is not "the last brief"
        note_brief_told(getattr(self, "_picked_news", None) or [])
        self._picked_news = []
        remember = {"last_lines": lines[-60:], "last_brief_ts": time.time()}
        titles = {t for t, _l in sections} if isinstance(sections, list) else set()
        if titles & {"Markets", "Yours"}:
            state, session = market_calendar.session_state(now)
            remember.update(market_key=f"{state}:{session}",
                            market_fp=self._market_fingerprint(sections))
        self._remember_brief(**remember)

    async def _maybe_watch(self) -> None:
        """Two lanes, two clocks. Emergencies are not the same job as prices.

        He asked whether emergencies could be checked every five minutes without
        everything else running that often. They can, because the halves cost
        different things: the news sweep is 7 keyless RSS fetches (~6s), while the
        market half is Finnhub, which is rate-limited to 60 calls a minute and is
        pointless to poll between prints. Splitting them makes emergencies twice
        as fresh AND cuts the market calls in half.
        """
        now = time.time()
        news_gap = float(config.get("briefing", "emergency_minutes", default=5)) * 60
        # If the feed starts refusing us, slow down instead of hammering it. A
        # silent throttle would look exactly like a quiet news day, which is the
        # worst possible failure for something whose job is to notice emergencies.
        news_gap *= 1 + min(self._feed_fails, 5)
        market_gap = float(config.get("briefing", "watch_minutes", default=10)) * 60

        found: list[tuple[str, str, str]] = []
        ran = False
        if now - self._last_news >= news_gap:
            self._last_news = now
            ran = True
            found += await self.scan(news=True, market=False)
        if now - self._last_market >= market_gap:
            self._last_market = now
            ran = True
            found += await self.scan(news=False, market=True)
        if not ran:
            return

        if not self._primed:
            self._primed = True
            log.info("watch primed with %d item(s) already out there - none sent",
                     len(found))
            return
        for text, tier, key in found:
            await delivery.deliver(text, tier=tier, key=key)

    # ---------- the watch ----------

    async def scan(self, *, news: bool = True,
                   market: bool = True) -> list[tuple[str, str, str]]:
        """Everything that will not wait, as (text, tier, key).

        The halves are separable so the two lanes above can run at their own
        pace; called with no arguments it still does both, which is what
        /debug/brief and the gates use.
        """
        out: list[tuple[str, str, str]] = []
        if not news:
            return list(await self._market_moves()) if market else out
        max_age = float(config.get("briefing", "alert_max_age_minutes", default=180))
        fresh = await self._fresh_stories()
        # the stories he asked to be kept posted on (standing.story_hits): his
        # own request, so it goes to delivery directly like any standing watch
        try:
            import standing
            for text, key in await asyncio.to_thread(standing.story_hits, fresh):
                log.info("story watch fired: %s", text)
                await delivery.deliver(text, ALERT, key=key, subject="watch")
        except Exception:
            log.warning("the story watches could not be checked", exc_info=True)
        for story in fresh:
            tier, why = classify_news(story)
            if tier == NONE:
                # A story refused as a feature, trial, settlement, column... is
                # exactly what reached his phone as URGENT from 10-27 to 11-06,
                # so the refusal is kept in news_judged too - once per headline.
                if why.startswith("not breaking news"):
                    jk = str(story.get("headline") or "")[:80].lower()
                    junk = self.__dict__.setdefault("_junk_logged", {})
                    if jk and jk not in junk:
                        junk[jk] = time.time()
                        if len(junk) > 300:
                            for k in sorted(junk, key=junk.get)[:100]:
                                junk.pop(k, None)
                        _judged(story, "none", why)
                continue
            # A three-day-old story appearing in a feed is not breaking. Without
            # this, anything the feed happens to carry can wake him.
            age = story.get("age_minutes")
            if age is not None and age > max_age:
                continue
            head = str(story.get("headline") or "").strip()
            key = f"news:{head[:80].lower()}"
            # Exact key first, then the same event in different words. He was
            # told about one death twice: "Teen dies trying to rescue companion
            # after fall at Massachusetts Bay Transportation Authority train
            # station" in the afternoon brief, then two hours later "Massachusetts
            # teen who died trying to rescue girlfriend remembered for putting
            # others before himself". One event, two newsrooms, two pings.
            # _same_story already knew how to see that; it was only ever being
            # asked WITHIN a single sweep, never across them.
            if key in self._seen or self._seen_before(head, str(story.get("summary") or story.get("description") or "")):
                continue
            self._remember_seen(key)
            # EVERY DECISION, WITH ITS REASON AND THE TEXT THAT WAS JUDGED. Two
            # weeks of urgents could not be tuned afterwards because only the
            # spoken sentence survived (2026-10-26). Logged and kept 14 days.
            _judged(story, tier, why)
            if tier != URGENT:
                # WOULD HAVE BEEN AN ALERT: it waits for the next brief instead
                # (2026-11-07). Only local, current and dangerous goes now.
                self._hold_news(story, head, why)
                continue
            # Read the piece and say what happened. He asked for exactly this:
            # "is Jarvis reading through these like news articles and then
            # summarizing them into 1-2 sentences". If it cannot be read, the
            # headline still goes - an emergency is never dropped for want of
            # a summary.
            from newsroom import spoken_line, summarize
            said = await summarize(story)
            judged = dict(story)
            # READ IT, THEN JUDGE IT AGAIN. The tier above was decided on a
            # headline; the article is now open, and the summary often holds the
            # one fact the headline left out - "in Laconia, New Hampshire", "a
            # sweep that found no hazardous materials", "the outbreak has
            # ended". Each of those went to his phone as URGENT off its headline
            # (2026-09-10 to 13). If the read version is not an emergency, it
            # waits for the brief - and the story is already marked seen, so it
            # is not asked again.
            if said.get("summary"):
                judged["summary"] = str(said["summary"])
                tier2, why2 = classify_news(judged)
                _judged(judged, tier2, why2, stage="read")
                if tier2 != URGENT:
                    log.info("demoted after reading: %r - %s", head[:60], why2)
                    self._hold_news(judged, head, why2)
                    continue
                # the summary is what the next outlet's version is compared to
                self._seen_text[key] = str(said["summary"])[:300]
                if self._summary_seen_before(str(said["summary"]), key):
                    log.info("same event, another outlet: %r", head[:60])
                    continue
            # THE SECOND OPINION. The local model, at temperature 0, answers a
            # fixed set of questions about it; it can veto, never promote. If
            # it cannot answer at all, the story still goes - silently.
            import news_check
            check = await news_check.confirm(judged)
            verdict = check.get("verdict")
            _judged(judged, URGENT if verdict == news_check.CONFIRMED else
                    (ALERT if verdict == news_check.UNCONFIRMED else NOTABLE),
                    f"{verdict}: {check.get('why')}", stage="llm")
            if verdict == news_check.VETOED:
                log.info("the model vetoed an urgent: %r - %s", head[:60], check.get("why"))
                self._hold_news(judged, head, f"vetoed: {check.get('why')}")
                continue
            self._remember(said)
            out.append((spoken_line(said), URGENT if verdict == news_check.CONFIRMED else ALERT, key))
        # THE WEATHER SERVICE, in the same lane as the news. A tornado warning
        # for Southeast Middlesex is the purest local emergency there is, and
        # the desks carry it late if at all. Tiered like the news (nws.py);
        # a watch or advisory waits for the brief like any NOTABLE.
        try:
            import nws
            for text, tier, key in await nws.scan(self._seen):
                self._remember_seen(key)
                if tier in (ALERT, URGENT):
                    out.append((text, tier, key))
                else:
                    self._held.append({"kind": "weather", "text": text, "why": "weather"})
        except Exception:
            log.debug("weather service sweep failed", exc_info=True)
        if market:
            out.extend(await self._market_moves())
        self._forget_old()
        self._save_state()
        return out

    def _hold_news(self, story: dict, head: str, why: str) -> None:
        """Keep a story for the next brief - only if it is worth his morning.

        NOTABLE means "waits for the brief", not "belongs in the brief". The
        first real brief rolled up a Manchester United tribute to an officer
        killed on the A66 and a UMass football staff hire. A held item has to
        be near him, in his state, or carry national weight."""
        from significance import NATIONAL_WEIGHT, in_his_state, is_local
        near, _own = is_local(story)
        if near or in_his_state(story) or NATIONAL_WEIGHT.search(head) \
                or why.startswith("for the brief"):
            if not any(h.get("text") == head for h in self._held):
                self._held.append({"kind": "news", "text": head, "why": why})
                del self._held[:-20]

    @staticmethod
    def _same_story(a: str, b: str) -> bool:
        """One event, four newsrooms.

        A killing in Framingham came back from MetroWest, NBC Boston, WHDH and
        WCVB, all worded differently, and filled the brief on its own. Compare
        the significant words rather than the wording.
        """
        import re as _re
        stop = {"after", "with", "from", "that", "this", "says", "said", "over",
                "into", "amid", "police", "report", "reports", "man", "woman"}
        def words(t):
            return {w for w in _re.sub(r"[^a-z0-9 ]", " ", t.lower()).split()
                    if len(w) > 3 and w not in stop}
        wa, wb = words(a), words(b)
        if not wa or not wb:
            return False
        if len(wa & wb) / max(1, min(len(wa), len(wb))) >= 0.5:
            return True

        # Wording alone is not enough. "Man held without bail after deadly
        # assault in Framingham" and "Man admits to killing 33-year-old woman in
        # Framingham" share exactly one significant word, and are the same
        # killing. So: the same town plus a death on the same day is treated as
        # one story. Two unrelated deaths in Natick on one day is rare enough
        # that conflating them occasionally beats printing one event four times.
        from significance import FATALITY
        towns_a, towns_b = Briefing._towns_named(a), Briefing._towns_named(b)
        if towns_a & towns_b and FATALITY.search(a) and FATALITY.search(b):
            return True
        return False

    @staticmethod
    def _towns_named(text: str) -> set[str]:
        """Towns inside his radius that the text names (geo; the seen-keys are
        stored lower-case, so those are title-cased to be read at all)."""
        import geo
        t = str(text or "")
        if t and not any(c.isupper() for c in t):
            t = t.title()
        try:
            return {f.town.name for f in geo.find_towns(t) if geo.within_radius(f.miles)}
        except Exception:
            return set()

    def _dedupe(self, stories: list[dict]) -> list[dict]:
        kept: list[dict] = []
        for s in stories:
            head = str(s.get("headline") or "")
            if not head:
                continue
            if any(self._same_story(head, str(k.get("headline") or "")) for k in kept):
                continue
            kept.append(s)
        return kept

    async def _fresh_stories(self) -> list[dict]:
        from tools.news_tools import get_breaking_news, get_news
        stories: list[dict] = []
        # The national wire is ALWAYS read, even on local-only. An earlier version
        # skipped it to save the call, which quietly closed the one door he asked
        # to keep open: "the absolute emergencies from other places". A national
        # emergency he never fetches is one he never hears about. The classifier
        # throws away everything that is not one - which, measured on two live
        # wires, was all 110 stories.
        try:
            national = await get_breaking_news(count=8)
            stories += (national.get("items") or national.get("latest") or [])
        except Exception:
            log.debug("national scan failed", exc_info=True)
        # DIRECT publisher feeds, not a Google News search. This is not a
        # preference: a search feed returns news.google.com redirect links, which
        # are JavaScript interstitials - fetching one gives 0 characters. Nothing
        # can be read, summarised, or opened from them, so every local story
        # arrived as a bare headline no matter what the summariser did.
        for topic in config.get("briefing", "local_topics",
                                default=["local", "towns"]) or []:
            try:
                local = await get_news(topic=str(topic), count=8)
                # Provenance beats parsing. A story off WCVB or Natick Patch IS
                # local, whatever words it happens to contain - and a place name
                # alone is poor evidence, since the national wire is BBC and Sky
                # and England has a Boston, a Cambridge and a Worcester too.
                for it in (local.get("items") or []):
                    it["_local_feed"] = True
                stories += (local.get("items") or [])
            except Exception:
                log.debug("local scan failed for %s", topic, exc_info=True)
        # A named-subject search still catches anything the desks missed; its
        # links are unreadable, so these can only ever be headlines.
        for place in config.get("briefing", "local_places", default=[]) or []:
            try:
                found = await get_news(query=str(place), count=3)
                stories += (found.get("items") or [])
            except Exception:
                log.debug("local search failed for %s", place, exc_info=True)

        # A sweep that returns nothing is a sweep that found nothing OR a feed
        # that has started refusing us, and from here those look identical. Both
        # are answered the same way - check less often for a while - because
        # hammering a throttling feed every five minutes is how a throttle
        # becomes a block, and a blocked feed reads as a permanently quiet world.
        if stories:
            if self._feed_fails:
                log.info("news feed answering again after %d empty sweep(s)",
                         self._feed_fails)
            self._feed_fails = 0
        else:
            self._feed_fails += 1
            log.warning("news sweep came back empty (%d in a row) - backing off",
                        self._feed_fails)
        return self._dedupe(stories)

    @staticmethod
    def _market_open() -> bool:
        """Is the US market actually trading?

        Finnhub keeps the last session's percent after the close, so a Friday
        -6% on NVDA looked like a fresh -6% every hour until Monday - about 48
        Telegram alerts across a weekend, and ALERT is not suppressed by quiet
        hours. The key also carried the hour, so each one looked new.
        """
        # ...and an exchange holiday is a Friday-close weekend in the middle of
        # the week (market_calendar: the NYSE closures for 2026-2027).
        return market_calendar.is_open(_now())     # his machine runs on ET

    async def _market_moves(self) -> list[tuple[str, str, str]]:
        if not self._market_open():
            return []          # a closed market has no news, only stale numbers
        from tools.market_tools import get_market_movers, get_watchlist
        out: list[tuple[str, str, str]] = []
        held = set(config.get("markets", "watchlist", default=[]) or [])
        try:
            mine = await get_watchlist()
            for row in (mine.get("stocks") or []):
                tier, why = classify_market(symbol=row["symbol"],
                                            percent=row.get("percent") or 0,
                                            held=row["symbol"] in held)
                key = f"move:{row['symbol']}:{_now():%Y-%m-%d}"
                if tier == NONE or key in self._seen:
                    continue
                self._remember_seen(key)
                from analyst import display_name
                name = display_name(row.get("symbol"), row.get("name"))
                pct = abs(row.get("percent") or 0)
                way = "up" if (row.get("percent") or 0) > 0 else "down"
                line = f"{name} is {way} {pct:.2f}% at {row.get('price')} dollars."
                if tier in (ALERT, URGENT):
                    # HIS WATCHLIST, KEPT - BUT QUIETLY (2026-11-07): never
                    # above ALERT, so a price never sounds or gets chased.
                    line += await move_reason(row.get("symbol"), name)
                    out.append((line, ALERT, key))
                # a smaller move is NOT held: every brief already lists his
                # holdings, so holding it printed the same line twice
        except Exception:
            log.debug("watchlist scan failed", exc_info=True)
        try:
            movers = await get_market_movers()
            for m in (movers.get("markets") or []):
                tier, _ = classify_market(symbol=m["symbol"],
                                          percent=m.get("percent") or 0, is_index=True)
                key = f"index:{m['symbol']}:{_now():%Y-%m-%d}"
                if tier in (ALERT, URGENT) and key not in self._seen:
                    self._remember_seen(key)
                    pct = m.get("percent") or 0
                    way = "up" if pct >= 0 else "down"
                    out.append((f"{m['name']} is {way} {abs(pct):.2f}% today.",
                                ALERT, key))
        except Exception:
            log.debug("index scan failed", exc_info=True)
        return out

    def _forget_old(self) -> None:
        # Three days, not twelve hours: the thwarted-plot story came round again
        # the next day off a different desk and was sent a second time.
        cutoff = time.time() - 72 * 3600
        self._seen = {k: v for k, v in self._seen.items() if v > cutoff}

    # ---------- the brief ----------

    # ---------- the brief ----------
    #
    # Built ONCE as sections, rendered TWICE. He got a 300-word paragraph on his
    # phone and said: "way too cluttered and not easy to read at all. I should get
    # clear and concise bullet points!" He was right, and the cause was structural:
    # one string was written to be SPOKEN and then sent verbatim to Telegram.
    # Speech wants flowing sentences; a phone wants short lines you can scan. The
    # same text cannot be both, so it is no longer asked to be.

    def _seen_before(self, headline: str, body: str = "") -> bool:
        """Has he already been told this, however it was worded last time?
        Headline against the headlines he was told; body against the summaries."""
        for key in self._seen:
            if not key.startswith("news:"):
                continue
            if self._same_story(headline, key[5:]):
                return True
        if body:
            return self._summary_seen_before(body, "")
        return False

    def _summary_seen_before(self, body: str, own_key: str) -> bool:
        """The same event by what the articles SAY: a town and a death in both,
        or half the significant words shared. Only against what was sent in
        the last twelve hours; a second fire in the same town a week later is
        a second fire."""
        cutoff = time.time() - 12 * 3600
        for key, text in getattr(self, "_seen_text", {}).items():
            if key == own_key or not text or self._seen.get(key, 0) < cutoff:
                continue
            if self._same_story(body, text):
                return True
        return False

    @staticmethod
    def _remember_all(items: list) -> None:
        """Remember every story in the brief, in the order he heard them."""
        rows = [{"headline": i.get("headline"), "url": i.get("url"),
                 "source": i.get("source"), "when": i.get("when"),
                 "age_minutes": i.get("age_minutes")}
                for i in items if i.get("url")]
        if not rows:
            return
        try:
            from lastseen import last_seen
            last_seen.note_result({"items": rows})
        except Exception:
            log.debug("could not remember the brief's links", exc_info=True)

    @staticmethod
    def _remember(said: dict) -> None:
        """Keep the link behind a proactive item, so "give me the article" works.

        Everything he is told unprompted is a thing he can ask about next, and
        without this the subject of "it" is whatever he last ASKED for - never
        what JARVIS last volunteered.
        """
        url = str(said.get("url") or "")
        if not url:
            return
        try:
            from lastseen import last_seen
            last_seen.note_result({"items": [{
                "headline": said.get("headline"), "url": url,
                "source": said.get("source"), "when": said.get("when"),
                "age_minutes": said.get("age_minutes")}]})
        except Exception:
            log.debug("could not remember the link", exc_info=True)

    @staticmethod
    def _tidy(headline: str) -> str:
        """A headline as it should appear, not as the CMS emitted it.

        Real examples from his brief: a poll headline ending "Democratic Primary -"
        rendered as "Primary -;" once punctuation was appended, and several arrive
        with trailing dashes, pipes or the outlet's own name.
        """
        # One implementation of "how a headline should read", shared with the
        # summariser. Aggregated feeds append the outlet - "...found guilty? |
        # Hindustan Times" - and then we appended it again, so the roll-up was
        # telling him the source twice in one line.
        from newsroom import _clean_headline
        return _clean_headline(headline)

    @staticmethod
    def _pct(value) -> tuple[str, str]:
        """(spoken, written) for one percentage.

        They differ on purpose. A screen wants "-4.58%", which is scannable in a
        column; a voice reading that says "minus four point five eight percent"
        and sounds like a machine. The first version of this shared one string
        and the spoken brief inherited the screen's minus signs and separators.
        """
        v = float(value or 0)
        return (f"{'up' if v >= 0 else 'down'} {abs(v):.2f}%",
                f"{'+' if v >= 0 else '-'}{abs(v):.2f}%")

    async def _weather_lines(self) -> list[tuple[str, str]]:
        """'67 and clear in Framingham, high of 78, low 55, 20 percent chance of rain'
        - and any weather-service watch or advisory that was held for the brief."""
        lines: list[tuple[str, str]] = []
        try:
            from tools.weather import get_weather
            w = await get_weather()
            now, day = (w or {}).get("now") or {}, (w or {}).get("today") or {}
            if now.get("temp") is not None:
                where = str(w.get("location") or "").split(",")[0].strip()
                said = f"{now['temp']} and {now.get('conditions', 'unsettled')}"
                if where:
                    said += f" in {where}"
                if day.get("high") is not None:
                    said += f", high of {day['high']}, low {day.get('low')}"
                rain = day.get("rain_chance")
                if rain is not None and float(rain) >= 20:
                    said += f", {int(rain)} percent chance of rain"
                lines.append((said, said))
        except Exception:
            log.debug("brief: weather failed", exc_info=True)
        held = [h for h in self._held if h.get("kind") == "weather"]
        if held:
            self._held = [h for h in self._held if h.get("kind") != "weather"]
            lines += [(h["text"], h["text"]) for h in held[-2:]]
        return lines

    def _today_lines(self) -> list[tuple[str, str]]:
        """One-off reminders due today, for the morning: 'dentist at 4 PM'.

        Not his RECURRING ones. Every morning brief from 10-27 to 11-06 recited
        "take my supplements at 7 PM; wear my retainers at 9 PM", which he set
        himself and which announce themselves at seven and nine anyway."""
        try:
            from tasks.scheduler import scheduler
            today = _now().strftime("%Y-%m-%d")
            out = []
            for r in scheduler.list_pending():
                due = str(r.get("due") or "")
                if not due.startswith(today):
                    continue
                if str(r.get("recurrence") or "none").lower() not in ("", "none"):
                    continue
                hhmm = due[11:16]
                try:
                    t = dt.datetime.strptime(hhmm, "%H:%M")
                    when = t.strftime("%I:%M %p").lstrip("0").replace(":00", "")
                except ValueError:
                    when = hhmm
                text = str(r.get("text") or "").strip()
                out.append((f"{text} at {when}", f"{when} - {text}"))
            # ...and the day's calendar, as the phone last sent it.
            try:
                from tools import phone as _phone
                out.extend(_phone.today_lines())
            except Exception:
                log.debug("brief: phone calendar failed", exc_info=True)
            return out[:5]
        except Exception:
            log.debug("brief: reminders failed", exc_info=True)
            return []

    async def _scanner_lines(self, since_ts: float) -> list[tuple[str, str]]:
        """The scanner desk's line for the morning, if the desk exists.

        `scanner_desk` is another piece of work (sidecar/scanner_desk.py,
        `brief_line(since_ts)`); until it ships, or if it raises, returns
        nothing usable or takes too long, the brief goes out without it. A sync
        brief_line runs off the loop so it cannot stall the briefing."""
        try:
            import importlib
            desk = importlib.import_module("scanner_desk")
        except Exception:
            return []                           # not built yet, or broken on import
        fn = getattr(desk, "brief_line", None)
        if not callable(fn):
            return []
        try:
            if asyncio.iscoroutinefunction(fn):
                res = await asyncio.wait_for(fn(since_ts), timeout=8.0)
            else:
                res = await asyncio.wait_for(asyncio.to_thread(fn, since_ts), timeout=8.0)
                if asyncio.iscoroutine(res):
                    res = await asyncio.wait_for(res, timeout=8.0)
        except Exception:
            log.info("brief: the scanner desk had nothing usable", exc_info=True)
            return []
        if isinstance(res, (tuple, list)) and len(res) == 2 and all(isinstance(x, str) for x in res):
            said, shown = res[0].strip(), res[1].strip()
            return [(said, shown or said)] if said else []
        line = res.strip() if isinstance(res, str) else ""
        return [(line, line)] if line else []

    async def _sections(self, final: bool = False, first: bool = False,
                        market: bool = True) -> list[tuple[str, list[tuple[str, str]]]]:
        """The brief as titled groups, each line held as (spoken, written).

        `final` is the last brief of the day, the only one that carries general
        news; `first` is the morning one, which opens with the weather and the
        day's one-off reminders and is the only one that carries the week's
        earnings and the scanner desk. `market` False leaves out the whole
        market group (a weekend, a holiday, a close already told).

        The single source of truth for both renderings, so the phone and the
        voice can never disagree, and so the market and news calls happen once.
        """
        from analyst import display_name
        from tools.market_tools import get_market_movers, get_watchlist
        out: list[tuple[str, list[tuple[str, str]]]] = []

        # THE MORNING OPENS WITH THE DAY. Weather first thing, then what he has
        # on; a held weather-service advisory rides in whichever brief is next.
        weather = await self._weather_lines() if (first or any(
            h.get("kind") == "weather" for h in self._held)) else []
        if weather:
            out.append(("Weather", weather))
        if first:
            today = self._today_lines()
            if today:
                out.append(("Today", today))
            # ...and how he himself did yesterday, in one sentence. His ask
            # (2026-09-18): regressions should surface without anyone reading
            # the log.
            try:
                import self_report
                me = self_report.lines()
                if me:
                    out.append(("Yesterday", me))
            except Exception:
                log.debug("brief: self report failed", exc_info=True)
            # ...and his body against his own normal, only when something is
            # off (E.V., 2026-12-03). Nothing at all on a normal day.
            try:
                import body
                mine = body.lines()
                if mine:
                    out.append(("Body", mine))
            except Exception:
                log.debug("brief: body check-in failed", exc_info=True)
            # ...and what the scanner heard since the last brief, if that desk
            # exists. Optional by construction: it can never break a brief.
            last = float(self._memory().get("last_brief_ts") or 0.0)
            since = max(last, time.time() - 24 * 3600) if last else time.time() - 12 * 3600
            heard = await self._scanner_lines(since)
            if heard:
                out.append(("Scanner", heard))

        if market:
            out += await self._market_sections(first, display_name, get_market_movers, get_watchlist)
        return await self._news_sections(out, final)

    async def _market_sections(self, first, display_name, get_market_movers,
                               get_watchlist) -> list[tuple[str, list[tuple[str, str]]]]:
        """Markets, his holdings, the analysts' take and the market story -
        carried together or not at all."""
        out: list[tuple[str, list[tuple[str, str]]]] = []
        try:
            movers = await get_market_movers()
            rows = movers.get("markets") or []
            if rows:
                said, shown = [], []
                for m in rows:
                    name = display_name(m.get("symbol"), m.get("name"))
                    spoken, written = self._pct(m.get("percent"))
                    said.append(f"{name} {spoken}")
                    shown.append(f"{name} {written}")
                gap = movers.get("missing") or []
                if gap:
                    # Say what is absent. Reporting one index as though it were
                    # the market is how a brief becomes misleading rather than
                    # merely short.
                    said.append(f"no data for {', '.join(gap)}")
                    shown.append(f"(no data: {', '.join(gap)})")
                out.append(("Markets", [("; ".join(said), " · ".join(shown))]))
                # the numbers themselves, for the HUD's gauges row
                self._last_gauges = [{"name": display_name(m.get("symbol"), m.get("name")),
                                      "percent": float(m.get("percent") or 0)} for m in rows]
        except Exception:
            log.debug("brief: markets failed", exc_info=True)

        try:
            mine = await get_watchlist()
            rows = mine.get("stocks") or []
            if rows:
                lines = []
                for r in rows[:5]:
                    name = display_name(r.get("symbol"), r.get("name"))
                    spoken, written = self._pct(r.get("percent"))
                    lines.append((f"{name} {spoken}", f"{name} {written}"))
                gap = mine.get("missing") or []
                if gap:
                    note = ("couldn't reach " + ", ".join(gap))
                    lines.append((note, f"({note})"))
                out.append(("Yours", lines))
        except Exception:
            log.debug("brief: watchlist failed", exc_info=True)

        # The judgement, which is the half he actually asked for. Already prose,
        # so it reads and speaks the same way.
        try:
            from analyst import analyst
            rows = await analyst.take()
            if rows:
                out.append(("Worth a look", [(r["line"], r["line"]) for r in rows[:2]]))
        except Exception:
            log.debug("brief: market take failed", exc_info=True)

        # THE INTELLIGENT HALF. His instruction, 2026-09-05: "he mentions stocks
        # now but I need more intelligent info". What is moving the market and
        # why, from the desks he would trust; what the experts are saying; and
        # what reports this week - that last one in the first brief of the day
        # only, because the week's calendar does not change by the afternoon.
        try:
            from market_intel import intel
            for title, lines in await intel.brief_sections():
                if title == "Ahead" and not first:
                    continue
                out.append((title, lines))
        except Exception:
            log.debug("brief: market intelligence failed", exc_info=True)
        return out

    async def _news_sections(self, out: list, final: bool) -> list:
        """General news for the night brief, and what was held back from his
        phone for whichever brief comes next."""
        # NEWS BELONGS TO THE LAST BRIEF OF THE DAY. His instruction, 2026-09-05:
        # by day he wants only local and national emergencies, and "for his
        # nightly brief (last of the day) he can tell me general news so that
        # I'm still informed that way". So the midday briefs carry no general
        # news, and the night brief carries the news of the day - GENERAL news,
        # ranked, not only what would have interrupted him.
        mode = str(config.get("briefing", "news_in_briefs", default="last")).lower()
        want_news = mode == "all" or (mode == "last" and final)
        if want_news:
            count = int(config.get("briefing", "night_news_count", default=5)) if final else 3
            # NOT THE SAME STORY TWO NIGHTS RUNNING. "Framingham house fire
            # displaces 3" led the night brief on 2026-11-10 and again on
            # 11-11: a story stays in a publisher's feed for days, and nothing
            # remembered that it had been told.
            told, sent_text = brief_told(), briefs_sent_text()
            fresh = [s for s in await self._fresh_stories() if not already_briefed(s, told, sent_text)]
            picked = self.rank_for_brief(fresh, count)
            # The brief says what happened, not what was printed.
            news: list[tuple[str, str]] = []
            if picked:
                from newsroom import summarize_all
                said_all = await summarize_all(picked, limit=count)
                # ONE call with all of them. note_result REPLACES the link list, so
                # calling it per story in a loop left only the last one - and "give
                # me the article" opened story three whatever he asked for.
                self._remember_all(said_all)
                # told only once the brief is really DELIVERED (_maybe_brief):
                # composing one to look at (/debug/brief) must not hide its
                # stories from the brief he actually gets tonight
                self._picked_news = list(picked)
                for said in said_all:
                    body = said.get("summary") or said.get("headline") or ""
                    src = said.get("source") or "the news"
                    line = f"{body.rstrip(' .')} ({src})"
                    news.append((line, line))
            if news:
                out.append(("News", news))
        # WHAT WAS HELD BACK FROM HIS PHONE rides in the NEXT brief, whichever
        # one that is (2026-11-07): what would once have been an ALERT is no
        # longer sent on its own, so it must not then wait until 20:00 either.
        held = [h for h in self._held if h.get("kind") == "news"]
        if held:
            self._held = [h for h in self._held if h.get("kind") != "news"]
            extra = [self._tidy(h["text"]) for h in held[-HELD_IN_BRIEF:]]
            if any(extra):
                out.append(("Also", [(e, e) for e in extra if e]))
        return out

    def _gauges_of(self, sections) -> list[dict]:
        """The index moves as numbers, for the HUD - recorded when the Markets
        section was built, so the screen and the voice cannot disagree."""
        titles = {t for t, _l in (sections or [])}
        return list(getattr(self, "_last_gauges", []) or []) if "Markets" in titles else []

    @staticmethod
    def is_final_slot(slot, times) -> bool:
        """Is this the last brief of the day - the one that carries the news?"""
        def minutes(s) -> int:
            try:
                t = dt.datetime.strptime(str(s), "%H:%M").time()
                return t.hour * 60 + t.minute
            except ValueError:
                return -1
        valid = [s for s in (times or []) if minutes(s) >= 0]
        return bool(valid) and str(slot) == str(max(valid, key=minutes))

    @staticmethod
    def is_first_slot(slot, times) -> bool:
        """Is this the morning brief - the one that carries the week ahead?"""
        def minutes(s) -> int:
            try:
                t = dt.datetime.strptime(str(s), "%H:%M").time()
                return t.hour * 60 + t.minute
            except ValueError:
                return -1
        valid = [s for s in (times or []) if minutes(s) >= 0]
        return bool(valid) and str(slot) == str(min(valid, key=minutes))

    # WHAT MAKES A STORY WORTH HIS EVENING (2026-11-12, his yes to a rework).
    # The old order was buckets: anything off one of his desks was "near him",
    # so a 1914 cent at auction and a Patriots locker-room story led the night
    # brief while the Nvidia chief's resignation (a company he owns), a deadly
    # building collapse and a missing Needham teenager came last - and a
    # two-day-old story led because it had once been an alarm. A story now
    # earns its place: something happened, it is his town or his country or
    # his money, and it happened today.
    _HARD_NEWS = re.compile(
        r"\b(?:dead|deadly|dies|died|killed|kills|fatal\w*|shooting|shot|stabb\w+|collapse[sd]?|explosion|"
        r"fire|crash\w*|missing|search(?:es|ing)? for|rescue[sd]?|evacuat\w+|outage|storm|snow|flood\w*|"
        r"tornado|hurricane|earthquake|attack\w*|arrest\w*|charged|guilty|convicted|resign\w*|ousted|"
        r"lawsuit|recall\w*|hostage|spy\w*|spying|scandal|bann?(?:s|ed|ing)|closure|shut ?down|emergency|"
        r"gas leak|hazmat|amber alert|lockdown|lowest in|highest in|record (?:low|high))\b", re.I)
    _CIVIC = re.compile(r"\b(?:senate|house (?:passes|votes|approves)|governor|legislature|mayor|city council|"
                        r"select board|town meeting|bill|budget|tax(?:es)?|mbta|commuter rail|school committee)\b", re.I)
    _SOFT_NEWS = re.compile(
        r"\b(?:patriots|red sox|celtics|bruins|nfl|nba|mlb|nhl|playoffs?|touchdown|quarterback|locker room|"
        r"sprinter|signs nli|takeaways|roster|draft pick|auction|luster|library|weekend hours|fundraiser|ribbon.cutting|craft fair|concert|exhibit|celebrat\w+|honou?rs|"
        r"ceremony|parade|luncheon|health guide|gift guide|debuts?|grand opening|recipes?|horoscope|podcast|"
        r"picks for|best books|checkout trick|giveaway|contest|festival|obituar\w+|educator honor|"
        r"opens up about|weird symptom)\b", re.I)
    _WIRES = ("cbs", "bbc", "npr", "ap", "associated press", "reuters", "abc", "nbc news", "pbs", "sky")

    def news_score(self, st: dict) -> tuple[int, list[str]]:
        """(score, why) for one story in the night brief. Higher is told first."""
        from significance import NATIONAL_WEIGHT, _classify_news_full, _is_obituary, _text_of, is_local, places
        import geo
        text = _text_of(st)
        head = str(st.get("headline") or "")
        tier, why = _classify_news_full(st)
        score, said = 0, []

        def add(n: int, what: str) -> None:
            nonlocal score
            score += n
            said.append(f"{what} {n:+d}")
        if tier in (URGENT, ALERT):
            add(5, "an alarm")
        hard = bool(self._HARD_NEWS.search(head))
        if hard:
            add(3, "something happened")
        national = bool(NATIONAL_WEIGHT.search(text))
        if national:
            add(3, "national weight")
        elif self._CIVIC.search(head):
            add(2, "civic")
        colour = why in ("local routine", "local colour")
        try:
            inside = [f for f in places(st) if geo.within_radius(f.miles)]
        except Exception:
            inside = []
        if inside and not colour:
            _near, own = is_local(st)
            add(4 if own else 3, "names a town of his")
        if colour:
            add(-2, "local colour")
        if self._holding_in(head):
            add(3, "a company he owns")
        src = str(st.get("source") or "").lower()
        if hard and src.startswith(self._WIRES):
            add(1, "the wire")
        if self._SOFT_NEWS.search(head):
            add(-5, "sport or soft")
        elif ("death" in why or _is_obituary(text)) and not inside and not hard and not national:
            add(-4, "an obituary or far-off illness")
        if re.match(r"\s*['\"‘“]?(?:here'?s (?:how|what|why)|what to know|how does|witness describes|"
                    r"takeaways|\d+ things)", head, re.I):
            add(-1, "an explainer, not the event")
        age = st.get("age_minutes")
        if isinstance(age, (int, float)):
            if age <= 720:
                add(1, "today")
            elif age > 4320:
                add(-6, "three days old")
            elif age > 2160:
                add(-3, "a day and a half old")
        return score, said

    @staticmethod
    def _holding_in(head: str) -> bool:
        try:
            from analyst import display_name
            names = [display_name(sym) for sym in (config.get("markets", "watchlist", default=[]) or [])]
        except Exception:
            names = []
        low = (head or "").lower()
        return any(n and len(n.split()[0]) >= 4 and re.search(rf"\b{re.escape(n.split()[0].lower())}\b", low)
                   for n in names)

    def rank_for_brief(self, stories: list[dict], count: int) -> list[dict]:
        """The day's news, in the order he would want to hear it: scored
        (news_score), the same story told once, and never all from one side -
        at most three in five off his local desks, at most three off the
        wire, while the other side has anything left to say."""
        import standing
        scored = []
        for n, st in enumerate(stories):
            sc, why = self.news_score(st)
            age = st.get("age_minutes")
            scored.append((-sc, age if isinstance(age, (int, float)) else 1e9, n, st, why))
        scored.sort(key=lambda x: x[:3])
        want = max(1, count)
        side_cap = max(1, (want * 3 + 4) // 5)
        seen: list[tuple[str, set]] = []
        picked: list[dict] = []
        passed: list[dict] = []
        sides = {True: 0, False: 0}
        for _neg, _age, _n, st, why in scored:
            head = self._tidy(st.get("headline"))
            if not head:
                continue
            words = set(standing.story_words(head))
            if any(head.lower() == h or self._same_story(head, h) or len(words & w) >= 3 for h, w in seen):
                continue
            seen.append((head.lower(), words))
            # "his side" is his ground: one of his desks, or a town of his by name
            local = bool(st.get("_local_feed")) or any(w.startswith("names a town of his") for w in why)
            if sides[local] >= side_cap:
                passed.append(st)          # its side has had its share: only if the other runs dry
                continue
            sides[local] += 1
            st["_rank_why"] = ", ".join(why)
            picked.append(st)
            if len(picked) >= want:
                break
        return (picked + passed)[:want]

    async def compose_brief(self, sections=None) -> str:
        """The spoken brief: flowing sentences, because he is hearing it.

        Pass `sections` to render a brief already built. Building it twice would
        double every market and news call AND silently disagree with itself: the
        held roll-up is consumed on the first build, so the second rendering would
        be missing the "Also" group he had just been read.
        """
        sections = await self._sections() if sections is None else sections
        if not sections:
            return "Nothing worth reporting, sir."
        parts = []
        for title, lines in sections:
            if not lines:
                continue
            body = "; ".join(spoken.rstrip(" .") for spoken, _written in lines)
            parts.append(f"{title}: {body}.")
        import re as _re
        return _re.sub(r"\.\.+", ".", " ".join(parts)) or "Nothing worth reporting, sir."

    async def compose_brief_written(self, sections=None) -> str:
        """The same brief for a screen: headed groups of one-line bullets.

        Deliberately plain text - no Markdown. Telegram would need every dash,
        dot and parenthesis in a news headline escaped, and one missed character
        makes the whole message fail to send rather than merely look wrong.
        """
        sections = await self._sections() if sections is None else sections
        if not sections:
            return "Nothing worth reporting, sir."
        blocks = []
        for title, lines in sections:
            if not lines:
                continue
            body = "\n".join(f"\u2022 {written.rstrip(' .')}"
                             for _spoken, written in lines)
            blocks.append(f"{title.upper()}\n{body}")
        return "\n\n".join(blocks)


briefing = Briefing()
