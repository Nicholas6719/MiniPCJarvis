"""Temperatures and load, read from MSI Afterburner's shared memory.

E.V. warns Peter his inhibitor prototype is overheating. His machine's version
(2026-12-03): Afterburner already runs at every boot and publishes every sensor
in a named shared-memory block ("MAHMSharedMemory", the documented MAHM v2
layout), so JARVIS reads it - no driver, no extra download, no admin.

Layout (little-endian): header {char[4] 'MHAM', u32 version, u32 header size,
u32 entry count, u32 entry size, i32 unix time, ...}; each entry {char[260]
name, char[260] units, char[260] localised name, char[260] localised units,
char[260] format, float value, float min, float max, u32 flags, ...}. The
value sits at byte 1300 of the entry. Verified on his machine 2026-12-03:
78 entries, 'CPU temperature' 49.9, 'GPU temperature' 46.0.

Nothing here raises. Afterburner closed means None, and None means "I can't
read the temperatures", never "the temperatures are fine".
"""
from __future__ import annotations

import logging
import mmap
import struct
import time

log = logging.getLogger("jarvis.thermals")

MAPPING = "MAHMSharedMemory"
VALUE_AT = 1300
STALE_S = 30          # Afterburner refreshes every second; older than this is frozen
# Ryzen 7 8845HS: the chip throttles at about 100 C; the 780M is on the same die.
WARM_C = 85.0
HOT_C = 92.0


def read() -> dict | None:
    """{'cpu_c', 'gpu_c', 'cpu_pct', 'gpu_pct', 'cpu_w', 'age_s'} or None."""
    try:
        head = mmap.mmap(-1, 32, MAPPING, access=mmap.ACCESS_READ)
        try:
            sig, _ver, hsz, n, esz, stamp = struct.unpack("<4sIIIIi", head[:24])
        finally:
            head.close()
        if sig not in (b"MHAM", b"MAHM") or not (0 < n < 1024) or esz < VALUE_AT + 4:
            return None
        m = mmap.mmap(-1, hsz + n * esz, MAPPING, access=mmap.ACCESS_READ)
        try:
            vals: dict[str, float] = {}
            for i in range(n):
                off = hsz + i * esz
                name = m[off:off + 260].split(b"\0", 1)[0].decode("latin-1").strip().lower()
                (v,) = struct.unpack("<f", m[off + VALUE_AT:off + VALUE_AT + 4])
                if name and v == v and abs(v) < 1e6:        # drop NaN and the 3.4e38 "no data"
                    vals[name] = float(v)
        finally:
            m.close()
    except (OSError, ValueError, struct.error):
        return None
    out = {"cpu_c": vals.get("cpu temperature"), "gpu_c": vals.get("gpu temperature"),
           "cpu_pct": vals.get("cpu usage"), "gpu_pct": vals.get("gpu usage"),
           "cpu_w": vals.get("cpu power"), "age_s": max(0.0, time.time() - stamp) if stamp > 0 else None}
    if out["cpu_c"] is None and out["gpu_c"] is None:
        return None
    return out


def hottest(r: dict | None) -> float | None:
    if not r:
        return None
    temps = [t for t in (r.get("cpu_c"), r.get("gpu_c")) if isinstance(t, (int, float))]
    return max(temps) if temps else None


def diagnostic() -> tuple[str, str, str]:
    """(status, system, sentence) for 'run diagnostics'."""
    r = read()
    if r is None:
        return "warn", "temperatures", "I can't read the temperatures - MSI Afterburner isn't running"
    if r.get("age_s") is not None and r["age_s"] > STALE_S:
        return "warn", "temperatures", "MSI Afterburner has stopped updating, so I can't trust the temperatures"
    cpu, gpu = r.get("cpu_c"), r.get("gpu_c")
    t = hottest(r) or 0.0
    said = (f"the processor is at {cpu:.0f} degrees" if cpu is not None else "") + \
           (f"{' and ' if cpu is not None else 'the '}graphics at {gpu:.0f}" if gpu is not None else "")
    if t >= HOT_C:
        return "fault", "temperatures", said + " - that's close to where the chip slows itself down"
    if t >= WARM_C:
        return "warn", "temperatures", said + " - running warm"
    return "ok", "temperatures", said
