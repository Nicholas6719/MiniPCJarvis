"""Two systems that will fight each other, said before he commits to one.

E.V. step 4 (approved 2026-12-03): E.V. warns Peter when one of the suit's
systems will starve another. His machine's version is about the one thing he
does here that can actually starve it - a heavy 3D render (a reconstruction
from a picture, a detailed Hunyuan pass, a multi-piece project) - started
while something else already has the machine:

  * memory at or over MEM_PCT (the 15 GB language model already lives here;
    "slow is not dead" - a starved machine froze JARVIS for minutes);
  * the chip already at thermals.WARM_C;
  * another render already running or queued;
  * another program holding more than BUSY_CORES cores right now (a game, a
    compile, Windows Update) - named the way he would say it.

The warning is ONE sentence added to the render's cost question, before
"Shall I?", so it is a fact he weighs, never a refusal. Nothing here raises;
a failed check is simply no warning.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger("jarvis.conflicts")

MEM_PCT = 85.0
BUSY_CORES = 2.0
SAMPLE_S = 0.8
HEAVY_TIERS = frozenset({3, 4, 6})
_OURS = {"llama-server.exe", "jarvis-sidecar.exe", "jarvis.exe", "msedgewebview2.exe",
         "system idle process", "idle", "system", "memory compression"}


def _other_busy(sample_s: float = SAMPLE_S) -> tuple[str, float]:
    """(friendly name, cores) of the busiest program that is not JARVIS. Blocks."""
    from tools.thermal_watch import cpu_snapshot, friendly
    a = cpu_snapshot()
    t0 = time.time()
    time.sleep(sample_s)
    b = cpu_snapshot()
    span = max(0.1, time.time() - t0)
    best, used = "", 0.0
    for pid, (name, t1) in b.items():
        if pid == 0 or (name or "").lower() in _OURS:
            continue
        t_prev = a[pid][1] if pid in a and a[pid][0] == name else t1    # newborn: unknown, skip
        d = t1 - t_prev
        if d > used:
            best, used = name, d
    return friendly(best), used / span


def reasons(sample: bool = True) -> list[str]:
    """Each clause names one thing in the way. Blocks up to SAMPLE_S."""
    out: list[str] = []
    try:
        import psutil
        pct = float(psutil.virtual_memory().percent)
        if pct >= MEM_PCT:
            out.append(f"memory is already at {int(pct)} percent")
    except Exception:
        pass
    try:
        from tools import thermals
        hot = thermals.hottest(thermals.read())
        if hot is not None and hot >= thermals.WARM_C:
            out.append(f"the chip is already at {int(hot)} degrees")
    except Exception:
        pass
    rendering = False
    try:
        from render_queue import queue
        rendering = bool(queue.busy)
        if rendering:
            out.append("another render is already running")
    except Exception:
        pass
    # While a render runs, its own workers (Python, OpenSCAD, the slicer) are
    # the busiest programs on the machine; naming them would blame the render.
    if sample and not rendering:
        try:
            name, cores = _other_busy()
            if name and cores >= BUSY_CORES:
                out.append(f"{name} is using about {int(round(cores))} cores")
        except Exception:
            log.debug("could not sample the other programs", exc_info=True)
    return out


def sentence(found: list[str]) -> str:
    if not found:
        return ""
    if len(found) == 1:
        what = found[0]
    else:
        what = ", ".join(found[:-1]) + " and " + found[-1]
    return f"One thing first: {what}, so it'll be slower than usual and could stall."


async def render_warning(tier: int, detailed: bool = False) -> str:
    """The sentence for a heavy render's cost question, or ""."""
    try:
        if not (detailed or int(tier) in HEAVY_TIERS):
            return ""
        return sentence(await asyncio.to_thread(reasons))
    except Exception:
        log.debug("conflict check failed", exc_info=True)
        return ""


def add_to_question(question: str, warning: str) -> str:
    """Put the warning before "Shall I", or at the end if there is none."""
    if not warning:
        return question
    if "Shall I" in question:
        return question.replace("Shall I", warning + " Shall I", 1)
    return (question.rstrip() + " " + warning).strip()


def diagnostic() -> tuple[str, str, str]:
    """For "run diagnostics": something else holding the machine."""
    try:
        from render_queue import queue
        if queue.busy:
            return "ok", "conflicts", "a render of mine is using the machine right now"
    except Exception:
        pass
    try:
        name, cores = _other_busy(0.5)
    except Exception:
        return "ok", "conflicts", "I couldn't sample the other programs"
    if name and cores >= BUSY_CORES:
        return "warn", "conflicts", (f"{name} is using about {int(round(cores))} cores, "
                                     f"which would slow a render or my answers")
    return "ok", "conflicts", "nothing else is fighting me for the machine"
