"""Run diagnostics: every system checked, one spoken report, worst first.

E.V. checks Peter's targeting calibration before he swings (Spider-Man: Brand
New Day). His version, asked for on 2026-12-03, is a check of the things that
have REALLY failed here, each of which went unnoticed for hours or days:

  * the language model answering nothing on a broken graphics driver, reloaded
    76 times overnight (2026-11-20/21);
  * the wake word: every wake turned away by the name check for six days
    (2026-11-21 to 11-26);
  * the scanner deaf for 21 hours after a console install (2026-11-19);
  * a microphone delivering frames of silence (a muted endpoint).

Each check returns (status, sentence). status is "ok", "warn" or "fault". The
report leads with faults, then warnings, then a one-line all-clear for the rest
- he asked "are you calibrated", not for a reading of twelve gauges.

Never raises: a check that cannot run says so as a warning. A diagnostic that
crashes is the one report he cannot get.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

log = logging.getLogger("jarvis.diagnostics")

OK, WARN, FAULT = "ok", "warn", "fault"
_RANK = {FAULT: 0, WARN: 1, OK: 2}


def _ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return f"{s} seconds"
    if s < 5400:
        return f"{s // 60} minutes"
    if s < 2 * 86400:
        return f"{s // 3600} hours"
    return f"{s // 86400} days"


async def check_model() -> tuple[str, str, str]:
    from llm.llama_server import llama
    from orchestrator import orchestrator as o
    if not llama.running:
        return FAULT, "model", "the language model server isn't running"
    if not await llama.healthy(timeout=5.0):
        return FAULT, "model", "the language model server isn't answering its health check"
    fails = int(getattr(o, "_probe_failures", 0) or 0)
    uncured = int(getattr(o, "_uncured_restarts", 0) or 0)
    if uncured >= 2:
        return FAULT, "model", "the language model has been restarted twice without curing it"
    if fails:
        return WARN, "model", "the language model's last liveness check came back empty"
    recent = [t for t in getattr(o, "_restart_times", []) if time.time() - t < 86400]
    gpu = getattr(llama, "gpu", "unknown")
    if gpu in ("mapped", "none"):
        return WARN, "model", ("the language model is running without the Radeon driver, so it's slow - "
                               "the graphics driver needs reinstalling")
    if len(recent) >= 3:
        return WARN, "model", f"the language model has been restarted {len(recent)} times today"
    if gpu == "repaired":
        return OK, "model", ("the language model is answering, on the graphics chip by way of a workaround: "
                             "Windows still has the Radeon driver registered wrongly")
    return OK, "model", "the language model is answering on the graphics chip"


def check_wake() -> tuple[str, str, str]:
    from orchestrator import orchestrator as o
    took = int(getattr(o, "wakes_accepted", 0) or 0)
    turned = int(getattr(o, "wakes_rejected", 0) or 0)
    saved = int(getattr(o, "wakes_closer", 0) or 0)
    if turned >= 5 and took == 0:
        return WARN, "wake", (f"the wake word fired {turned} times since I started and every one was turned "
                              "away by the name check - if any of those were you, it needs looking at")
    if took == 0 and turned == 0:
        return OK, "wake", "the wake word hasn't been used since I started"
    tail = f", {saved} of them on a second, closer listen" if saved else ""
    return OK, "wake", f"the wake word has let you in {took} time{'s' if took != 1 else ''}{tail}"


def check_microphone() -> tuple[str, str, str]:
    from audio.io import mic
    now = time.time()
    last = float(getattr(mic, "last_frame_at", 0.0) or 0.0)
    sound = float(getattr(mic, "last_sound_at", 0.0) or 0.0)
    if not last or now - last > 5:
        return FAULT, "microphone", "the microphone isn't delivering any audio"
    if sound and now - sound > 120:
        return FAULT, "microphone", (f"the microphone has delivered pure silence for {_ago(now - sound)} - "
                                     "it may be muted in Windows")
    dev = str(getattr(mic, "device_name", "") or "")
    pref = bool(getattr(mic, "using_preferred", True))
    if dev and not pref:
        return WARN, "microphone", f"I'm on {dev}, not the webcam microphone"
    return OK, "microphone", "the microphone is live"


def check_scanner() -> tuple[str, str, str]:
    import scanner_desk
    st = scanner_desk.status()
    if not st.get("enabled"):
        return OK, "scanner", "the scanner desk is switched off"
    if not st.get("console_up"):
        since = st.get("down_since")
        return FAULT, "scanner", ("I can't reach the scanner console"
                                  + (f", for {_ago(time.time() - float(since))}" if since else ""))
    if st.get("connected") is False:
        return FAULT, "scanner", "the console is running but the scanner itself isn't connected"
    deaf = scanner_desk.desk.hearing_now(scanner_desk.desk.now())
    if deaf:
        return FAULT, "scanner", (f"I can't hear the scanner: {deaf['n']} transmissions since "
                                  f"{time.strftime('%I:%M %p', time.localtime(deaf['start'])).lstrip('0')} "
                                  "with no sound")
    audio = st.get("audio") or {}
    if audio.get("enabled") and audio.get("recording") is False:
        return WARN, "scanner", "the scanner console says it isn't recording"
    return OK, "scanner", f"the scanner is connected and heard {int(st.get('hits_24h') or 0)} transmissions today"


def check_machine() -> tuple[str, str, str]:
    import psutil
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\")
    free_gb = disk.free / 1e9
    if vm.percent >= 95:
        return WARN, "memory", f"memory is at {int(vm.percent)} percent"
    if free_gb < 20:
        return WARN, "disk", f"drive C is down to {int(free_gb)} gigabytes free"
    return OK, "machine", f"memory is at {int(vm.percent)} percent and drive C has plenty of room"


def check_icloud() -> tuple[str, str, str]:
    """His calendar, Reminders and (since 2026-12-03) his watch all ride this.
    It failed silently for weeks before anyone looked."""
    import icloud
    st = icloud.status()
    if not st.get("connected"):
        return OK, "icloud", "iCloud isn't connected, so I don't have your calendar"
    err = str(st.get("last_error") or "")
    if err and float(st.get("last_error_at") or 0) >= float(st.get("last_ok") or 0):
        if "refused" in err.lower():
            return FAULT, "icloud", ("Apple is refusing my iCloud sign-in, so your calendar, Reminders and watch "
                                     "readings aren't reaching me - the app-specific password needs replacing")
        return WARN, "icloud", "I couldn't reach iCloud on the last try"
    if not st.get("last_ok"):
        return OK, "icloud", "iCloud hasn't synced yet since I started"
    return OK, "icloud", f"your calendar synced {_ago(time.time() - float(st['last_ok']))} ago"


def check_temperatures() -> tuple[str, str, str]:
    from tools import thermals
    return thermals.diagnostic()


async def check_conflicts() -> tuple[str, str, str]:
    """Another program holding the machine (E.V. step 4, 2026-12-07)."""
    import asyncio
    import conflicts
    return await asyncio.to_thread(conflicts.diagnostic)


CHECKS: list[Callable[[], tuple[str, str, str] | Awaitable[tuple[str, str, str]]]] = [
    check_model, check_wake, check_microphone, check_scanner, check_icloud, check_machine, check_temperatures,
    check_conflicts]


async def run() -> dict:
    results: list[tuple[str, str, str]] = []
    for fn in CHECKS:
        name = fn.__name__.replace("check_", "")
        try:
            # Sync checks read SQLite and psutil: in a thread, so a slow disk
            # never stalls the loop that answers him (liveness is answering).
            if asyncio.iscoroutinefunction(fn):
                r = await fn()
            else:
                r = await asyncio.to_thread(fn)
                if hasattr(r, "__await__"):
                    r = await r
            results.append(r)
        except Exception:
            log.warning("diagnostic %s could not run", name, exc_info=True)
            results.append((WARN, name, f"I couldn't check the {name}"))
    return {"checks": [{"status": s, "system": n, "said": t} for s, n, t in results],
            "said": report(results)}


def report(results: list[tuple[str, str, str]]) -> str:
    bad = sorted((r for r in results if r[0] != OK), key=lambda r: _RANK[r[0]])
    good = [r for r in results if r[0] == OK]
    if not bad:
        lines = "; ".join(t for _, _, t in good[:3])
        return f"All systems normal, sir. {lines[0].upper() + lines[1:]}." if lines else "All systems normal, sir."
    n = len(bad)
    head = ("One thing needs attention, sir: " if n == 1 else f"{n} things need attention, sir. ")
    body = (bad[0][2] + ".") if n == 1 else \
        " ".join(f"{t[0].upper() + t[1:]}." for _, _, t in bad)
    tail = " Everything else is normal." if good else ""
    return head + body + tail


async def _diagnostics_tool() -> dict:
    try:
        return await run()
    except Exception:
        log.exception("diagnostics failed")
        return {"error": "I couldn't run the diagnostics just now, sir."}


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="_diagnostics",
        description="(internal) run every system check and say what needs attention.",
        parameters={"type": "object", "properties": {}, "required": []},
        risk=Risk.SAFE, handler=_diagnostics_tool, timeout=30))
