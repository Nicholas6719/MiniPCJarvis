"""The audit of 2026-12-11: the one real fire in his own town that week, and
everything that went wrong around it.

17:27 Framingham Fire dispatched "Report of a possible fire. 8 Mellon Street.
Engine three..." The rules did not read it as a fire; the hourly ceiling,
filled by busy-spell counts, recordings and updates, refused it; and a quiet
call refused by the ceiling was never tried again. The fire split into five
incidents, so the URGENT at 17:40 had no address, and his Telegram questions
("Where is it", "Get me a location", "let me know when the fire is out") went
to the general model, which gave him the wrong address twice.

This gate holds each fix, offline, on its own temp database:
  * delivery: a message the ceiling held is not "said recently"; emergency
    mode's local calls have a ceiling of their own;
  * the desk: a held call waits for room and goes out, saying it was held;
  * the rules: the five missed lines of the month are read, and nothing else
    of 33,505 real transcripts changed (replayed when written);
  * merging: words go to the named call, not a wordless busy spell;
  * updates sound only when the call itself did, two at most;
  * his questions reach the call, and a follow is answered when it ends.
"""
import asyncio
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["JARVIS_DB"] = os.path.join(tempfile.mkdtemp(), "scanner_audit.db")

from config import config  # noqa: E402
import delivery as DV  # noqa: E402
import notify_policy as NP  # noqa: E402
import scanner_desk as SD  # noqa: E402
from scanner import rules  # noqa: E402
from scanner import store as S  # noqa: E402

FAILS: list[str] = []


def check(name, ok, got=None):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"   got: {got!r}"))
    if not ok:
        FAILS.append(name)


ALERT, URGENT, FYI = DV.ALERT, DV.URGENT, SD.FYI


def delivery_side() -> None:
    print("\n-- delivery: held is not said, and the local calls have their own room --")
    d = DV.delivery
    saved = (list(d._sent), list(d._quiet_sent), list(d._local_sent), dict(d._last))
    try:
        cap = int(config.get("proactive", "max_local_per_hour", default=NP.DEFAULT_LOCAL_PER_HOUR))
        d._local_sent[:] = [time.time()] * cap
        r = asyncio.run(d._deliver("Framingham Fire - a full fire response at 8 Mellon St", ALERT,
                                   key="scanner-local:9001", subject="scanner-local: a fire - Framingham"))
        check("a local call over its ceiling is refused for the budget", r.get("why") == "hourly message budget spent", r)
        check("...and NOT remembered as said: it can go the moment there is room",
              "scanner-local:9001" not in d._last, list(d._last)[-3:])
        d._local_sent.clear()
        # the test mute stops it short of any speaker or phone: reaching the
        # mute at all proves it was not refused as a repeat
        d.mute_until = time.time() + 60
        r2 = asyncio.run(d._deliver("Framingham Fire - a full fire response at 8 Mellon St", ALERT,
                                    key="scanner-local:9001", subject="scanner-local: a fire - Framingham"))
        check("...so the retry is not refused as 'said recently'", r2.get("why") == "muted for a test", r2)
        check("a test mute holds a message without marking it said", "scanner-local:9001" not in d._last)
        d.mute_until = 0.0

        qcap = int(config.get("proactive", "max_quiet_per_hour", default=NP.DEFAULT_QUIET_PER_HOUR))
        d._quiet_sent[:] = [time.time()] * qcap
        d._local_sent.clear()
        check("a full quiet feed (counts, recordings, quiet calls) leaves room for a call in his town",
              d.has_budget(ALERT, "scanner_fyi") is False and d.has_budget(ALERT, "scanner_local") is True)
        d.note_sent("scanner_local")
        check("...a local call is charged to its own ceiling",
              len(d._local_sent) == 1 and len(d._quiet_sent) == qcap)
    finally:
        d.mute_until = 0.0
        d._sent[:], d._quiet_sent[:], d._local_sent[:] = saved[0], saved[1], saved[2]
        d._last = saved[3]


