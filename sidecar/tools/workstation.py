"""The workstation view: everything about the machine and JARVIS on one panel.

E.V. step 5 (approved 2026-12-03). E.V.'s workstation shows Peter every system
at once. His is the HUD's brief stage (no new front-end: the same "brief" event
the morning brief and the market use), filled with five short sections:

  Machine   chip and graphics temperature and load, memory, drive C
  Systems   the diagnostics, one line per system (the same checks as
            "run diagnostics", so the panel and the voice can never disagree)
  Lab       the render queue, and the last thing that failed
  Body      today's watch readings
  Focus     whether focus mode is on, and how much it is holding

Each line carries its own label, because the window he uses is the compact one
and section titles are small there. Spoken: one sentence, the diagnostics
headline - the panel is for reading. Nothing here raises.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time

log = logging.getLogger("jarvis.tools.workstation")

_BODY = (("sleep_hours", "Sleep", "{:.1f} hours"), ("resting_heart_rate", "Resting heart rate", "{:.0f}"),
         ("hrv", "Heart rate variability", "{:.0f} ms"), ("blood_oxygen", "Blood oxygen", "{:.0f}%"),
         ("respiratory_rate", "Breathing rate", "{:.0f} a minute"))


def machine_lines() -> list[str]:
    out: list[str] = []
    try:
        from tools import thermals
        r = thermals.read() or {}
        if r.get("cpu_c") is not None:
            pct = f", {int(r['cpu_pct'])}% busy" if r.get("cpu_pct") is not None else ""
            out.append(f"Chip {int(r['cpu_c'])}°C{pct}")
        if r.get("gpu_c") is not None:
            pct = f", {int(r['gpu_pct'])}% busy" if r.get("gpu_pct") is not None else ""
            out.append(f"Graphics {int(r['gpu_c'])}°C{pct}")
    except Exception:
        log.debug("no thermals", exc_info=True)
    try:
        import psutil
        vm = psutil.virtual_memory()
        out.append(f"Memory {int(vm.percent)}% of {round(vm.total / 2**30)} GB")
        if not any(line.startswith("Chip") for line in out):
            out.append(f"Chip {int(psutil.cpu_percent(interval=None))}% busy")
        du = psutil.disk_usage("C:\\")
        out.append(f"Drive C {int(du.free / 2**30)} GB free")
    except Exception:
        log.debug("no psutil reading", exc_info=True)
    return out


def lab_lines() -> list[str]:
    out: list[str] = []
    try:
        from render_queue import queue
        st = queue.status()
        if st.get("busy"):
            left = st.get("remaining_spoken") or "unknown time"
            out.append(f"Rendering {st.get('label') or 'a model'}, {left} left")
        else:
            out.append("Render queue empty")
    except Exception:
        log.debug("no render status", exc_info=True)
    try:
        from tools import lab
        fails = lab.recent(limit=1)
        if fails:
            f = fails[0]
            when = dt.datetime.fromtimestamp(float(f.get("ts") or 0)).strftime("%b %d")
            what = "render" if f.get("kind") == "render" else "print test"
            why = str(f.get("why") or "").rstrip(".")[:70]
            out.append(f"Last failure {when}: {str(f.get('subject') or 'a part')[:40]} {what}"
                       + (f", {why}" if why else ""))
        else:
            out.append("No failures in the last 30 days")
    except Exception:
        log.debug("no lab log", exc_info=True)
    return out


def body_lines() -> list[str]:
    out: list[str] = []
    try:
        import body
        day = dt.date.today().isoformat()
        for metric, label, fmt in _BODY:
            v = body.today_value(metric, day)
            if v is not None:
                out.append(f"{label} {fmt.format(v)}")
    except Exception:
        log.debug("no body readings", exc_info=True)
    return out or ["Nothing from your watch today yet"]


def focus_lines() -> list[str]:
    try:
        import focus as _f
        if _f.focus.active():
            end = time.strftime("%I:%M", time.localtime(_f.focus.until)).lstrip("0")
            n = len(_f.focus.held)
            return [f"Focus mode until {end}, holding {n} message{'s' if n != 1 else ''}"]
        return ["Focus mode off"]
    except Exception:
        return []


async def build() -> dict:
    sections = [("Machine", machine_lines())]
    said = ""
    try:
        from tools import diagnostics
        diag = await diagnostics.run()
        said = str(diag.get("said") or "")
        sys_lines = []
        for c in diag.get("checks") or []:
            mark = {"ok": "OK", "warn": "CHECK", "fault": "FAULT"}.get(c.get("status"), "?")
            text = str(c.get("said") or "")
            sys_lines.append(f"{mark} {c.get('system')}: {text}")
        sections.append(("Systems", sys_lines))
    except Exception:
        log.debug("diagnostics failed for the workstation", exc_info=True)
    sections += [("Lab", lab_lines()), ("Body", body_lines()), ("Focus", focus_lines())]
    return {"sections": [{"title": t, "lines": ls} for t, ls in sections if ls], "said": said}


async def _workstation(**_kw) -> dict:
    try:
        view = await build()
    except Exception:
        log.exception("workstation view failed")
        return {"error": "failed", "spoken": "I couldn't put the workstation together, sir."}
    try:
        from events import bus
        await bus.emit("brief", title="Workstation", eyebrow="WORKSTATION",
                       sections=view["sections"])
    except Exception:
        log.debug("could not put the workstation on screen", exc_info=True)
    import re
    said = str(view.get("said") or "")
    head = re.split(r"(?<=[.:])\s+", said, maxsplit=1)[0].replace(", sir", "", 1).rstrip(":.") if said else ""
    spoken = "The workstation's on screen, sir." + (f" {head}." if head else "")
    return {"spoken": spoken, "sections": view["sections"]}


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="_workstation",
        description="(internal) put every system - machine, JARVIS, lab, body, focus - on the HUD.",
        parameters={"type": "object", "properties": {}, "required": []},
        risk=Risk.SAFE, handler=_workstation, timeout=30))
