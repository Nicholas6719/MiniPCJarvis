"""Watching the machine's temperature and load, and saying so when it matters.

E.V. tells Peter his prototype is overheating before it fails. His machine's
version (approved 2026-12-03), built from two real nights:

  * HOT. The processor or the graphics past `thermals.HOT_C` for a minute and
    a half straight -> an ALERT, with the busiest process named. Once per two
    hours, so a long hot render is one message, not forty.

  * BUSY WHILE HE IS AWAY. On 2026-11-20 the fans ran all night: the model was
    reloaded 76 times on a broken graphics driver while nobody was there to
    hear it, and he found out in the morning by ear. Now: the processor held
    above `IDLE_LOAD_PCT` for `IDLE_LOAD_S` while he has been away from the
    machine and no render is running -> one NOTABLE line, rolled into the next
    brief (never a midnight message), naming what was doing it. Once per six
    hours.

Readings come from MSI Afterburner (`thermals`); load from psutil. Nothing here
raises, and the loop sleeps between samples - it is a watcher, not a load.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger("jarvis.thermal_watch")

SAMPLE_S = 30
HOT_SAMPLES = 3                 # three hot samples 30 s apart: a minute of heat, first to third
HOT_EVERY_S = 2 * 3600
IDLE_AWAY_S = 10 * 60           # he has been away this long
IDLE_LOAD_PCT = 50.0
IDLE_LOAD_S = 20 * 60
IDLE_EVERY_S = 6 * 3600

# Process names, said the way he would say them. llama-server IS JARVIS: the
# night of the 76 reloads it was the culprit, and "llama-server.exe" means
# nothing to him.
_FRIENDLY = {"llama-server": "my language model", "jarvis-sidecar": "my own sidecar",
             "jarvis": "my own window", "msedgewebview2": "my window's web view",
             "prusa-slicer-console": "the slicer", "prusa-slicer": "the slicer",
             "openscad": "OpenSCAD", "brave": "Brave", "chrome": "Chrome",
             "msedge": "Edge", "searchindexer": "Windows search indexing",
             "msmpeng": "Windows Defender", "tiwrker": "Windows Update",
             "tiworker": "Windows Update", "mousocoreworker": "Windows Update",
             "python": "a Python process", "pythonw": "a Python process"}


def friendly(exe: str) -> str:
    base = (exe or "").lower().removesuffix(".exe")
    return _FRIENDLY.get(base, base or "something")


def cpu_snapshot() -> dict[int, tuple[str, float]]:
    """pid -> (name, user+system CPU seconds so far)."""
    import psutil
    out: dict[int, tuple[str, float]] = {}
    for p in psutil.process_iter(["name", "cpu_times"]):
        try:
            ct = p.info.get("cpu_times")
            if ct is None:
                continue
            out[p.pid] = (p.info.get("name") or "", float(ct.user + ct.system))
        except Exception:
            continue
    return out


def busiest_pid(before: dict, after: dict, skip=("system idle process", "idle")) -> tuple[int, str, float]:
    """(pid, name, CPU seconds used between the two snapshots) for the top process."""
    best_pid, best, used = 0, "", 0.0
    for pid, (name, t1) in after.items():
        if name.lower() in skip or pid == 0:
            continue
        # a process born inside the window: all of its CPU time is in the window
        t0 = before[pid][1] if pid in before and before[pid][0] == name else 0.0
        d = t1 - t0
        if d > used:
            best_pid, best, used = pid, name, d
    return best_pid, best, used


def busiest(before: dict, after: dict, skip=("system idle process", "idle")) -> tuple[str, float]:
    """(name, CPU seconds used between the two snapshots) for the top process."""
    _pid, name, used = busiest_pid(before, after, skip)
    return name, used


# What a Python process IS, from its command line. "The busiest thing running
# is a Python process" reached him four times (2026-12-03..08) and told him
# nothing he could act on.
_PY_JOBS = (("hunyuan", "a detailed 3D render"), ("triposr", "a 3D render"), ("create3d", "a 3D render"),
            ("tests", "a JARVIS test run"), ("pocket", "my voice engine"), ("tts", "my voice engine"),
            ("parakeet", "my speech recognition"), ("whisper", "my speech recognition"),
            ("llama", "my language model"))


def describe(pid: int, name: str, cmdline: list[str] | None = None) -> str:
    """In his words, and for Python, which Python."""
    said = friendly(name)
    if (name or "").lower().removesuffix(".exe") not in ("python", "pythonw"):
        return said
    try:
        if cmdline is None:
            import psutil
            cmdline = psutil.Process(pid).cmdline()
    except Exception:
        return said
    line = " ".join(cmdline[1:]).replace("\\", "/").lower()
    for word, job in _PY_JOBS:
        if word in line:
            return job
    script = next((a for a in cmdline[1:] if a.lower().endswith(".py")), "")
    if script:
        return f"a Python script, {script.replace(chr(92), '/').rsplit('/', 1)[-1]}"
    mod = next((cmdline[i + 1] for i, a in enumerate(cmdline[:-1]) if a == "-m"), "")
    return f"a Python program, {mod}" if mod else said


class ThermalWatch:
    def __init__(self) -> None:
        self.hot_run = 0
        self.last_hot_at = 0.0
        self.load_since = 0.0
        self.load_snap: dict = {}
        self.last_idle_at = 0.0
        self.samples = 0

    # injectable for the gate
    def _read(self):
        from tools import thermals
        return thermals.read()

    def _cpu_pct(self) -> float:
        import psutil
        return float(psutil.cpu_percent(interval=None))

    def _idle_s(self) -> float:
        from proactive import user_idle_seconds
        return float(user_idle_seconds())

    def _rendering(self) -> bool:
        try:
            from render_queue import queue
            return bool(queue.busy)
        except Exception:
            return False

    async def _deliver(self, text: str, tier: str, key: str) -> None:
        from delivery import delivery
        await delivery.deliver(text, tier, key=key, subject="machine")

    async def step(self, now: float | None = None) -> str | None:
        """One sample. Returns what was said (for the gate), or None."""
        now = time.time() if now is None else now
        self.samples += 1
        from tools import thermals
        r = None
        try:
            r = self._read()
        except Exception:
            r = None
        said = None

        # ---- hot
        t = thermals.hottest(r) if r and (r.get("age_s") is None or r["age_s"] <= thermals.STALE_S) else None
        if t is not None and t >= thermals.HOT_C:
            self.hot_run += 1
        else:
            self.hot_run = 0
        if self.hot_run >= HOT_SAMPLES and now - self.last_hot_at > HOT_EVERY_S:
            self.last_hot_at = now
            which = "processor" if (r.get("cpu_c") or 0) >= (r.get("gpu_c") or 0) else "graphics chip"
            top = ""
            try:
                a = await asyncio.to_thread(cpu_snapshot)     # every process: off the loop
                await asyncio.sleep(1.0)
                pid, name, _ = busiest_pid(a, await asyncio.to_thread(cpu_snapshot))
                top = f" The busiest thing running is {describe(pid, name)}." if name else ""
            except Exception:
                pass
            said = (f"The {which} is at {t:.0f} degrees, sir - close to where it slows itself down."
                    + top)
            from delivery import ALERT
            await self._deliver(said, ALERT, key=f"thermal-hot:{int(now // HOT_EVERY_S)}")

        # ---- busy while he is away
        try:
            pct = self._cpu_pct()
            away = self._idle_s() >= IDLE_AWAY_S
        except Exception:
            return said
        if pct >= IDLE_LOAD_PCT and away and not self._rendering():
            if not self.load_since:
                self.load_since = now
                try:
                    self.load_snap = await asyncio.to_thread(cpu_snapshot)
                except Exception:
                    self.load_snap = {}
            elif now - self.load_since >= IDLE_LOAD_S and now - self.last_idle_at > IDLE_EVERY_S:
                self.last_idle_at = now
                mins = int((now - self.load_since) // 60)
                name, pid = "", 0
                try:
                    pid, name, _ = busiest_pid(self.load_snap, await asyncio.to_thread(cpu_snapshot))
                except Exception:
                    log.debug("busiest process unknown", exc_info=True)
                who = f": {describe(pid, name)} was using most of it" if name else ""
                said = (f"While you were away, the processor ran above half for {mins} minutes{who}. "
                        "That's what keeps the fans going.")
                from delivery import NOTABLE
                await self._deliver(said, NOTABLE, key=f"thermal-idle:{int(now // IDLE_EVERY_S)}")
                self.load_since, self.load_snap = 0.0, {}
        else:
            self.load_since, self.load_snap = 0.0, {}
        return said

    async def run(self) -> None:
        await asyncio.sleep(60)             # let startup finish first
        try:
            self._cpu_pct()                 # psutil's first reading is meaningless
        except Exception:
            pass
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("thermal watch sample failed", exc_info=True)
            await asyncio.sleep(SAMPLE_S)


watch = ThermalWatch()