def the_rules() -> None:
    print("\n-- the rules: the month's five missed lines, and nothing else --")
    read = lambda t, town="Framingham": rules.read(t, town)  # noqa: E731
    r = read("Report of a possible fire. 8 Mellon Street. Engine three. Engine one. Ladder three. Card two.")
    check("'Report of a possible fire. 8 Mellon Street' is a reported structure fire", "structure_fire" in r.types, r.types)
    check("...at 8 Mellon St", "Mellon" in (r.address or ""), r.address)
    r = read("Red C one, Larry 3, Cart 2, Reporter Fire, Mario. Entonces five, entonces three, resting one, ladder three")
    check("Parakeet's 'Reporter Fire' too", "structure_fire" in r.types, r.types)
    r = read("Uh, to the rear. Looks like we might have our extension into the attic.")
    check("'extension into the attic' is a working fire", "working_fire" in r.types, r.types)
    r = read("Somebody with a knife chasing them around.", "Wellesley")
    check("'Somebody with a knife chasing them around' is an armed person", "armed_person" in r.types, r.types)
    r = read("C I is not sure uh he was holding a knife, but they're running away from him.", "Wellesley")
    check("'he was holding a knife' too", "armed_person" in r.types, r.types)
    for t in ("Report of a fire alarm at 12 Main Street", "Engine 2 respond for a reported fire alarm activation",
              "We have a report of a firearm found in the car", "Report of a fire hydrant knocked over",
              "Fire alarm sounding at the high school", "He was holding the door for them"):
        rr = read(t)
        check(f"not a fire or a weapon: {t!r}",
              not set(rr.types) & {"structure_fire", "working_fire", "armed_person"}, rr.types)
    print("\n-- one unit standing down is not the call ending --")
    for t in ("Hey one, stand down.", "Sir, you can stand down. I probably would get the squirrel out",
              "Now you can stand down A2's right behind us"):
        check(f"{t!r} does not close the call", not read(t).resolved)
    for t in ("All units stand down, the caller says it was a false report", "Everyone can stand down."):
        check(f"{t!r} does", read(t).resolved)
    check("knockdown still closes it", read("Ball fire knockdown, second floor").resolved)
    print("\n-- Boston Post Road is not a road closure --")
    r = read("Engine to 556 Boston Close Road. All three and weapon point.", "Sudbury")
    check("'556 Boston Close Road' is 556 Boston Post Rd, not a closure",
          "road_closure" not in r.types and r.address == "556 Boston Post Rd", (r.types, r.address))
    check("'192 ball closed road' is an address too", "road_closure" not in read("192 ball closed road unit twenty six.").types)
    for t in ("Engine 3 close the road at Main Street", "Car 2, close road at Union", "We're gonna close the road here"):
        check(f"{t!r} is still a closure", "road_closure" in read(t).types, read(t).types)
    print("\n-- a smell is not a hazmat incident --")
    r = read("Engine three, tower one. The chemical smell. Order investigation of the chemical.", "Waltham")
    check("'the chemical smell' is an odor investigation, not hazmat", "odor" in r.types and "hazmat" not in r.types, r.types)
    check("...and it is no danger", not r.danger)
    r = read("Respond for a chemical spill in the lab at 40 Speen Street")
    check("a chemical SPILL is still hazmat", "hazmat" in r.types, r.types)
    r = read("Working fire, heavy smoke, burning smell throughout the building at 40 Speen St")
    check("a fire that also smells is just the fire", "odor" not in r.types and "working_fire" in r.types, r.types)


