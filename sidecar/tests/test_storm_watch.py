"""A storm is told once, from reports in different towns; and "unusually busy"
means unusual for that channel (2026-12-25).

On 2026-12-24 wires were down in seven towns and he was told twice that
"Framingham Fire is unusually busy". Replayed on 31 real days, the rule gated
here sends one message on each of the two storm days and none on the others.

Offline, on its own temp database; the weather and the phone are stubs.
"""
import asyncio
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["JARVIS_DB"] = os.path.join(tempfile.mkdtemp(), "storm.db")

import scanner_desk as SD  # noqa: E402
import volatile  # noqa: E402
from scanner import storm  # noqa: E402
from scanner import store as S  # noqa: E402

FAILS: list[str] = []
FD = "Framnghm FD"
_id = [500000]


def check(name, ok, got=None):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"   got: {got!r}"))
    if not ok:
        FAILS.append(name)


def hit(ts, town, words, conf=0.9, name="Some FD"):
    _id[0] += 1
    S.log_hit({"id": _id[0], "ts": ts, "end_ts": ts + 4, "duration": 4.0, "channel": 1, "name": name, "freq": 154.1,
               "town": town, "agency": "FD", "quality": None, "audio_path": "x.wav"})
    if words:
        S.set_transcript(_id[0], words, conf)


def reading() -> None:
    print("\n-- what a transmission reports --")
    for said, want in (("Report your wire down across the driveway.", ["wires"]),
                       ("I gotta report to a tree down.", ["trees"]),
                       ("Response 75 31, it's gonna be for a low hanging wire.", ["wires"]),
                       ("Tree limbs hanging on a wire.", ["trees"]),
                       ("We were able to remove that tree from the railway.", ["trees"]),
                       ("The street is flooded at the underpass", ["flooding"]),
                       ("There are no wires down for it.", []),
                       ("No tree down here, clear.", []),
                       ("Tree Street for the medical", []),
                       ("Engine three is down at the station", []),
                       ("Ladder three clear", []), ("", [])):
        got = storm.signs(said)
        check(f"{said[:46]!r} -> {want}", got == want, got)
    towns = {"Acton": {"kinds": ["wires"], "first": 1, "last": 1}, "Natick": {"kinds": ["trees", "flooding"], "first": 2, "last": 2},
             "Framingham": {"kinds": ["trees"], "first": 9, "last": 9}}
    got = storm.damage_line(towns, "Framingham")
    check("his own town first", got == "trees or wires down in Framingham, Acton and Natick; flooding in Natick", got)


async def watching() -> None:
    print("\n-- one message per storm --")
    now = time.time() - 8 * 3600
    sent, edits, clock, up = [], [], [now], [True]
    d = SD.ScannerDesk()
    d.now = lambda: clock[0]

    async def deliver(text, tier, **kw):
        sent.append({"text": text, "tier": tier, **kw})
        return {"delivered": "telegram" if up[0] else "failed", "message_id": 70 + len(sent)}

    async def edit(mid, text):
        edits.append((mid, text))
        return True

    async def weather():
        return [("Wind Advisory", " until 5:00 PM"), ("Rip Current Statement", "")]
    d.deliverer, d.editor, d.weather = deliver, edit, weather

    async def look(after=0.0):
        clock[0] += after
        d._last_storm = 0.0
        return await d._check_storm(clock[0])

    hit(now - 3000, "Wayland", "Wire down in the road")
    hit(now - 2000, "Wayland", "Tree down as well")
    hit(now - 1000, "Natick", "Tree limbs hanging on a wire")
    hit(now - 900, "Acton", "Something wire down", conf=0.01)
    hit(now - 800, "Springfield", "Wires down in the street")
    check("two towns are an ordinary windy day", await look() == "" and not sent, sent)
    hit(now - 500, "Sudbury", "Tree down on the wires")
    up[0] = False
    check("a message that did not go is not a storm told", await look() == "" and len(sent) == 1 and not d._storm().get("open"),
          d._storm())
    up[0] = True
    check("three towns are a storm", await look(600) == "told" and len(sent) == 2, sent)
    m = sent[-1]
    check("it is silent", SD.ALERT == m["tier"] and m["key"].startswith("scanner-fyi:") and m["subject"].startswith("scanner-fyi"), m)
    import notify_policy as NP
    check("...by the policy itself", not NP.audible(m["tier"], NP.kind_of(m["subject"], m["key"])))
    check("it names the towns and the Weather Service", all(x in m["text"] for x in ("Wayland", "Natick", "Sudbury", "Wind Advisory until 5:00 PM"))
          and "Rip Current" not in m["text"], m["text"])
    check("not a shaky line, not a town out of his range", "Acton" not in m["text"] and "Springfield" not in m["text"], m["text"])
    check("never the raw words", "hanging on" not in m["text"], m["text"])
    check("nothing new, nothing sent", await look(600) == "" and len(sent) == 2 and not edits, edits)
    hit(clock[0] - 5, "Framingham", "The tree is down across the road")
    check("a new town edits the same message", await look(600) == "edited" and len(sent) == 2 and edits[-1][0] == 72
          and "Framingham, Wayland" in edits[-1][1], edits)
    said = await d._say_now()
    check("asked, he says there is a storm", "storm damage" in said and "Framingham" in said, said)

    async def broken():
        raise OSError("offline")
    d.weather = broken
    check("no weather service is not a failure", await d._in_force() == [])
    d.weather = weather
    check("ten minutes between looks", await d._check_storm(clock[0] + 60) == "")
    check("six quiet hours end it, on the same message", await look(6.2 * 3600) == "over" and len(sent) == 2
          and "Nothing new for six hours" in edits[-1][1], edits[-1])
    check("...and it is not found again in its own reports", await look(600) == "" and len(sent) == 2, sent[2:])
    check("asked after, there is no storm", "storm" not in await d._say_now())
    volatile.put(d.STORM_KEY, {}, source="test")


