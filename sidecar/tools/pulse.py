"""A heart-rate ESTIMATE from the webcam - labelled as one, every time.

E.V. step 6 (optional, approved 2026-12-03). Remote photoplethysmography:
each heartbeat changes how much green light the skin of his forehead reflects,
by a fraction of a percent. Averaged over a patch of skin for twenty seconds,
that flicker has a frequency, and the frequency is the pulse.

What makes it honest rather than a party trick:

  * It REFUSES when the room is dark. The camera's dark-room lift (CLAHE)
    rewrites the picture's brightness frame by frame, which is exactly the
    signal this reads - a number from a lifted picture would be made up.
  * It REFUSES when the signal is weak (the peak does not stand out from the
    rest of the band) or his face was missing from too many frames.
  * It says "estimate" every time, and "not a medical reading", and it is
    never stored with his watch readings or compared with his baseline. The
    watch is the instrument; this is the curiosity.

The camera is opened for the reading and shut again if it was off - asking is
the permission to look. Nothing here raises.
"""
from __future__ import annotations

import asyncio
import logging
import time

import numpy as np

log = logging.getLogger("jarvis.tools.pulse")

SECONDS = 20.0
LOW_HZ, HIGH_HZ = 0.75, 3.0          # 45 to 180 beats a minute
MIN_FACE_FRACTION = 0.8
# Peak power over the rest of the band. Simulated 2026-12-07: pure noise reads
# 2-6 (95th percentile 6), a weak real pulse (0.1 grey levels in 0.15 noise) 12+.
MIN_SNR = 9.0
DETECT_EVERY = 8                     # frames between face detections
LABEL = "That's an estimate from the camera, not a medical reading"


def forehead(box, w: int, h: int):
    """(x0, y0, x1, y1) of the forehead patch inside a face box (x, y, bw, bh)."""
    x, y, bw, bh = box
    x0, x1 = int(x + 0.30 * bw), int(x + 0.70 * bw)
    y0, y1 = int(y + 0.08 * bh), int(y + 0.24 * bh)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, x1), min(h, y1)
    if x1 - x0 < 6 or y1 - y0 < 4:
        return None
    return x0, y0, x1, y1


def bpm_from_signal(ts, green) -> dict:
    """{bpm, snr, ok, why} from timestamps and green means. Pure numpy."""
    ts = np.asarray(ts, dtype=np.float64)
    g = np.asarray(green, dtype=np.float64)
    if len(ts) < 90 or ts[-1] - ts[0] < 8.0:
        return {"ok": False, "why": "too short a reading"}
    fs = 30.0
    t = np.arange(ts[0], ts[-1], 1.0 / fs)
    sig = np.interp(t, ts, g)
    # detrend: subtract a one-second moving average (lighting drift, small moves)
    k = int(fs)
    trend = np.convolve(sig, np.ones(k) / k, mode="same")
    sig = sig - trend
    sig = sig[k:-k] if len(sig) > 3 * k else sig
    sd = float(np.std(sig))
    if sd <= 1e-9:
        return {"ok": False, "why": "no variation in the picture"}
    sig = (sig - sig.mean()) / sd
    sig = sig * np.hanning(len(sig))
    n = 1 << int(np.ceil(np.log2(len(sig) * 4)))      # zero-pad for a finer frequency grid
    spec = np.abs(np.fft.rfft(sig, n)) ** 2
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    band = (freqs >= LOW_HZ) & (freqs <= HIGH_HZ)
    if not band.any():
        return {"ok": False, "why": "no usable band"}
    bf, bp = freqs[band], spec[band]
    i = int(np.argmax(bp))
    peak = bf[i]
    near = np.abs(bf - peak) <= 0.1
    rest = bp[~near]
    snr = float(bp[near].sum() / max(1e-12, rest.mean() * near.sum())) if rest.size else 0.0
    bpm = float(peak * 60.0)
    return {"ok": snr >= MIN_SNR, "bpm": round(bpm), "snr": round(snr, 2),
            "why": "" if snr >= MIN_SNR else "the signal was too weak to trust"}