async def the_desk() -> None:
    print("\n-- the desk: a held call waits for room, and goes --")
    em_before = config.data.setdefault("scanner", {}).get("emergency_mode")
    config.data["scanner"]["emergency_mode"] = True
    sent: list[dict] = []
    answer = {"why": "hourly message budget spent"}

    async def deliver(text, tier, key="", subject="", written=""):
        sent.append({"text": text, "tier": tier, "key": key, "subject": subject})
        if answer["why"]:
            return {"delivered": "nothing", "why": answer["why"], "tier": tier}
        return {"delivered": "telegram", "tier": tier, "message_id": 70000 + len(sent)}

    async def no_summary(inc_, urgent):
        return None                         # the rules' own words: no model, no network

    async def no_clip(path, caption):
        return True

    async def no_edit(mid, text):
        return True

    desk = SD.ScannerDesk()
    desk.deliverer, desk.summariser, desk.clip_sender, desk.editor = deliver, no_summary, no_clip, no_edit
    desk.boarder = lambda mid, text: asyncio.sleep(0, result=mid)
    desk.quiet_hours = lambda: False
    try:
        now = time.time()
        iid = S.create_incident({
            "first_ts": now - 600, "last_ts": now - 30, "town": "Framingham", "miles": 1.0, "agency": "FD",
            "channel": "Framnghm FD", "family": "fire", "kind": "structure_fire",
            "label": "a reported structure fire", "severity": 6, "types": ["structure_fire"],
            "address": "8 Mellon St", "street": "Mellon St", "roads": [], "units": ["Engine 3", "Ladder 3"],
            "said": [{"ts": now - 600, "text": "Report of a possible fire. 8 Mellon Street. Engine three. Ladder three.",
                      "hit": 1, "channel": "Framnghm FD", "conf": 0.95}],
            "hits": 1, "details": [], "status": "active"})
        check("(an emergency-mode call in his town)", desk.loud_local(S.incident(iid)))
        await desk._consider(iid, None, "")
        inc = S.incident(iid)
        check("refused by the ceiling, it is HELD for room - not dropped as it was on 12-11",
              str(inc["pending"]).startswith(SD.CAPPED) and not inc["tier"], (inc["pending"], inc["tier"]))
        n = len(sent)
        await desk._consider(iid, {"id": 2, "name": "Framnghm FD"}, "")
        check("a new transmission does not ask again while it is held (the minute retry owns it)", len(sent) == n)
        answer["why"] = ""
        await desk._retry_pending()
        await desk.settle()
        inc = S.incident(iid)
        check("when there is room it goes out", inc["tier"] == FYI and inc["pending"] == "", (inc["tier"], inc["pending"]))
        check("...as a local call that sounds", sent[-1]["key"] == f"scanner-local:{iid}"
              and NP.audible(ALERT, NP.kind_of(sent[-1]["subject"], sent[-1]["key"])), sent[-1])
        check("...saying it was held, and when it was heard", sent[-1]["text"].startswith("Held back by a busy hour"),
              sent[-1]["text"][:80])

        print("\n-- words go to the named call, not the busy spell --")
        burst = S.create_incident({
            "first_ts": now - 120, "last_ts": now - 20, "town": "Framingham", "miles": 1.0, "agency": "FD",
            "channel": "Framnghm FD", "family": "fire", "kind": rules.BURST.key, "label": "unusual activity",
            "severity": rules.BURST.severity, "types": [], "hits": 20, "burst": 1, "status": "active"})
        row = {"id": 3, "ts": now - 5, "end_ts": now - 4, "name": "Framnghm FD", "town": "Framingham", "agency": "FD"}
        rd = rules.read("Engine 3 to command, we have fire on the second floor", "Framingham")
        got = desk._merge(row, rd, "Engine 3 to command, we have fire on the second floor", 0.9)
        await desk.settle()
        check("'fire on the second floor' joins the 8 Mellon St call, so the URGENT has its address",
              got == iid and "working_fire" in S.incident(iid)["types"], (got, iid, burst))
        rd2 = rules.read("Search on the second floor is negative", "Framingham")
        att = desk._attach(dict(row, id=4), "Search on the second floor is negative", 0.9, rd2)
        check("a follow-up line joins the named call even with a busy spell open on the channel", att == iid, att)
        before = {i["id"] for i in S.incidents_since(now - 3600)}
        desk._baseline = lambda name, hour, now_, window: (1.0, 5)
        S_count = S.count_hits
        S.count_hits = lambda name, since: 30
        try:
            await desk._check_burst(dict(row, id=5), time.time())
        finally:
            S.count_hits = S_count
        after = {i["id"] for i in S.incidents_since(now - 3600)}
        check("more traffic on the channel joins the call making it - no sixth incident", after == before, after - before)

        print("\n-- updates sound only when the call itself did --")
        quiet_far = dict(S.incident(iid), tier=ALERT, town="Canton", miles=18.0, types=["working_fire"],
                         label="a working fire", msg_id=555)
        desk._pushed[iid] = dict(desk._snapshot(dict(quiet_far, units=[])), ts=0, n=0)
        await desk._push_update(quiet_far)
        check("Canton, 18 miles, sent quietly: its update is quiet too", sent[-1]["key"].startswith("scanner-fyi:"), sent[-1])
        check("...and a reply to the update is about the call",
              (S.incident(iid) or {}).get("more_mid") == 70000 + len(sent), S.incident(iid).get("more_mid"))

        print("\n-- his questions reach the call --")
        for t in ("Where is it", "Get me a location", "where is the fire", "What's the address",
                  "Can it say anything about their condition", "is the fire out", "anyone hurt", "Location?"):
            check(f"{t!r} is a question about the call", bool(SD.SCANNER_ASK_RE.match(t)))
        for t in ("where should I eat tonight", "what's the address of the Home Depot in Natick",
                  "how bad is traffic on the pike", "is it going to rain", "where is my phone"):
            check(f"{t!r} is not", not SD.SCANNER_ASK_RE.match(t))
        for t in ("Keep me updated let me know when the fire is out", "let me know when it's over",
                  "keep me posted", "follow that call"):
            check(f"{t!r} asks to follow it", bool(SD.FOLLOW_RE.search(t)))
        for t in ("keep me updated on Nvidia", "let me know when the build finishes", "tell me when my package arrives"):
            check(f"{t!r} does not", not SD.FOLLOW_RE.search(t))

        print("\n-- his own messages of 12-11, through the Telegram handler --")
        import remote_telegram as RT
        tg = RT.telegram
        out, turns = [], []

        async def send(text, *a, **k):
            out.append(text)
            tg.last_sent_id = 880000 + len(out)
            return True

        async def api(method, http_timeout=30, _token=None, **params):
            return True

        async def turn(text):
            turns.append(text)

        real = (tg._send, tg._api, tg._remote_turn, tg.last_sent_id, SD.desk)
        SD.desk = desk
        tg._send, tg._api, tg._remote_turn = send, api, turn
        desk.tell_more = lambda iid_: asyncio.sleep(0, result=(f"Call #{iid_} at 8 Mellon St - still going.", ""))
        try:
            tg.last_sent_id = 123456            # an answer from the model went out after the call
            for said in ("Where is it", "Get me a location", "Can it say anything about their condition"):
                handled = await tg._scanner_followup(said, {"text": said})
                check(f"{said!r} is answered from the call, not the general model",
                      handled is True and out and "8 Mellon St" in out[-1] and not turns, (handled, out[-1:], turns))
            handled = await tg._scanner_followup("where should I eat tonight", {"text": "where should I eat tonight"})
            check("'where should I eat tonight' is still a conversation", handled is False)
            said = "Keep me updated let me know when the fire is out"
            handled = await tg._scanner_followup(said, {"text": said})
            check("'Keep me updated let me know when the fire is out' follows the call",
                  handled is True and "the moment the radio says" in out[-1] and iid in desk.followed(), out[-1:])
            handled = await tg._scanner_followup("that's near my friend's house", {
                "text": "that's near my friend's house", "reply_to_message": {"message_id": int(S.incident(iid)["msg_id"])}})
            check("a remark replied to the call is still a remark", handled is False)
            handled = await tg._scanner_followup("is anyone hurt", {
                "text": "is anyone hurt", "reply_to_message": {"message_id": int(S.incident(iid)["msg_id"])}})
            check("a question replied to the call, with no question mark, is about the call", handled is True)
        finally:
            tg._send, tg._api, tg._remote_turn, tg.last_sent_id, SD.desk = real
            del desk.tell_more

        print("\n-- a follow is answered when it ends --")
        said = desk.follow(iid)
        check("he is told it is followed", "the moment the radio says" in said and "8 Mellon St" in said, said)
        S.update_incident(iid, {"status": "over"})
        n = len(sent)
        await desk._sweep_followed()
        check("over: he is told, as his own watch (it sounds)",
              len(sent) == n + 1 and sent[-1]["subject"] == "watch" and "over" in sent[-1]["text"], sent[n:])
        await desk._sweep_followed()
        check("...once", len(sent) == n + 1)
    finally:
        if em_before is None:
            config.data["scanner"].pop("emergency_mode", None)
        else:
            config.data["scanner"]["emergency_mode"] = em_before