def strain() -> None:
    print("\n-- his own town's radio --")
    d, now = SD.ScannerDesk(), time.time()
    d._by_freq = {SD.freq_key(154.1): FD}
    check("a quiet channel says nothing", d._home_strain(now) == "")
    for i in range(60):
        hit(now - 9000 + i * 100, "Framingham", "Engine three to Union Avenue" if i < 2 else "", name=FD)
    got = d._home_strain(now)
    check("words that don't come through are admitted", got.startswith("Only 2 of Framingham Fire's last 60") and "missing" in got, got)
    for day in range(1, 8):
        for i in range(24):
            hit(now - day * 86400 - 10800 + i * 900, "Framingham", "Engine three to Union Avenue", name=FD)
    got = d._home_strain(now)
    check("...and so is a busy day, against its own history", "times busier than usual" in got and "only 2 of its last 60" in got, got)


async def unusual() -> None:
    print("\n-- unusual is learned from the channel itself --")
    import datetime as dt
    name, sent = "Tstvlle FD", []
    midnight = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    def spell(day, hour, minute, n):
        a = (midnight - dt.timedelta(days=day)).timestamp() + hour * 3600 + minute * 60
        for i in range(n):
            hit(a + i * 500 / n, "Framingham", "", name=name)
        return a + 501
    for day in range(1, 13):
        # the desk was listening at every hour, as it is in his house: without this the
        # test had history for 14:00 only when it was RUN in the afternoon (2026-12-26)
        for hour in range(24):
            hit((midnight - dt.timedelta(days=day)).timestamp() + hour * 3600 + 60, "Natick", "", name="Another FD")
        spell(day, 8, 19, 30 + day % 3)                     # the radio test, every morning
        spell(day, 10 + day, 0, 20 + day % 4)               # an ordinary busy spell, never at the same hour
    d = SD.ScannerDesk()
    noon = midnight.timestamp() + 12 * 3600
    bar = d._burst_bar(name, noon, 600.0)
    check("the bar is its ordinary busiest ten minutes, not the radio test", 20 <= bar <= 23, bar)
    check("at 8:20 it takes more than the radio test", d._burst_bar(name, midnight.timestamp() + 8 * 3600 + 1500, 600.0) >= 40)
    check("a channel without a week of history has no opinion", SD.ScannerDesk()._burst_bar("New FD", noon, 600.0) == 0)

    async def consider(iid, row, text):
        sent.append(iid)
    d._consider = consider
    d._spawn_task = lambda co, name="": asyncio.ensure_future(co)
    row = {"name": name, "town": "Framingham", "agency": "FD"}

    async def at(hour, minute, n):
        S._write("DELETE FROM scanner_incidents WHERE channel=?", (name,))
        S._write("DELETE FROM scanner_hits WHERE name=? AND ts >= ?", (name, midnight.timestamp()))
        sent.clear()
        d._baselines.clear()
        await d._check_burst(row, spell(0, hour, minute, n))
        await asyncio.sleep(0)
        return len(sent), len([i for i in S.incidents_since(0) if i["channel"] == name])
    got = await at(8, 19, 32)
    check("this morning's radio test is kept, not sent", got == (0, 1), got)
    got = await at(14, 0, 21)
    check("an ordinary busy afternoon is kept, not sent", got == (0, 1), got)
    got = await at(14, 0, 45)
    check("a spell past anything ordinary is sent", got == (1, 1), got)
    got = await at(8, 19, 70)
    check("...even at the hour of the radio test", got == (1, 1), got)


async def main() -> int:
    reading()
    await watching()
    strain()
    await unusual()
    print(f"\n{'ALL PASS' if not FAILS else 'FAILED: ' + ', '.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
