"""His size, for things that are worn: "render me a full Spider-Man suit for my
size and height - look at me and do it that way" (2026-12-21).

Three layers, each honest about what it is:

  * HIS HEIGHT. Said once ("I'm five ten"), remembered, the measure every other
    figure hangs from. Never guessed: a fitted render without it asks.
  * PROPORTIONS FROM HEIGHT. The standard anthropometric fractions (Drillis &
    Contini, 1966: segment lengths as fractions of stature). Good for sizing a
    printed piece to within a size, and said to be estimates.
  * THE CAMERA, when the body-pose model is installed and he stands back far
    enough to be seen head to toe: his own shoulder, hip, arm and leg lengths,
    scaled by his height. Anything the camera cannot see falls back to the
    fractions, and the answer says which is which.

Circumferences (chest, waist) cannot be seen from the front by one camera. They
are not invented: he is asked for a tape measure figure if a piece needs one.

Meshes are millimetres throughout, like everything sent to a printer.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import time

log = logging.getLogger("jarvis.body_fit")

KEY = "body:measurements"
POSE_MODEL = "pose_landmarker_full.task"

# Fractions of stature (Drillis & Contini 1966; the figures in Winter's
# "Biomechanics and Motor Control of Human Movement", fig. 4.1).
RATIO = {
    "head": 0.130,            # chin to crown
    "shoulder_width": 0.259,
    "hip_width": 0.191,
    "upper_arm": 0.186,
    "forearm": 0.146,
    "hand": 0.108,
    "thigh": 0.245,
    "shank": 0.246,
    "foot": 0.152,
    "torso": 0.288,           # shoulder height (0.818) less hip height (0.530)
    "inseam": 0.470,          # floor to crotch
}

# What a worn piece's LONGEST side is, in body measurements, with the allowance
# a printed piece needs to go over the body rather than into it.
# The specific piece first: "the suit's mask" is a mask.
_PIECES = (
    (r"\b(?:mask|helmet|cowl|head|hood)s?\b", "head", 1.08, "your head"),
    (r"\b(?:glove|gauntlet|hand)s?\b", "hand", 1.20, "your hand"),
    (r"\b(?:boots?|shoes?|foot|feet)\b", "foot", 1.08, "your foot"),
    (r"\b(?:chest|torso|vest|breastplate|cuirass|chestplate)s?\b", "torso", 1.10, "your torso"),
    (r"\b(?:belt|waist)s?\b", "hip_width", 1.12, "your hips"),
    (r"\b(?:bracer|vambrace|forearm|arm ?guard)s?\b", "forearm", 1.00, "your forearm"),
    (r"\b(?:greave|shin ?guard|shin)s?\b", "shank", 1.00, "your shin"),
    (r"\b(?:cape|cloak)s?\b", "height", 0.70, "your height"),
    # the whole thing, last: worn head to toe
    (r"\b(?:suit|bodysuit|body ?suit|costume|outfit|armou?r)s?\b", "height", 1.00, "your height"),
)


# ------------------------------------------------------------------ height
_FT_IN = re.compile(
    r"\b([4-7])\s*(?:'|’|ft\.?|foot|feet|-)\s*(?:and\s+)?(\d{1,2}(?:\.\d)?)?\s*(?:\"|”|in\.?|inch(?:es)?)?", re.I)
_WORDS = {"four": 4, "five": 5, "six": 6, "seven": 7, "zero": 0, "one": 1, "two": 2, "three": 3,
          "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_FT_IN_WORDS = re.compile(
    r"\b(four|five|six|seven)\s*(?:foot|feet|ft)?\s*(?:and\s+)?"
    r"(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d{1,2})?\b", re.I)
_CM = re.compile(r"\b(1[2-9]\d|2[0-2]\d)(?:\.\d)?\s*(?:cm|centimet(?:er|re)s?)\b", re.I)
_M = re.compile(r"\b([12])\.(\d{1,2})\s*(?:m|met(?:er|re)s?)\b", re.I)
_IN = re.compile(r"\b(4\d|[5-8]\d)\s*(?:in|inch(?:es)?)\b", re.I)


def parse_height(text: str) -> float | None:
    """Centimetres from what he said: "5'10", "five ten", "178 cm", "1.78 m",
    "70 inches". None when it is not a plausible adult height."""
    t = (text or "").strip()
    if not t:
        return None
    m = _CM.search(t)
    if m:
        return round(float(re.match(r"[\d.]+", m.group(0)).group(0)), 1)
    m = _M.search(t)
    if m:
        return round(float(f"{m.group(1)}.{m.group(2)}") * 100, 1)
    m = _IN.search(t)
    if m and not _FT_IN.search(t):
        return round(int(m.group(1)) * 2.54, 1)
    m = _FT_IN.search(t)
    if m:
        ft, inch = int(m.group(1)), float(m.group(2) or 0)
        if inch < 12:
            return round((ft * 12 + inch) * 2.54, 1)
    m = _FT_IN_WORDS.search(t)
    if m:
        ft = _WORDS[m.group(1).lower()]
        raw = (m.group(2) or "0").lower()
        inch = _WORDS.get(raw, None)
        if inch is None:
            inch = int(raw) if raw.isdigit() else 0
        if inch < 12:
            return round((ft * 12 + inch) * 2.54, 1)
    return None


def feet_inches(cm: float) -> str:
    total = round(cm / 2.54)
    return f"{total // 12} foot {total % 12}" if total % 12 else f"{total // 12} foot"


# ------------------------------------------------------------------ storage
def stored() -> dict:
    """What is known of him: {height_cm, measured: {...}, source, ts} or {}."""
    try:
        import volatile
        return dict((volatile.get(KEY) or {}).get("value") or {})
    except Exception:
        log.debug("measurements unreadable", exc_info=True)
        return {}


def _save(doc: dict) -> None:
    try:
        import volatile
        volatile.put(KEY, doc, source="body_fit")
    except Exception:
        log.warning("could not keep his measurements", exc_info=True)


def estimates(height_cm: float) -> dict[str, float]:
    """Every proportion in centimetres, from height alone."""
    return {k: round(r * height_cm, 1) for k, r in RATIO.items()}


def measurements() -> dict[str, float]:
    """The best figure for each measurement: the camera's where it saw it,
    the proportions otherwise. Empty without a height."""
    doc = stored()
    h = float(doc.get("height_cm") or 0)
    if not h:
        return {}
    out = estimates(h)
    out.update({k: float(v) for k, v in (doc.get("measured") or {}).items()})
    out["height"] = h
    return out


# ------------------------------------------------------------------ the camera
def _pose_model() -> str | None:
    here = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    cands = [os.path.join(here, "models", POSE_MODEL),
             os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", POSE_MODEL)]
    appdata = os.environ.get("APPDATA")
    if appdata:
        cands.append(os.path.join(appdata, "JARVIS", "models", POSE_MODEL))
    return next((c for c in cands if os.path.exists(c)), None)


def camera_available() -> bool:
    return _pose_model() is not None


def _dist(a, b) -> float:
    return ((a.x - b.x) ** 2 + (a.y - b.y) ** 2) ** 0.5


def from_landmarks(marks, width: int, height: int, stature_cm: float) -> dict[str, float] | None:
    """Body lengths in cm from one frame's 33 pose landmarks (normalised x/y).
    None unless he is in frame head to toe - a half-seen body has no scale."""
    def ok(i):
        return getattr(marks[i], "visibility", 1.0) >= 0.5
    if len(marks) < 33 or not all(ok(i) for i in (0, 11, 12, 23, 24, 27, 28)):
        return None

    class P:
        def __init__(self, m):
            self.x, self.y = m.x * width, m.y * height
    p = [P(m) for m in marks]
    ankle_y = (p[27].y + p[28].y) / 2
    span = ankle_y - p[0].y                     # nose to ankles
    if span <= 0:
        return None
    # the nose sits at ~0.90 of stature and the ankle at ~0.039 of it
    cm_per_px = (0.90 - 0.039) * stature_cm / span
    out = {
        # joint centres sit inside the body's outline: the bony widths are
        # wider than the landmark spans by roughly these factors
        "shoulder_width": _dist(p[11], p[12]) * cm_per_px * 1.12,
        "hip_width": _dist(p[23], p[24]) * cm_per_px * 1.45,
        "torso": (((p[23].y + p[24].y) - (p[11].y + p[12].y)) / 2) * cm_per_px,
    }
    if ok(13) and ok(15) and ok(14) and ok(16):
        out["upper_arm"] = (_dist(p[11], p[13]) + _dist(p[12], p[14])) / 2 * cm_per_px
        out["forearm"] = (_dist(p[13], p[15]) + _dist(p[14], p[16])) / 2 * cm_per_px
    if ok(25) and ok(26):
        out["thigh"] = (_dist(p[23], p[25]) + _dist(p[24], p[26])) / 2 * cm_per_px
        out["shank"] = (_dist(p[25], p[27]) + _dist(p[26], p[28])) / 2 * cm_per_px
    return {k: round(v, 1) for k, v in out.items()}


def _measure_frames(cam, stature_cm: float, seconds: float = 3.0) -> dict[str, float] | None:
    """Median over a few seconds of frames; None if he was never fully seen."""
    import cv2
    import numpy as np
    # BEFORE mediapipe: its drawing helper imports matplotlib as it loads, and
    # with the stub after it the camera could never have measured him, model
    # or no model (found 2026-12-25, when the model first existed to run)
    from vision_hands import _stub_matplotlib
    _stub_matplotlib()
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision
    lm = vision.PoseLandmarker.create_from_options(
        vision.PoseLandmarkerOptions(base_options=BaseOptions(model_asset_path=_pose_model())))
    got: list[dict] = []
    end = time.time() + seconds
    seq = 0
    try:
        while time.time() < end:
            data, seq = cam.frame_after(seq, timeout=1.0)
            if not data:
                continue
            frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if frame is None:
                continue
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            res = lm.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
            if res.pose_landmarks:
                one = from_landmarks(res.pose_landmarks[0], frame.shape[1], frame.shape[0], stature_cm)
                if one:
                    got.append(one)
    finally:
        lm.close()
    if len(got) < 3:
        return None
    keys = set.intersection(*(set(g) for g in got))
    return {k: round(float(np.median([g[k] for g in got])), 1) for k in keys}


# ------------------------------------------------------------------ the tool
async def measure_me(height: str = "", use_camera: bool = True) -> dict:
    """Take his height (said now, or remembered) and, if the camera can, his
    proportions. Kept for every fitted render after."""
    doc = stored()
    said = parse_height(height) if height else None
    if height and said is None:
        return {"ok": False, "needs": "height",
                "spoken": "I didn't catch that as a height, sir. Feet and inches, or centimetres?"}
    h = said or float(doc.get("height_cm") or 0)
    if not h:
        return {"ok": False, "needs": "height",
                "spoken": "How tall are you, sir? Everything else hangs from that.",
                "instruction": "Ask his height, then call measure_me again with it."}
    if said:
        doc["height_cm"] = said
        try:
            from memory.store import memory
            await memory.remember(f"Nicholas is {feet_inches(said)} ({said:.0f} cm) tall.",
                                  category="fact", source="body_fit", confidence="high")
        except Exception:
            log.debug("height not written to memory", exc_info=True)
    seen = None
    why = ""
    if use_camera and camera_available():
        try:
            from camera import camera
            was_on = camera.is_on
            if not was_on:
                res = await asyncio.to_thread(camera.start)
                if not res.get("ok"):
                    raise RuntimeError("the camera wouldn't open")
                await asyncio.sleep(1.5)
            try:
                seen = await asyncio.to_thread(_measure_frames, camera, h)
            finally:
                if not was_on:
                    await asyncio.to_thread(camera.stop)
            if seen is None:
                why = ("I couldn't see you head to toe - step back until your feet are in the "
                       "picture and ask me again")
        except Exception as e:
            log.warning("camera measurement failed", exc_info=True)
            why = f"the camera measurement failed ({e})"
    elif use_camera:
        why = "the body-pose model isn't installed, so this is from your height alone"
    if seen:
        doc["measured"] = seen
        doc["measured_at"] = time.time()
    doc["ts"] = time.time()
    _save(doc)
    m = measurements()
    how = "measured on camera and scaled by your height" if seen else "estimated from your height"
    spoken = (f"You're {feet_inches(h)}, sir. Shoulders about {m['shoulder_width']:.0f} centimetres "
              f"across, arms about {m['upper_arm'] + m['forearm']:.0f} from shoulder to wrist, "
              f"inseam about {m['inseam']:.0f} - {how}.")
    if why:
        spoken += f" {why[0].upper()}{why[1:]}."
    return {"ok": True, "height_cm": h, "measurements": m,
            "from_camera": sorted(seen or {}), "spoken": spoken}


# ------------------------------------------------------------------ fitting a mesh
def target_for(piece: str, meas: dict[str, float] | None = None) -> tuple[float, str] | None:
    """(longest side in mm, what it was sized to) for a worn piece, or None
    when the piece is not one a body measurement sizes."""
    meas = meas if meas is not None else measurements()
    if not meas:
        return None
    t = (piece or "").lower()
    for rx, key, allow, said in _PIECES:
        if re.search(rx, t):
            cm = meas.get(key)
            if not cm:
                return None
            return round(cm * 10 * allow, 1), said
    return None


def fit_tris(tris, longest_mm: float):
    """The triangles scaled uniformly so their longest side is `longest_mm`."""
    import numpy as np
    flat = np.asarray(tris, dtype=np.float64).reshape(-1, 3)
    ext = float((flat.max(axis=0) - flat.min(axis=0)).max())
    if ext <= 0:
        return tris
    return (np.asarray(tris, dtype=np.float64) * (longest_mm / ext)).astype(np.asarray(tris).dtype)


def fit_file(path: str, piece: str, meas: dict[str, float] | None = None) -> dict:
    """Scale the STL at `path` to his body; writes `<name>.fitted.stl` beside it.
    {"stl", "longest_mm", "sized_to"} or {"error"}."""
    got = target_for(piece, meas)
    if got is None:
        return {"error": "nothing of his to size that by"}
    longest, said = got
    import meshio
    tris = meshio.load(path)
    out = re.sub(r"\.stl$", "", path, flags=re.I) + ".fitted.stl"
    meshio.write_stl(fit_tris(tris, longest), out)
    return {"stl": out, "longest_mm": longest, "sized_to": said}


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="measure_me",
        description="Measure him for something he will WEAR: his height (ask if it is not "
                    "known, and pass what he says), plus his proportions from the camera "
                    "when it can see him head to toe. Use for 'measure me', 'what are my "
                    "measurements', 'I'm five ten', and before a render sized to him.",
        parameters={"type": "object", "properties": {
            "height": {"type": "string", "description": "his height in his words, if he just said it"},
            "use_camera": {"type": "boolean", "description": "look at him with the camera (default true)"}},
            "required": []},
        risk=Risk.LOW, handler=measure_me, timeout=40))