def summaries() -> None:
    print("\n-- the summaries say a thing once --")
    got = SD._tally(["a fire alarm in Natick", "a medical call here", "a fire alarm in Natick"])
    check("'a fire alarm in Natick and a fire alarm in Natick' is said once, counted",
          got == ["a fire alarm in Natick (twice)", "a medical call here"], got)
    said = [{"text": f"line {k}"} for k in range(14)]
    kept = SD._keep_said(said)
    check("a long call keeps its dispatch and the latest lines",
          len(kept) == SD.SAID_KEEP and kept[0]["text"] == "line 0" and kept[-1]["text"] == "line 13",
          [k["text"] for k in kept])


def brief_after_summary() -> None:
    print("\n-- the brief does not repeat the overnight summary --")
    import datetime as dt
    import volatile
    desk = SD.ScannerDesk()
    now = time.time()
    desk.now = lambda: now
    before = volatile.get(desk.MORNING_KEY)
    try:
        volatile.put(desk.MORNING_KEY, {"day": dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d"),
                                        "end": now - 60}, source="test")
        real = S.hits_since
        asked = []
        S.hits_since = lambda since, until=None: asked.append(since) or []
        try:
            line = desk.brief_line(now - 8 * 3600)
            check("with the summary sent and nothing since, the brief says nothing of the scanner",
                  line == "" and asked and abs(asked[-1] - (now - 60)) < 1, (line, asked))
            desk.brief_line(now - 8 * 3600, after_summary_only=False)
            check("...but asked outright, he gets the whole stretch", abs(asked[-1] - (now - 8 * 3600)) < 1, asked)
        finally:
            S.hits_since = real
    finally:
        volatile.forget(desk.MORNING_KEY)
        if before:
            volatile.put(desk.MORNING_KEY, before.get("value") or {}, source="test")


def main() -> int:
    summaries()
    brief_after_summary()
    delivery_side()
    the_rules()
    asyncio.run(the_desk())
    print("\nALL PASS" if not FAILS else f"\n{len(FAILS)} FAILED")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
