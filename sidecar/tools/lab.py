"""The lab: test what was made, and keep a notebook of what failed.

E.V. runs Peter's inhibitor prototypes through a test after each build and
keeps track of the ones that did not hold (Spider-Man: Brand New Day). His
version, approved 2026-12-03. There is NO 3D printer here, so the test is as
far as a test can honestly go without one: the printability check
(`inspect_part`: bed fit, overhangs, walls, a watertight mesh) and the
slicer's real estimate of time and filament. It says so, rather than implying
a print that never happens.

The notebook (`lab_log` in his database) records every render that failed and
every print test that found a problem, with the reason in plain words, so
"what's failed so far" has an answer and the same mistake is visible the
second time it happens.

Bookkeeping never costs him a turn: a notebook write that fails is rolled
back, logged and forgotten (the 2026-09 SQLite lock that killed every turn).
"""
from __future__ import annotations

import logging
import sqlite3
import time

log = logging.getLogger("jarvis.lab")

_SCHEMA = ("CREATE TABLE IF NOT EXISTS lab_log (ts REAL NOT NULL, kind TEXT NOT NULL, "
           "subject TEXT NOT NULL, outcome TEXT NOT NULL, why TEXT NOT NULL DEFAULT '')")
PASS, FAIL = "pass", "fail"
NO_PRINTER = "There's no printer here, so that's as far as the test goes."


def _connect() -> sqlite3.Connection:
    from config import DB_PATH
    con = sqlite3.connect(str(DB_PATH), timeout=5)
    con.execute(_SCHEMA)
    return con


def record(kind: str, subject: str, outcome: str, why: str = "") -> None:
    """One line in the notebook. Never raises."""
    con = None
    try:
        con = _connect()
        con.execute("INSERT INTO lab_log (ts, kind, subject, outcome, why) VALUES (?,?,?,?,?)",
                    (time.time(), str(kind)[:40], str(subject or "the part")[:120], outcome,
                     str(why or "")[:300]))
        con.commit()
    except Exception:
        log.warning("could not write the lab notebook", exc_info=True)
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


def recent(outcome: str | None = FAIL, days: float = 30, limit: int = 5) -> list[dict]:
    con = None
    try:
        con = _connect()
        q = "SELECT ts, kind, subject, outcome, why FROM lab_log WHERE ts > ?"
        args: list = [time.time() - days * 86400]
        if outcome:
            q += " AND outcome = ?"
            args.append(outcome)
        rows = con.execute(q + " ORDER BY ts DESC LIMIT ?", (*args, int(limit))).fetchall()
        return [{"ts": r[0], "kind": r[1], "subject": r[2], "outcome": r[3], "why": r[4]} for r in rows]
    except Exception:
        log.warning("could not read the lab notebook", exc_info=True)
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _when(ts: float) -> str:
    days = int((time.time() - ts) // 86400)
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


def _the(subject: str) -> str:
    s = (subject or "part").strip()
    for art in ("a ", "an ", "the "):
        if s.lower().startswith(art):
            s = s[len(art):]
    return "the " + s


def spoken_log(entries: list[dict]) -> str:
    if not entries:
        return "Nothing's failed in the lab this month, sir."
    lines = []
    for e in entries[:3]:
        what = "render" if e["kind"] == "render" else "print test"
        lines.append(f"{_the(e['subject'])} {what} failed {_when(e['ts'])} - {e['why'].rstrip('.')}")
    n = len(entries)
    head = "One failure this month, sir: " if n == 1 else f"The last {min(n, 3)} failures, sir. "
    body = (lines[0][0].upper() + lines[0][1:] + ".") if n == 1 else \
        " ".join(f"{s[0].upper() + s[1:]}." for s in lines)
    return head + body


def problems_in(chk: dict) -> list[str]:
    """What the printability check found wrong, in notebook words."""
    out = []
    if chk.get("fits_bed") is False:
        out.append("too large for the bed")
    if chk.get("sliceable") is False:
        out.append("the mesh isn't watertight")
    wall = chk.get("thinnest_wall_mm_estimate")
    if isinstance(wall, (int, float)) and wall < 0.8:
        out.append(f"walls about {wall:.1f} mm, thinner than the nozzle")
    if chk.get("overhang_faces"):
        out.append(f"overhangs to {float(chk.get('worst_overhang_deg') or 0):.0f} degrees need supports")
    return out


async def print_test(name: str = "") -> dict:
    """The test after the build: printability, then the slicer's estimate."""
    from tools.holo_tools import _pick, inspect_part
    chk = await inspect_part(name=name)
    if chk.get("error"):
        return chk
    subject = chk.get("name") or name or "part"
    found = problems_in(chk)
    est: dict = {}
    target = _pick("", name)
    if target is not None and target.suffix.lower() == ".stl" and chk.get("fits_bed") is not False:
        try:
            from tools.fabrication import slice_part
            est = await slice_part(str(target))
        except Exception:
            log.warning("print test: the slicer step failed", exc_info=True)
            est = {"error": "the slicer step failed"}
    said = [chk.get("spoken") or ""]
    if est.get("print_time") or est.get("filament_g"):
        bits = []
        if est.get("print_time"):
            bits.append(f"about {est['print_time']} to print")
        if est.get("filament_g"):
            bits.append(f"{float(est['filament_g']):.0f} grams of filament")
        said.append("It would take " + " and ".join(bits) + ".")
    elif str(est.get("error") or "").startswith("the slicer refused that"):
        found.append("the slicer refused it")
        said.append("The slicer wouldn't take it, so I have no time or filament estimate.")
    elif est.get("error"):
        # PrusaSlicer missing, a timeout, a profile: the SLICER failed, not the
        # part, so nothing goes in the failure log against it.
        said.append("I couldn't run the slicer just now, so I have no time or filament estimate.")
    said.append(NO_PRINTER)
    record("print_test", subject, FAIL if found else PASS, "; ".join(found))
    return {"name": subject, "problems": found, "check": {k: v for k, v in chk.items() if k != "spoken"},
            "estimate": {k: est.get(k) for k in ("print_time", "filament_g") if est.get(k)},
            "spoken": " ".join(s for s in said if s)}


async def _print_test_tool(name: str = "") -> dict:
    try:
        return await print_test(name)
    except Exception:
        log.exception("print test failed")
        return {"error": "I couldn't run the print test just now, sir."}


async def _lab_log_tool() -> dict:
    entries = recent(FAIL)
    return {"entries": entries, "spoken": spoken_log(entries)}


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="_print_test",
        description="(internal) test the model on the stage: printability, then the slicer's time and "
                    "filament estimate. There is no printer, so it stops there.",
        parameters={"type": "object", "properties": {"name": {"type": "string"}}, "required": []},
        risk=Risk.SAFE, handler=_print_test_tool, timeout=240))
    registry.register(Tool(
        name="_lab_log",
        description="(internal) what has failed in the lab this month, and why.",
        parameters={"type": "object", "properties": {}, "required": []},
        risk=Risk.SAFE, handler=_lab_log_tool, timeout=10))
