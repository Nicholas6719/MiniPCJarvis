"""Compare these two: two things held up to the camera, or his two newest pictures.

E.V. step 4 (approved 2026-12-03). E.V. compares two options for Peter at a
glance. His version uses the vision model already on this machine (Gemma 3 4B,
`llm.vision_server`), with one prompt that asks for what differs and what does
not, and the same honesty rule as every other look: only what is visible, no
invented brand names, "I can't tell" when it can't.

Where the two come from:

  * "compare these two pictures / screenshots / images" -> the two newest
    image files in his screenshots, Pictures, Downloads and Desktop, put side by
    side in ONE image (left and right) so the model sees them together;
  * "compare these two things / what I'm holding" -> one settled camera frame;
  * plain "compare these two" -> the pictures if two of them arrived in the
    last ten minutes (he just made them), otherwise the camera.

The camera is opened only for the look and shut again if it was off - asking is
the permission to look, exactly as "what am I holding" does.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from pathlib import Path

log = logging.getLogger("jarvis.tools.compare")

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
RECENT_S = 10 * 60
PANEL_H = 512
COMPARE_PROMPT = (
    "This image shows two things side by side: the LEFT one and the RIGHT one. "
    "Compare them for someone who cannot see them. In three or four short sentences: "
    "what each one is, how they differ (size, shape, colour, material, condition, any "
    "clearly legible text), and what they have in common. Describe only what is actually "
    "visible. If they look the same, say so. If something is blurred or too dark to make "
    "out, say that rather than guessing. Do not invent brand names or text you cannot read."
)
HELD_PROMPT = (
    "The person in this camera picture is holding up or showing two things. Compare those "
    "two things for someone who cannot see them. In three or four short sentences: what "
    "each one is, how they differ (size, shape, colour, material, condition, any clearly "
    "legible text), and what they have in common. Describe only what is actually visible. "
    "If you cannot make out two separate things, say so plainly. Do not describe the person "
    "or guess who they are, and do not invent brand names or text you cannot read."
)

_PICTURE_WORDS = re.compile(r"\b(pictures?|images?|photos?|screenshots?|screen\s*shots?|files?|renders?)\b", re.I)
_CAMERA_WORDS = re.compile(r"\b(holding|in my hands?|hands|things|objects|items|camera|these\s+two\s+(?:parts|pieces))\b", re.I)


def source_of(text: str) -> str:
    """'images', 'camera' or 'auto' from what he said."""
    t = text or ""
    if _PICTURE_WORDS.search(t):
        return "images"
    if _CAMERA_WORDS.search(t):
        return "camera"
    return "auto"


def _folders() -> list[Path]:
    home = Path.home()
    out = []
    try:
        from tools.windows_tools import SCREENSHOT_DIR
        out.append(Path(SCREENSHOT_DIR))
    except Exception:
        pass
    out += [home / "Pictures" / "Screenshots", home / "Pictures", home / "Downloads",
            home / "Desktop", home / "OneDrive" / "Pictures" / "Screenshots"]
    return out


def newest_images(n: int = 2, folders: list[Path] | None = None) -> list[Path]:
    """The n newest picture files across his usual folders (top level only)."""
    found: list[tuple[float, Path]] = []
    seen: set[str] = set()
    for d in folders if folders is not None else _folders():
        try:
            for p in d.iterdir():
                if p.suffix.lower() in IMAGE_SUFFIXES and p.is_file():
                    key = str(p.resolve()).lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append((p.stat().st_mtime, p))
        except OSError:
            continue
    found.sort(key=lambda x: x[0], reverse=True)
    return [p for _t, p in found[:n]]


def side_by_side(a: Path | bytes, b: Path | bytes, height: int = PANEL_H) -> str:
    """One JPEG, A on the left and B on the right with a gap, as base64."""
    import base64
    from PIL import Image

    def load(x):
        img = Image.open(io.BytesIO(x) if isinstance(x, (bytes, bytearray)) else x).convert("RGB")
        w = max(1, int(img.width * height / max(1, img.height)))
        return img.resize((min(w, height * 2), height))

    left, right = load(a), load(b)
    gap = 24
    canvas = Image.new("RGB", (left.width + gap + right.width, height), (255, 255, 255))
    canvas.paste(left, (0, 0))
    canvas.paste(right, (left.width + gap, 0))
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


async def _camera_frame() -> bytes | None:
    """One settled frame; opens and closes the camera only if it was off."""
    from camera import camera
    from tools.camera_tools import SETTLE_BRIGHTNESS
    was_on = camera.is_on
    if not was_on:
        res = await asyncio.to_thread(camera.start)
        if not res.get("ok"):
            return None
    try:
        import cv2
        import numpy as np
        deadline = time.time() + 6.0
        seq, good = 0, None
        while time.time() < deadline:
            jpg, seq = await asyncio.to_thread(camera.frame_after, seq, 1.0)
            if not jpg:
                continue
            img = await asyncio.to_thread(cv2.imdecode, np.frombuffer(jpg, dtype=np.uint8),
                                          cv2.IMREAD_GRAYSCALE)
            if img is not None and float(np.mean(img)) > SETTLE_BRIGHTNESS:
                good = jpg
                await asyncio.sleep(0.4)            # one more beat for focus and exposure
                jpg2, seq = await asyncio.to_thread(camera.frame_after, seq, 1.0)
                return jpg2 or good
        return good
    finally:
        if not was_on:
            await asyncio.to_thread(camera.stop)


def _camera_b64(jpg: bytes) -> str:
    import base64
    from PIL import Image
    img = Image.open(io.BytesIO(jpg)).convert("RGB")
    if img.width > 1024:
        img = img.resize((1024, int(img.height * 1024 / img.width)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


async def compare_two(source: str = "auto", text: str = "", **_kw) -> dict:
    """Never raises: a failure is a sentence he can act on."""
    src = source if source in ("images", "camera") else source_of(text)
    pics = newest_images(2) if src in ("images", "auto") else []
    if src == "auto":
        fresh = len(pics) == 2 and all(time.time() - p.stat().st_mtime <= RECENT_S for p in pics)
        src = "images" if fresh else "camera"
    if src == "images" and len(pics) < 2:
        return {"error": "no pictures", "spoken": "I couldn't find two pictures to compare, sir."}

    from llm.vision_server import vision
    if not await vision.ensure():
        return {"error": "vision unavailable",
                "spoken": "My vision model isn't available right now, sir."}
    try:
        if src == "images":
            img = await asyncio.to_thread(side_by_side, pics[0], pics[1])
            prompt = COMPARE_PROMPT
        else:
            jpg = await _camera_frame()
            if not jpg:
                return {"error": "no frame", "spoken": "I couldn't get a clear look from the camera, sir."}
            img = await asyncio.to_thread(_camera_b64, jpg)
            prompt = HELD_PROMPT
        answer = (await vision.describe(img, prompt, max_tokens=220) or "").strip()
    except Exception:
        log.exception("compare failed")
        return {"error": "compare failed", "spoken": "I couldn't make the comparison, sir."}
    if not answer:
        return {"error": "empty", "spoken": "I couldn't make either of them out, sir."}
    out = {"source": src, "spoken": answer}
    if src == "images":
        out["left"], out["right"] = str(pics[0]), str(pics[1])
        out["spoken"] = f"Your two newest pictures, the newest on the left. {answer}"
    out["results"] = [out["spoken"]]        # the announced skill speaks a second line
    return out


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    registry.register(Tool(
        name="_compare_two",
        description="(internal) compare two things held up to the camera, or his two newest pictures.",
        parameters={"type": "object", "properties": {"source": {"type": "string"},
                                                      "text": {"type": "string"}},
                    "required": []},
        risk=Risk.SAFE, handler=compare_two, timeout=120))