def _read(camera, presence, seconds: float, settle_s: float = 4.0) -> dict:
    """Blocking capture loop (runs in a thread).

    The dark-room lift turns on from a freshly opened camera's first frames
    (mean brightness ~8 while the shutter settles) and is re-checked once a
    second, so it gets `settle_s` to clear before the room is called dark."""
    import cv2
    until = time.time() + settle_s
    while camera._lift.active and time.time() < until:
        time.sleep(0.2)
    ts, green = [], []
    frames = with_face = 0
    roi = None
    seq = 0
    deadline = time.time() + seconds
    while time.time() < deadline:
        if camera._lift.active:
            return {"ok": False, "why": "dark"}
        jpg, seq = camera.frame_after(seq, 1.0)
        if not jpg:
            continue
        img = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        frames += 1
        h, w = img.shape[:2]
        if roi is None or frames % DETECT_EVERY == 1:
            small, faces = presence.find_faces(img)
            if faces is not None and len(faces):
                f = max(faces, key=lambda r: float(r[2]) * float(r[3]))
                sx, sy = w / float(small.shape[1]), h / float(small.shape[0])
                roi = forehead((f[0] * sx, f[1] * sy, f[2] * sx, f[3] * sy), w, h)
            else:
                roi = None
        if roi is None:
            continue
        x0, y0, x1, y1 = roi
        with_face += 1
        ts.append(time.time())
        green.append(float(img[y0:y1, x0:x1, 1].mean()))
    if frames == 0:
        return {"ok": False, "why": "no frames"}
    out = bpm_from_signal(ts, green) if green else {"ok": False, "why": "no face"}
    out["face_fraction"] = round(with_face / frames, 2)
    out["frames"] = frames
    if out.get("ok") and out["face_fraction"] < MIN_FACE_FRACTION:
        out.update(ok=False, why="your face kept leaving the frame")
    return out


def spoken(res: dict) -> str:
    why = res.get("why") or ""
    if res.get("ok"):
        return f"About {res['bpm']} beats a minute, sir. {LABEL}."
    if why == "dark":
        return ("It's too dark for a reading, sir. The camera has to brighten the picture in this "
                "light, and that would make the number up. Turn a light on and ask again.")
    if why in ("no face", "your face kept leaving the frame"):
        return "I couldn't keep your face in view, sir. Sit still facing the camera for twenty seconds and ask again."
    if why == "the signal was too weak to trust":
        return ("The signal was too weak to trust, sir, so I won't guess. Even light on your face "
                "and keeping still helps. Your watch is the better instrument for this.")
    return f"I couldn't get a reading, sir{': ' + why if why else ''}."


async def estimate_pulse(seconds: float = SECONDS, **_kw) -> dict:
    try:
        from camera import camera
        from vision_presence import presence
    except Exception:
        return {"ok": False, "spoken": "The camera isn't available, sir."}
    was_on = camera.is_on
    if not was_on:
        res = await asyncio.to_thread(camera.start)
        if not res.get("ok"):
            return {"ok": False, "spoken": "The camera wouldn't open, sir."}
        await asyncio.sleep(1.5)                # exposure settles; the dark check runs
    try:
        secs = max(10.0, min(40.0, float(seconds or SECONDS)))
        res = await asyncio.to_thread(_read, camera, presence, secs)
    except Exception:
        log.exception("pulse estimate failed")
        res = {"ok": False, "why": "the reading failed"}
    finally:
        if not was_on:
            await asyncio.to_thread(camera.stop)
    res["spoken"] = spoken(res)
    res["estimate"] = True
    res["results"] = [res["spoken"]]        # the announced skill speaks a second line
    return res


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="_estimate_pulse",
        description="(internal) webcam heart-rate ESTIMATE (rPPG); refuses in the dark or on a weak signal.",
        parameters={"type": "object", "properties": {"seconds": {"type": "number"}}, "required": []},
        risk=Risk.SAFE, handler=estimate_pulse, timeout=70))
