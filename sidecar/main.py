"""JARVIS sidecar entrypoint — FastAPI + WebSocket server on loopback.

Launched and supervised by the Tauri (Rust) core. Never exposed off-machine.
Usage: python main.py --port 8790 --token <session-token>
"""
from __future__ import annotations

import argparse
import os
import asyncio
import logging
import logging.handlers
import sys
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect

from config import LOG_DIR, config, secrets
from events import bus, spawn
from memory.store import memory
from orchestrator import orchestrator
from state_machine import State
from tasks.scheduler import scheduler
from tools import (builtin, browser_tools, handoff, memory_tools, task_tools,
                   vision_tools, web_tools, windows_tools)
from tools.registry import registry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    handlers=[
        logging.StreamHandler(),
        # 20 MB x 3, not one file forever: sidecar.log was 13.6 MB after a month
        # on a box that never restarts (2026-09-26). The newest is still
        # sidecar.log, so the grab scripts and the log readers keep working.
        logging.handlers.RotatingFileHandler(LOG_DIR / "sidecar.log", encoding="utf-8",
                                             maxBytes=20 * 1024 * 1024, backupCount=3),
    ],
)
log = logging.getLogger("jarvis.main")

# NOISE OUT OF THE LOG. The real sidecar.log was 91,000 lines, and 7,836 of
# them were the phonemizer's "words count mismatch" (Kokoro's phonemiser
# counting tokens differently from words on nearly every line; it says nothing
# about the speech) and 123 were asyncio's Windows proactor complaining that a
# pipe went away while it was closing it — which is every WebSocket close.
# Both buried the lines that mattered.
logging.getLogger("phonemizer").setLevel(logging.ERROR)


class _QuietProactor(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "_call_connection_lost" not in record.getMessage()


logging.getLogger("asyncio").addFilter(_QuietProactor())

SESSION_TOKEN = ""


@asynccontextmanager
async def lifespan(app: FastAPI):
    builtin.register_all()
    memory_tools.register_all()
    windows_tools.register_all()
    web_tools.register_all()
    task_tools.register_all()
    vision_tools.register_all()
    browser_tools.register_all()
    handoff.register_all()
    from tools import camera_tools, file_tools, market_tools, news_tools, weather
    from tools import documents, image_tools, office
    documents.register_all()          # write and read Word, Excel, PDF, text
    office.register_all()             # work IN the document he already has open
    image_tools.register_all()        # DRAW a picture, locally
    file_tools.register_all()
    weather.register_all()
    camera_tools.register_all()   # the webcam view; the device stays shut until asked
    market_tools.register_all()   # quotes/analysts: realm 2, never cached
    import market_intel
    market_intel.register_all()   # the market as a story: desks, experts, what's ahead
    news_tools.register_all()     # keyless RSS
    # The Evolution (2026-09-01). Registered as stubs in Phase 0 on purpose: the
    # wiring is proved by the gated build BEFORE any of them has behaviour, so an
    # integration mistake surfaces on its own rather than buried under a feature.
    from tools import (biometric, fabrication, health, holo_tools, location, phone,
                       model_tools, projects, render_tools, vision_analyze,
                       workspace_tools)
    holo_tools.register_all()     # the holographic stage
    render_tools.register_all()   # ...and the queue that fills it
    workspace_tools.register_all()   # the folder he gave JARVIS to work in
    model_tools.register_all()    # find a model somebody already made
    projects.register_all()       # phase 1
    location.register_all()       # phase 2 — rides the existing Telegram poller
    health.register_all()         # phase 2 — same poller, same allowed-chat check
    phone.register_all()          # his calendar and Reminders, the same road (2026-09-15)
    from tools import diagnostics
    diagnostics.register_all()    # "run diagnostics" (E.V., 2026-12-03)
    from tools import lab
    lab.register_all()            # "test it" after a render, and the failure log (E.V.)
    import body
    body.register_all()           # "how am I doing" against his own normal (E.V.)
    import focus
    focus.register_all()          # focus mode: hold the rest, then one summary (E.V., 2026-12-07)
    from tools import wellbeing
    wellbeing.register_all()      # screen time and a loud room, with the reason why (E.V.)
    from tools import compare
    compare.register_all()        # "compare these two" (E.V.)
    from tools import workstation
    workstation.register_all()    # every system on one HUD panel (E.V.)
    from tools import calculate
    calculate.register_all()      # exact arithmetic for physics with the working shown (E.V.)
    import company
    company.register_all()        # company mode and "do you recognise me" (E.V.)
    from tools import pulse
    pulse.register_all()          # a webcam heart-rate ESTIMATE (E.V. step 6)
    import body_fit
    body_fit.register_all()       # "measure me": a suit sized to HIM (2026-12-21)
    from tools import site_tools
    site_tools.register_all()     # "find me X on Amazon" opens it where he can see it (2026-09-22)
    from tools import text_tools
    text_tools.register_all()     # "proofread this": the clipboard, through the local model
    from tools import watch_tools
    watch_tools.register_all()    # "tell me when the download finishes": watches that outlive the sentence
    import scanner_desk
    scanner_desk.register_all()   # the scanner reflexes' internal tool (2026-11-07)
    vision_analyze.register_all() # phase 3 — reuses the existing Gemma vision model
    biometric.register_all()      # phase 4 — ADDITIVE to the spoken confirmation
    fabrication.register_all()    # phase 5 — no printer; NoPrinterBackend only
    if config.get("remote", "allow_input", default=True):
        from tools import input_tools, uia   # remote hands (R2), all risk-gated
        input_tools.register_all()
        uia.register_all()               # click by control name, not by pixel
    if os.environ.get("JARVIS_DEBUG") == "1":
        from tools.registry import Risk, Tool, registry as _reg

        async def _debug_confirm() -> dict:
            return {"ok": True, "did": "nothing (test)"}
        _reg.register(Tool(name="_debug_confirm",
                           description="test-only confirmation-gated no-op",
                           parameters={"type": "object", "properties": {}, "required": []},
                           risk=Risk.MEDIUM, handler=_debug_confirm))

        async def _debug_confirm_high() -> dict:
            return {"ok": True, "did": "nothing (high-risk test)"}
        # A HIGH-risk no-op, so phase 4's face gate can be proved END TO END on
        # the real install without driving a genuinely destructive tool. The only
        # HIGH-risk tools that exist empty the recycle bin or cut the power, and
        # neither is an acceptable way to test a security property: if the check
        # ever wrongly PASSES, the test itself does the damage it was meant to
        # prevent. Debug-only, so it never ships as a capability.
        _reg.register(Tool(name="_debug_confirm_high",
                           description="test-only HIGH-risk no-op (face-gate verification)",
                           parameters={"type": "object", "properties": {}, "required": []},
                           risk=Risk.HIGH, handler=_debug_confirm_high))
    # Everything JARVIS says on his own initiative goes through delivery, which
    # decides where he is and therefore whether to speak it or send it.
    from delivery import ALERT, delivery
    delivery.orchestrator = orchestrator
    spawn(delivery.presence_watch(), name="presence-watch")   # back after an absence: say what was held, once

    async def _announce_alert(text: str, *, key: str = "", subject: str = "") -> None:
        await delivery.deliver(text, tier=ALERT, key=key, subject=subject)

    async def _announce_reminder(text: str, *, key: str = "", occurrence: int | None = None) -> None:
        """A due reminder, in HIS words, plainly ("Time for your retainers,
        sir."). It went through the LLM from 09-01 to 11-06 and came out as
        "lace up your retainers" and, once, "put on your." - never again: no
        model rephrases a reminder (2026-11-07).

        The key "task:<id>" makes it a reminder (notify_policy): one of the two
        things allowed to make his phone sound. On Telegram it carries a "Done"
        button for this occurrence; no Done in half an hour means one quiet
        nudge (scheduler.nudge). The key is the TASK, so delivery's flood guard
        holds per task, and the ledger keeps it as "task:<id>" as before."""
        from reminder_voice import plain
        buttons = [("Done", f"done:{occurrence}")] if occurrence else None
        await delivery.deliver(plain(text), tier=ALERT, key=key, buttons=buttons)

    async def _nudge_reminder(text: str, *, key: str = "", occurrence: int | None = None) -> None:
        """The one follow-up ("nudge:<occurrence>"): silent on the phone,
        never an interruption."""
        from reminder_voice import nudge
        buttons = [("Done", f"done:{occurrence}")] if occurrence else None
        await delivery.deliver(nudge(text), tier=ALERT, key=key, buttons=buttons)

    scheduler.announce = _announce_reminder
    scheduler.nudge = _nudge_reminder
    scheduler.start()
    from mcp_client import mcp_manager
    spawn(mcp_manager.start())
    from proactive import proactive
    proactive.announce = _announce_alert

    # His shift: four briefs a day, and a quiet watch between them for the
    # things that will not wait. delivery decides where each one goes.
    from briefing import briefing
    briefing.start()
    proactive.start()
    from brain.router import brain

    async def _load_brain():
        try:
            await brain.load()
        except Exception:
            logging.getLogger("jarvis").exception("brain failed to load (LLM-only mode)")
    spawn(_load_brain())
    spawn(orchestrator.start())
    memory.prune()          # bounded transcript / audit log; knowledge is never pruned
    from tools.shortlist import shortlist
    spawn(shortlist.build(registry))   # embed tool descriptions once
    import icloud
    spawn(icloud.sync_loop())          # his calendar and Reminders, every quarter hour
    spawn(icloud.health_loop())        # his watch, via the JARVIS Health Shortcut, every five minutes
    import day_memory
    spawn(day_memory.loop())           # three sentences on the day so far, for the turn note
    import awareness as _aw
    _aw.awareness.speak = _aw.speak_via_delivery
    spawn(_aw.awareness.loop())        # notices change; speaks only in the interrupt tiers
    # His police scanner, through his own BC125AT Console (`--serve`): started
    # if it does not answer, transcribed when he is not speaking, and only
    # active danger near him interrupts (scanner_desk.py, 2026-11-07).
    spawn(scanner_desk.desk.run(), name="scanner-desk")
    # Too hot, or working hard while he is away (the night of the fans,
    # 2026-11-20) - from MSI Afterburner's shared memory (E.V., 2026-12-03).
    from tools.thermal_watch import watch as _thermal
    spawn(_thermal.run(), name="thermal-watch")
    # Two hours at the screen, a loud room, or both (E.V., 2026-12-07).
    from tools.wellbeing import wellbeing as _wellbeing
    spawn(_wellbeing.run(), name="wellbeing-watch")
    from dictation import dictation as _dict
    _dict.orchestrator = orchestrator     # so it refuses to fight a real turn
    from brain.night_school import night_school
    night_school.start(orchestrator)   # audits + curiosity + distillation while he sleeps
    if config.get("remote", "telegram", default=True):
        from remote_telegram import telegram
        telegram.start(orchestrator)   # dormant until a token is stored
    yield
    proactive.stop()
    scheduler.stop()
    from mcp_client import mcp_manager
    await mcp_manager.stop()
    from browser.session import browser
    await browser.close()
    from search_brave_web import brave_web
    await brave_web.close()
    from llm.vision_server import vision
    await vision.stop()
    await orchestrator.shutdown()


app = FastAPI(lifespan=lifespan)

from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

app.add_middleware(
    CORSMiddleware,
    # WebView2 (Tauri) and dev origins only; API is loopback + token-authed.
    allow_origins=["http://tauri.localhost", "https://tauri.localhost",
                   "http://localhost:1420", "http://127.0.0.1:1420",
                   # vite dev server (1420 is silently firewalled on this machine)
                   "http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _auth(token: str | None) -> None:
    if SESSION_TOKEN and token != SESSION_TOKEN:
        raise HTTPException(401, "bad token")


@app.post("/companion")
async def companion(body: dict, x_jarvis_token: str | None = Header(None)):
    """The HUD's own way in and out of companion mode — a double-click on the
    reactor. It goes through the same function the spoken command uses, so the
    window's shape and the sidecar's idea of what he is doing cannot drift
    apart (the conversation window depends on it)."""
    _auth(x_jarvis_token)
    from tools.office import companion_mode
    return await companion_mode(on=bool(body.get("on", True)))


@app.get("/health")
async def health():
    """State, plus the two facts a test needs before it may touch him:
    whether a test mute is on, and how long since he last spoke by voice.
    Scripts refuse to run (or to mute) while he is using him."""
    import time as _t
    from audio.io import speaker
    now = _t.time()
    lv = float(getattr(orchestrator, "last_voice_ts", 0.0) or 0.0)
    return {"ok": True, "state": orchestrator.sm.state.value,
            "muted_s": max(0.0, round(speaker.silent_until - now, 1)),
            "last_voice_s": (round(now - lv, 1) if lv else None),
            # wakes the model fired that the recogniser threw out: the room,
            # not him. Diagnostics reads it; a day of them is a noisy room,
            # a rejection of his own voice would show as one he then repeated.
            "false_wakes_rejected": int(getattr(orchestrator, "wakes_rejected", 0) or 0)}


# Mirrors credentials::KNOWN_SECRETS in the Rust core — the only names it ever pushes.
KNOWN_SECRETS = frozenset({"brave_api_key", "finnhub_api_key"})


@app.post("/secrets")
async def set_secret(body: dict, x_jarvis_token: str | None = Header(None)):
    """Rust core injects secrets from Windows Credential Manager. Memory-only."""
    _auth(x_jarvis_token)
    name, value = body.get("name"), body.get("value")
    if not name or value is None:
        raise HTTPException(400, "name and value required")
    # ONLY THE NAMES THIS PROGRAM USES. The Rust core pushes exactly two; the
    # endpoint accepted any name, which is a bag anything on loopback with the
    # token could fill. Hygiene rather than a hole — but it costs nothing.
    if name not in KNOWN_SECRETS:
        raise HTTPException(400, f"unknown secret {name!r}")
    secrets[name] = value
    return {"ok": True}


@app.post("/listen/toggle")
async def listen_toggle(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    # the hotkey and the tray both land here: reaching for him ends sleep too
    await orchestrator.wake_if_sleeping()
    await orchestrator.toggle_listen()
    return {"ok": True, "state": orchestrator.sm.state.value}


@app.post("/standby")
async def standby(x_jarvis_token: str | None = Header(None)):
    """Stop listening now, without waiting for the conversation window.

    His request: the window is deliberately short so he is not left with an
    open microphone, and this is how he closes it early when he is done
    talking. It does not hide the window — standing down is about the ears.
    """
    _auth(x_jarvis_token)
    return await orchestrator.stand_down()


@app.post("/interrupt")
async def interrupt(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    await orchestrator.interrupt()
    return {"ok": True}


@app.post("/confirm")
async def confirm(body: dict, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    ok = registry.resolve_confirmation(body.get("confirm_id", ""), bool(body.get("approved")))
    return {"ok": ok}


@app.get("/secrets")
async def which_secrets(x_jarvis_token: str | None = Header(None)):
    """WHICH secrets this session holds — names only, never values.

    The Rust core owns the credential store and pushes secrets in at startup.
    If that push is missed (it gives up after three restarts in ten minutes),
    the sidecar has no way to know it is missing one, and simply behaves as
    though the user never configured it. This lets the core reconcile.
    """
    _auth(x_jarvis_token)
    return {"present": sorted(k for k, v in secrets.items() if v)}


@app.get("/config")
async def get_config(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    return {"config": config.data}


@app.patch("/config")
async def patch_config(body: dict, x_jarvis_token: str | None = Header(None)):
    """Merge partial settings and apply them live where possible."""
    _auth(x_jarvis_token)
    from config import _merge
    old = config.data
    config.data = _merge(config.data, body)
    await asyncio.to_thread(config.save)      # a file write, off the loop

    applied = []
    if body.get("tts"):
        from audio.tts import tts
        tts.reload()
        applied.append("tts")
    if body.get("stt"):
        from audio.stt import stt
        stt.reload()
        applied.append("stt")
    if (body.get("audio") or {}).get("input_device") is not None:
        from audio.io import mic
        # Closes and reopens a PortAudio stream — driver time, not loop time.
        await asyncio.to_thread(mic.restart)
        applied.append("microphone")
    if (body.get("audio") or {}).get("output_device") is not None:
        from audio.io import speaker
        await asyncio.to_thread(speaker.close)
        applied.append("speaker")
    new_model = (body.get("llm") or {}).get("active_model")
    if new_model and new_model != (old.get("llm") or {}).get("active_model"):
        from llm.llama_server import llama
        ok = await llama.ensure(new_model)
        applied.append(f"llm:{new_model}:{'ok' if ok else 'FAILED'}")
    await bus.emit("config_changed", applied=applied)
    return {"ok": True, "applied": applied}


@app.get("/audio/devices")
async def audio_devices(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    import sounddevice as sd
    # PortAudio enumerates every endpoint on this call — 0.3-2 s on Windows —
    # and it ran on the event loop each time Settings opened.
    devs, apis = await asyncio.to_thread(lambda: (sd.query_devices(), sd.query_hostapis()))
    mme = next((i for i, h in enumerate(apis) if "MME" in h["name"].upper()), 0)
    # Only shared-mode (MME) entries: the WDM-KS/DirectSound/WASAPI duplicates
    # Windows exposes would let a user accidentally pick an exclusive-mode path.
    def _list(kind):
        seen, out = set(), []
        for i, d in enumerate(devs):
            if d[kind] <= 0 or d["hostapi"] != mme:
                continue
            nm = d["name"]
            if nm in seen or nm.startswith("Microsoft Sound Mapper") or nm.startswith("Primary Sound"):
                continue
            seen.add(nm)
            out.append({"id": i, "name": nm})
        return out
    return {
        "input": _list("max_input_channels"),
        "output": _list("max_output_channels"),
        "default_input": sd.default.device[0],
        "default_output": sd.default.device[1],
    }


@app.get("/voices")
async def voices(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from audio.tts import KOKORO_DIR, VOICES_DIR
    piper = sorted(p.stem for p in VOICES_DIR.glob("*.onnx"))
    kokoro = []
    if (KOKORO_DIR / "kokoro-v1.0.onnx").exists():
        # curated British + strongest general voices (full list is 50+), led
        # by the BLENDS: a weighted sum of two Kokoro style vectors is a voice
        # between them, and the JARVIS-like ones live between the pack voices
        # rather than in any one of them (see audio.tts.parse_voice).
        kokoro = ["bm_george:0.6+bm_lewis:0.4", "bm_daniel:0.5+bm_lewis:0.5",
                  "bm_george:0.5+bm_daniel:0.5", "bm_george:0.6+bm_fable:0.4",
                  "bm_george", "bm_fable", "bm_daniel", "bm_lewis",
                  "bf_emma", "bf_isabella", "am_michael", "af_bella"]
    active = config.get("tts", "voice")
    if active and active not in kokoro + piper and active.startswith(("bm_", "bf_", "am_", "af_")):
        kokoro.insert(0, active)          # a blend he typed himself stays pickable
    # Pocket TTS voices lead when the worker is installed: his pick is George.
    from audio.tts import POCKET_VOICES, PocketTTS
    pocket = list(POCKET_VOICES) if PocketTTS.installed() else []
    return {"voices": pocket + kokoro + piper, "active": active,
            "note": "bm_/bf_/am_/af_ voices use the Kokoro engine (higher quality); en_GB voices use Piper (lowest latency)"}


@app.post("/voices/preview")
async def voice_preview(body: dict, x_jarvis_token: str | None = Header(None)):
    """Speak a short sample in a given voice without changing settings."""
    _auth(x_jarvis_token)
    from audio.io import speaker
    from audio.tts import tts
    voice = str(body.get("voice") or config.get("tts", "voice"))
    text = str(body.get("text") or
               "Good evening. I'm JARVIS — this is how I sound.")
    if orchestrator.sm.state not in (State.IDLE, State.SLEEPING):
        return {"ok": False, "error": "busy"}
    await orchestrator.sm.to(State.SPEAKING, force=True)
    # temporarily swap the voice for this one synthesis
    prev = config.get("tts", "voice")
    config.data["tts"]["voice"] = voice
    cancel = asyncio.Event()
    orchestrator._speak_cancel = cancel
    try:
        async for chunk in tts.synthesize_stream(text, cancel):
            if cancel.is_set():
                break
            await speaker.play_chunk(chunk, tts.sample_rate)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        config.data["tts"]["voice"] = prev
        if orchestrator.sm.state == State.SPEAKING:
            await orchestrator.sm.to(State.IDLE, force=True)
    return {"ok": True, "voice": voice}


@app.get("/models")
async def models(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from llm.llama_server import llama
    return {
        "models": list(config.get("llm", "models", default={}).keys()),
        "active": llama.model_name or config.get("llm", "active_model"),
        "external": llama.external,
    }


@app.get("/brain")
async def brain_status(x_jarvis_token: str | None = Header(None)):
    """JARVIS's own brain: examples, skills, reflex/LLM split, recent learning."""
    _auth(x_jarvis_token)
    from brain.router import brain
    return brain.status()


@app.post("/brain/teach")
async def brain_teach(body: dict, x_jarvis_token: str | None = Header(None)):
    """Teach a phrasing -> skill explicitly (from the UI)."""
    _auth(x_jarvis_token)
    from brain.router import brain
    text, skill = str(body.get("text", "")), str(body.get("skill", ""))
    ok = await brain.learn(text, skill, source="user")
    return {"ok": ok, "examples": brain.example_count}


@app.post("/brain/forget_command")
async def brain_forget_command(body: dict, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from brain.router import brain
    return {"ok": await brain.forget_command(str(body.get("phrase", "")))}


@app.post("/brain/classify")
async def brain_classify(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dry-run: what would the brain do with this text? (no side effects)"""
    _auth(x_jarvis_token)
    from brain.router import brain
    d = await brain.decide(str(body.get("text", "")))
    name, conf = await brain.classify(str(body.get("text", "")))
    return {"skill": d[0].name if d else None, "args": d[1] if d else None,
            "confidence": d[2] if d else conf, "nearest": name}


@app.post("/browser/open")
async def browser_open_ep(body: dict, x_jarvis_token: str | None = Header(None)):
    """Open a page in JARVIS's in-app browser (HUD url bar / result click)."""
    _auth(x_jarvis_token)
    from browser.session import browser
    url = str(body.get("url") or "").strip()
    if not url:
        raise HTTPException(400, "url required")
    return await browser.goto(url)


@app.post("/browser/click")
async def browser_click_ep(body: dict, x_jarvis_token: str | None = Header(None)):
    """Click-through: fractional x/y on the HUD screenshot -> real click in the hidden browser."""
    _auth(x_jarvis_token)
    from browser.session import browser
    return await browser.click_at(float(body.get("x", 0)), float(body.get("y", 0)))


@app.post("/browser/scroll")
async def browser_scroll_ep(body: dict, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from browser.session import browser
    return await browser.scroll_by(int(body.get("dy", 400)))


@app.post("/browser/type")
async def browser_type_ep(body: dict, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from browser.session import browser
    return await browser.type_keys(str(body.get("text", "")), bool(body.get("enter", False)))


@app.post("/browser/back")
async def browser_back_ep(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from browser.session import browser
    return await browser.back()


@app.get("/files")
async def files_list(path: str = "downloads", x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tools import file_tools
    return await file_tools.list_folder(path)


@app.get("/files/search")
async def files_search(q: str, folder: str | None = None, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tools import file_tools
    return await file_tools.find_files(q, folder)


@app.get("/files/preview")
async def files_preview(path: str, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tools import file_tools
    return await file_tools.preview_file(path)


@app.post("/files/op")
async def files_op(body: dict, x_jarvis_token: str | None = Header(None)):
    """HUD-initiated file operations (the user clicked, so no voice confirmation)."""
    _auth(x_jarvis_token)
    from tools import file_tools
    op = body.get("op")
    if op == "rename":
        return await file_tools.rename_file(body["path"], body["new_name"])
    if op == "move":
        return await file_tools.move_file(body["path"], body["destination"])
    if op == "delete":
        return await file_tools.delete_file(body["path"])
    if op == "open":
        return await file_tools.open_with_windows(body["path"])
    raise HTTPException(400, "unknown op")


@app.get("/windows")
async def windows_list(thumbs: int = 1, x_jarvis_token: str | None = Header(None)):
    """Open windows with live thumbnails for the APPS view."""
    _auth(x_jarvis_token)
    from tools.window_thumbs import windows_with_thumbs
    return {"windows": await asyncio.to_thread(windows_with_thumbs, False, bool(thumbs))}


@app.post("/windows/act")
async def windows_act(body: dict, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tools.window_thumbs import act
    return await asyncio.to_thread(act, int(body.get("hwnd", 0)), str(body.get("action", "focus")))


@app.get("/system")
async def system_snapshot(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tools.system_panel import snapshot
    return await asyncio.to_thread(snapshot)


@app.post("/system/volume")
async def system_volume(body: dict, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tools.windows_tools import set_volume
    return await asyncio.to_thread(set_volume, int(body.get("percent", 50)))


@app.post("/system/mute")
async def system_mute(body: dict, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tools.windows_tools import set_mute
    return await asyncio.to_thread(set_mute, bool(body.get("muted", True)))


@app.post("/system/power")
async def system_power(body: dict, x_jarvis_token: str | None = Header(None)):
    """Power actions from the HUD (the user clicked and confirmed in the UI)."""
    _auth(x_jarvis_token)
    from tools.windows_tools import lock_computer, power_action
    action = str(body.get("action", ""))
    if action == "lock":
        return await asyncio.to_thread(lock_computer)
    if action in ("sleep", "restart", "shutdown"):
        return await asyncio.to_thread(power_action, action)
    raise HTTPException(400, "unknown action")


@app.get("/diagnostics")
async def diagnostics(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from diagnostics import run_diagnostics
    return {"checks": await run_diagnostics()}


@app.post("/repair")
async def repair_subsystem(body: dict, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from diagnostics import repair
    result = await repair(body.get("subsystem", ""))
    await bus.emit("repair", subsystem=body.get("subsystem"), **result)
    return result


@app.get("/stats")
async def stats(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    import psutil
    from llm.llama_server import llama
    vm = psutil.virtual_memory()
    return {
        # interval=None returns the utilisation since the LAST call instead of
        # sleeping 100 ms on the event loop — which this did on every /stats
        # poll, every few seconds, for as long as the HUD was open.
        "cpu": psutil.cpu_percent(interval=None),
        "ram_percent": vm.percent,
        "ram_used_gb": round(vm.used / 1e9, 1),
        "model": llama.model_name,
        "model_external": llama.external,
        "state": orchestrator.sm.state.value,
        "wake_mode": config.get("wake", "mode"),
    }


@app.get("/facts")
async def list_facts(x_jarvis_token: str | None = Header(None)):
    """The fact store with receipts — realm 1 of docs/BRAIN_ROADMAP.md."""
    _auth(x_jarvis_token)
    from brain.facts import facts
    return {"facts": facts.list_all(), "stats": facts.stats}


@app.delete("/facts/{fact_id}")
async def delete_fact(fact_id: int, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from brain.facts import facts
    facts.delete(fact_id)
    return {"ok": True}


@app.post("/remote/telegram/token")
async def set_telegram_token(body: dict, x_jarvis_token: str | None = Header(None)):
    """Store the bot token (DPAPI-encrypted) and start the bridge. The token never
    touches config.json or logs."""
    _auth(x_jarvis_token)
    from remote_telegram import telegram
    token = str(body.get("token", "")).strip()
    if not token or ":" not in token:
        raise HTTPException(400, "that does not look like a bot token")
    return await telegram.set_token(token)


@app.get("/remote/telegram/status")
async def telegram_status(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from remote_telegram import telegram
    return telegram.status()


@app.post("/remote/telegram/unpair")
async def telegram_unpair(x_jarvis_token: str | None = Header(None)):
    """Forget the paired chat; a new pairing code is issued on next start."""
    _auth(x_jarvis_token)
    from remote_telegram import telegram
    config.set("remote", "telegram_chat_id", value=None)
    import secrets as _s
    telegram.pairing_code = f"{_s.randbelow(1000000):06d}"
    return {"ok": True, "pairing_code": telegram.pairing_code}


@app.post("/dictation/start")
async def dictation_start(x_jarvis_token: str | None = Header(None)):
    """Hotkey pressed: start capturing for dictation (no turn, no reply)."""
    _auth(x_jarvis_token)
    from dictation import dictation
    return await dictation.start()


@app.post("/dictation/stop")
async def dictation_stop(x_jarvis_token: str | None = Header(None)):
    """Hotkey released: transcribe and paste into the focused app."""
    _auth(x_jarvis_token)
    from dictation import dictation
    return await dictation.stop()


@app.get("/turnstats")
async def turn_stats(days: int = 7, x_jarvis_token: str | None = Header(None)):
    """Which turns wake the LLM and what they cost (brain roadmap stage 1)."""
    _auth(x_jarvis_token)
    return memory.turn_stats_summary(max(1, min(90, days)))


@app.get("/tasks")
async def tasks_list(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tasks.scheduler import scheduler
    return {"tasks": scheduler.list_pending()}


@app.delete("/tasks/{task_id}")
async def tasks_cancel(task_id: int, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from tasks.scheduler import scheduler
    return {"ok": scheduler.cancel(task_id)}


@app.get("/memory")
async def memory_list(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    # the folder too: the files are the truth, and the panel says where they are
    return {"memories": memory.list_all(), "folder": str(memory.vault)}


@app.delete("/memory/{memory_id}")
async def memory_forget(memory_id: int, x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    return {"ok": memory.forget(memory_id)}


@app.patch("/memory/{memory_id}")
async def memory_update(memory_id: int, body: dict,
                        x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    ok = True
    if "pinned" in body:
        ok = memory.set_pinned(memory_id, bool(body["pinned"])) and ok
    if body.get("content"):
        ok = await memory.update_content(memory_id, str(body["content"])) and ok
    return {"ok": ok}


@app.post("/debug/silence")
async def debug_silence(body: dict, x_jarvis_token: str | None = Header(None)):
    """Self-test: keep the speaker quiet for N seconds (turns still run end to end)."""
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from audio.io import speaker
    import time as _t
    # This clock is also what recording.py reads: while it is in the future
    # no turn writes to his transcript or turn_stats. Only tests set it.
    speaker.silent_until = _t.time() + float(body.get("seconds", 600))
    # ...and the phone. A test render finished while he was out went to
    # Telegram (2026-09-05); a mute that covered only the speaker was not a
    # mute. Emergencies still go through (delivery._deliver).
    from delivery import delivery
    delivery.mute_until = speaker.silent_until
    # ...AND THE EARS. His rule (2026-09-17): a test must not hear him or the
    # television. The microphone is stopped for the window and restarted at
    # its end; injected audio still arrives, it feeds the queue directly.
    from audio.io import mic
    secs = float(body.get("seconds", 600))
    if secs > 0:
        try:
            await asyncio.to_thread(mic.stop)
        except Exception:
            logging.getLogger("jarvis").debug("could not stop the mic for the mute", exc_info=True)

        async def _ears_back(until=speaker.silent_until):
            while _t.time() < until and speaker.silent_until == until:
                await asyncio.sleep(5)
            if speaker.silent_until <= _t.time() and mic._stream is None:
                try:
                    # bind the loop HERE, on it: a mic that was never started
                    # (a silent start) has none to fall back on off the loop -
                    # "no running event loop", 2026-12-07 20:59
                    mic._loop = mic._loop or asyncio.get_running_loop()
                    await asyncio.to_thread(mic.start)
                    logging.getLogger("jarvis").info("test mute over: microphone back on")
                except Exception:
                    logging.getLogger("jarvis").warning("microphone did not come back after the mute", exc_info=True)
        spawn(_ears_back(), name="ears-back")
    elif mic._stream is None:
        mic._loop = mic._loop or asyncio.get_running_loop()
        await asyncio.to_thread(mic.start)
    return {"ok": True, "until": speaker.silent_until, "mic": mic._stream is not None}


@app.get("/debug/ledger")
async def debug_ledger(limit: int = 50, x_jarvis_token: str | None = Header(None)):
    """Dev/test only: what JARVIS said, sent or held on his own initiative -
    so a test can PROVE nothing reached his phone, rather than assume it."""
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from delivery import delivery
    import time as _t
    # through entries(), which loads the last day from the database first -
    # a fresh process's list is empty until then, and "empty" would be a lie
    rows = delivery.entries(_t.time() - 24 * 3600)[-max(1, min(200, int(limit))):]
    return {"count": len(rows), "muted": delivery.mute_until, "ledger": rows}


@app.post("/debug/workfile")
async def debug_workfile(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only: put a small file INTO the work folder, or remove one.

    The live workbench suite needs a two-part model to prove part focus, and
    the shell the suites run from sees a virtualised AppData - a file it
    writes beside the sidecar's models is not there for the sidecar. So the
    sidecar writes it. Confined to the work folder by name (no separators),
    capped at 2 MB, base64 in, and only under JARVIS_DEBUG.
    """
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    import base64
    import re as _re
    from tools.fabrication import work_dir
    name = str(body.get("name") or "")
    if not _re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", name) or name.startswith("."):
        raise HTTPException(400, "a plain file name, nothing else")
    p = work_dir() / name
    if body.get("delete"):
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        return {"ok": True, "deleted": str(p)}
    raw = base64.b64decode(str(body.get("content_b64") or ""), validate=True)
    if len(raw) > 2_000_000:
        raise HTTPException(413, "too big for a test file")
    await asyncio.to_thread(p.write_bytes, raw)
    return {"ok": True, "path": str(p)}


@app.post("/debug/hands")
async def debug_hands(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only: feed synthetic landmark frames into the LIVE tracker.

    Nobody is in front of the camera during a silent release, so nothing
    could prove that a pinch-and-drag ends as rotate events on the HUD's
    socket. This runs the frames through the same GestureTracker and the
    same `_apply` a camera frame would - everything after MediaPipe.
    """
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from hand_control import control
    frames = body.get("frames") or []
    if not isinstance(frames, list) or len(frames) > 200:
        raise HTTPException(400, "frames: a list of up to 200")
    emitted = []
    control._tracker.reset()
    for f in frames:
        hands = f.get("hands") or []
        for h in hands:
            lm = h.get("landmarks") or []
            if len(lm) != 21:
                raise HTTPException(400, "each hand needs 21 landmarks")
            h["landmarks"] = [tuple(float(x) for x in p) for p in lm]
        for ev in control._tracker.update(hands, float(f.get("t") or 0.0)):
            await control._apply(ev)
            emitted.append(ev)
    control._tracker.reset()
    return {"ok": True, "emitted": len(emitted), "events": emitted}


@app.get("/debug/desktop")
async def debug_desktop(x_jarvis_token: str | None = Header(None)):
    """Where THIS process's keystrokes would go. A sidecar on a different
    window station or desktop from the app in front of him types into nothing,
    reports success, and no log anywhere says why — this is the one question
    that settles that, asked from inside the process that is doing the typing."""
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    import keys
    return keys.desktop_info()


@app.get("/brain/export")
async def brain_export(x_jarvis_token: str | None = Header(None)):
    """Training dataset: every user turn with the assistant reply and the tools that ran
    between them (from the audit log), as JSONL in %APPDATA%/JARVIS/dataset.jsonl.
    This is what a future LoRA fine-tune on a rented GPU would consume."""
    _auth(x_jarvis_token)

    def export() -> dict:
        # OFF THE LOOP, and not quadratic. This read the whole transcript and
        # the whole audit log synchronously on the event loop, then scanned
        # every audit row for every turn — months of turns times months of
        # tool calls, with JARVIS deaf and mute for the duration. The rows are
        # fetched in a thread and the audit log is bisected by timestamp.
        import bisect
        import json as _json
        import sqlite3 as _sq
        from config import APP_DIR, DB_PATH
        db = _sq.connect(DB_PATH)
        try:
            turns = db.execute("SELECT ts, role, content FROM transcript ORDER BY id").fetchall()
            audit = db.execute("SELECT ts, tool, args, status FROM audit_log "
                               "WHERE status='success' ORDER BY ts").fetchall()
        finally:
            db.close()
        audit_ts = [row[0] for row in audit]
        out = APP_DIR / "dataset.jsonl"
        n = 0
        with out.open("w", encoding="utf-8") as f:
            for i, (ts, role, content) in enumerate(turns):
                if role != "user":
                    continue
                reply = next(((t2, c2) for t2, r2, c2 in turns[i + 1:i + 3] if r2 == "assistant"), None)
                end = reply[0] if reply else ts + 120
                lo, hi = bisect.bisect_left(audit_ts, ts), bisect.bisect_right(audit_ts, end)
                tools = []
                for (_ta, t, a, _st) in audit[lo:hi]:
                    try:
                        tools.append({"tool": t, "args": _json.loads(a) if a else {}})
                    except ValueError:
                        tools.append({"tool": t, "args": {}})
                f.write(_json.dumps({"ts": ts, "user": content, "tools": tools,
                                     "assistant": reply[1] if reply else None},
                                    ensure_ascii=False) + chr(10))
                n += 1
        return {"ok": True, "path": str(out), "examples": n}

    return await asyncio.to_thread(export)


@app.post("/debug/view")
async def debug_view(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test: switch the HUD to a view (conversation|files|apps|system|browser|...)."""
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    await bus.emit("set_view", view=str(body.get("view", "conversation")))
    return {"ok": True}


@app.get("/debug/hud.png")
async def debug_hud_png(x_jarvis_token: str | None = Header(None)):
    """Dev/test: full-resolution capture of the JARVIS window itself (PrintWindow), so
    the agent can look at the HUD without the user's screen."""
    _auth(x_jarvis_token)
    # A screen-capture endpoint has no business existing in a normal launch, token or not.
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from fastapi.responses import Response
    from tools.window_thumbs import capture_window_png
    png = await asyncio.to_thread(capture_window_png, "JARVIS")
    if not png:
        raise HTTPException(404, "JARVIS window not found")
    return Response(content=png, media_type="image/png")


@app.post("/debug/confirm_test")
async def debug_confirm_test(x_jarvis_token: str | None = Header(None)):
    """Dev/test only: fire a MEDIUM-risk no-op so the voice yes/no confirmation flow can be
    exercised without touching power state. Returns immediately; watch the event stream."""
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from tools.registry import registry

    async def _run():
        await orchestrator.sm.to(State.EXECUTING, force=True)
        try:
            await registry.execute("_debug_confirm", {})
        finally:
            if orchestrator.sm.state != State.ERROR:
                await orchestrator.sm.to(State.IDLE, force=True)
    spawn(_run())
    return {"ok": True}


@app.post("/debug/tool")
async def debug_tool(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): run one registered tool with exact
    arguments, through the real risk gate.

    Tests that go through the model test the model's phrasing as much as the
    tool; this runs the tool itself so an end-to-end test can prove that a
    click really clicks. Confirmation still fires — approve it over /confirm
    like any other client would.
    """
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    name = (body.get("tool") or "").strip()
    if not name:
        raise HTTPException(400, "tool required")
    from tools.registry import registry as _reg
    prev = orchestrator.sm.state
    try:
        return await _reg.execute(name, body.get("args") or {})
    finally:
        # Confirmation moves the state machine — WAITING while he asks, EXECUTING
        # once approved — and it is the TURN that hands it back afterwards. There
        # is no turn here, so put it back ourselves. Left parked in EXECUTING, the
        # next thing said waits 60 s on a turn that does not exist (this is what
        # made sleep_e2e fail only inside a full suite run).
        if prev in (State.IDLE, State.SLEEPING) and orchestrator.sm.state != prev:
            await orchestrator.sm.to(prev, force=True)


@app.post("/debug/telegram_send_voice")
async def debug_telegram_send_voice(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): put a voice clip INTO the chat and return
    its file_id.

    There is no other way to test the voice-note path honestly. The bot cannot
    receive a recording he did not make, but it can send one — and Telegram
    hands back a real file_id, which the bridge then downloads and decodes
    exactly as it would his own.
    """
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from pathlib import Path as _P

    import httpx as _httpx
    from remote_telegram import API, telegram
    chat = config.get("remote", "telegram_chat_id", default=None)
    if not chat or not telegram.token:
        raise HTTPException(400, "not paired to a chat")
    path = _P(str(body.get("path") or ""))
    if not path.is_file():
        raise HTTPException(400, f"no such file: {path}")
    async with _httpx.AsyncClient(timeout=60) as c:
        r = await c.post(f"{API}/bot{telegram.token}/sendVoice",
                         data={"chat_id": str(chat), "caption": "(test clip)"},
                         files={"voice": (path.name, path.read_bytes(), "audio/ogg")})
    data = r.json()
    if not data.get("ok"):
        raise HTTPException(502, str(data.get("description"))[:200])
    return {"ok": True, "file_id": (data["result"].get("voice") or {}).get("file_id")}


@app.post("/debug/audio_playing")
async def debug_audio_playing(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): pretend another app is (or is not) making
    noise, so the wake-word guard can be tested without filling the room with it.

    The detector itself is tested against real sound by hand and in
    tests/test_output_watch.py; this is for the WIRING — that the microphone
    loop actually consults it.
    """
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from audio import output_watch
    import time as _t
    on = bool(body.get("on"))
    output_watch.reset()
    if on:
        # hold it "heard just now" and stop it looking at the real sessions
        output_watch._heard_at = _t.time() + 3600
        output_watch._last_at = _t.time() + 3600
    return {"ok": True, "pretending_audio_plays": on}


@app.post("/debug/forget_secret")
async def debug_forget_secret(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): drop a secret from THIS session's memory.

    Simulates what a restart storm does — the sidecar comes back with nothing and
    tells the user to add a key that is already in Credential Manager. The Rust
    supervisor should notice within its 20 s tick and push it back; this is the
    only way to prove that it does.
    """
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    name = str(body.get("name") or "")
    had = bool(secrets.pop(name, None))
    return {"ok": True, "forgot": name, "had_it": had}


@app.post("/debug/brief")
async def debug_brief(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): compose a brief, or run the watch, and by
    default DO NOT send it anywhere.

    Building this without a way to look at the output would have meant testing
    by sending real messages to his phone, over and over, all day.
    """
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from briefing import briefing
    if body.get("watch"):
        found = await briefing.scan()
        return {"would_send": [{"text": t, "tier": tier} for t, tier, _ in found],
                "held_for_next_brief": len(briefing._held)}
    # Both shapes, from ONE build. Returning only the spoken form made this
    # endpoint useless for the thing he actually complained about - the brief on
    # his phone - and a verification tool that cannot see the output it is meant
    # to verify is worse than none.
    # `final` builds the night brief - the one that carries the news - so what
    # he will get at 20:00 can be looked at during the day.
    # LOOKING MUST NOT CHANGE WHAT HE GETS (2026-11-12): composing consumes
    # the news held for his next brief and notes the stories picked, so a
    # look that is not sent puts both back.
    held_before = list(briefing._held)
    sections = await briefing._sections(final=bool(body.get("final")),
                                        first=bool(body.get("first")))
    text = await briefing.compose_brief(sections)
    written = await briefing.compose_brief_written(sections)
    if not body.get("send"):
        briefing._held = held_before
        briefing._picked_news = []
    if body.get("send"):
        from delivery import BRIEF, delivery
        return {"brief": text, "written": written,
                "delivery": await delivery.deliver(text, tier=BRIEF, written=written)}
    return {"brief": text, "written": written, "sent": False}


@app.post("/debug/telegram")
async def debug_telegram(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): hand the bridge an update as though it had
    arrived from his phone, so the REMOTE path can be tested end to end.

    Only the inbound half is simulated — everything the bridge sends back is a
    real message to the real chat. There is no other way to test this: the bot
    cannot receive a message from him without him sending one.
    """
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from remote_telegram import telegram
    chat = config.get("remote", "telegram_chat_id", default=None)
    if not chat:
        raise HTTPException(400, "not paired to a chat")
    if body.get("callback"):
        update = {"callback_query": {"id": "debug", "from": {"id": chat},
                                     "data": str(body["callback"])}}
    elif body.get("voice_file_id"):
        update = {"message": {"chat": {"id": chat}, "from": {"id": chat},
                              "voice": {"file_id": str(body["voice_file_id"]),
                                        "file_size": int(body.get("file_size") or 0)}}}
    else:
        update = {"message": {"chat": {"id": chat}, "from": {"id": chat},
                              "text": str(body.get("text") or "")}}
    spawn(telegram._handle_update(update), name="debug-telegram")
    return {"ok": True, "sent_as": chat}


@app.post("/debug/night_school")
async def debug_night_school(x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): run one full night-school pass right now,
    ignoring the sleep/quiet-hours conditions. Blocks until done; returns the report."""
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from brain.night_school import night_school
    return await night_school.run(force=True)


@app.get("/night_school")
async def night_school_status(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from brain.night_school import night_school
    return {"last_run": night_school._last_run_ts(), "last_report": night_school.last_report}


@app.post("/debug/llm_probe")
async def debug_llm_probe(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): ask the model one question with no tools and
    arbitrary sampling, so accuracy can be swept without a rebuild per setting."""
    _auth(x_jarvis_token)
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    from llm.prompts import system_prompt, turn_context
    from llm.provider import local_llm
    msgs = [{"role": "system", "content": system_prompt()},
            {"role": "user", "content": turn_context("") + chr(10) + str(body.get("text", ""))}]
    out = ""
    async for chunk in local_llm.stream(msgs, max_tokens=int(body.get("max_tokens", 256)),
                                        sampling=body.get("sampling") or None):
        out += chunk.text or ""
    return {"reply": out.strip()}


@app.get("/selftest")
async def selftest_report(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from config import APP_DIR
    p = APP_DIR / "selftest.json"
    if not p.exists():
        return {"ok": None, "results": []}
    import json as _json
    return _json.loads(p.read_text("utf-8"))


@app.post("/debug/inject_audio")
async def debug_inject_audio(body: dict, x_jarvis_token: str | None = Header(None)):
    """Dev/test only (JARVIS_DEBUG=1): push float32 16 kHz audio into the mic
    broadcast as if the microphone heard it. Lets the wake/capture loop be
    tested end-to-end without hardware."""
    _auth(x_jarvis_token)
    import os, base64
    if os.environ.get("JARVIS_DEBUG") != "1":
        raise HTTPException(403, "debug endpoints disabled")
    import numpy as np
    import time as _t
    from audio.io import mic
    audio = np.frombuffer(base64.b64decode(body["audio_b64"]), dtype=np.float32)
    # SAY THAT THIS IS A TEST'S AUDIO, for as long as it can still be in flight:
    # the injection itself, the 1.5 s of silence that ends the turn, and the
    # capture and transcription that follow. Anything that treats his voice as a
    # reason to stand down (the test mute, /health.last_voice_s) reads this.
    mic.injected_until = _t.time() + len(audio) / 16000 + 45.0
    # pause the hardware mic so injected audio isn't interleaved with room noise
    mic.stop()
    try:
        for i in range(0, len(audio), 1024):
            blk = audio[i:i + 1024]
            if len(blk) < 1024:
                blk = np.pad(blk, (0, 1024 - len(blk)))
            mic._put(blk.copy())
            await asyncio.sleep(1024 / 16000)  # real-time pacing
        # KEEP FEEDING SILENCE UNTIL THE TURN HAS STOPPED LISTENING. A fixed
        # 1.5 s ended while the capture was still open, and the hardware
        # microphone came back in the middle of the injected utterance: with a
        # television on, bargein_e2e "heard" the room instead of the question
        # it had just injected (2026-09-08). Silence is what a finished
        # sentence sounds like, so this ends the capture rather than
        # lengthening it - and the cap means a stuck turn cannot deafen him.
        from state_machine import State
        quiet, deadline = 0.0, _t.monotonic() + 12.0
        while _t.monotonic() < deadline:
            mic._put(np.zeros(1024, dtype=np.float32))
            await asyncio.sleep(1024 / 16000)
            quiet += 1024 / 16000
            if quiet < 1.5:
                continue
            if orchestrator.sm.state not in (State.LISTENING, State.STARTING):
                break
    finally:
        # not during a test mute: the ears stay off until it ends
        from audio.io import speaker as _spk
        if _spk.silent_until <= _t.time():
            mic.start()
    return {"ok": True, "seconds": round(len(audio) / 16000, 2)}


@app.get("/transcript")
async def transcript(limit: int = 30, scratch: int = 0,
                     x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    # the History pane asks for 200; cap so a bad param can't drag the whole DB out.
    # scratch=1 reads the unrecorded turns instead (a suite reading its own
    # answer back under record:false or the test mute); never his history.
    return {"transcript": memory.recent_transcript(max(1, min(500, limit)), scratch=bool(scratch))}


@app.get("/holo/geometry")
async def holo_geometry(version: str = "", x_jarvis_token: str | None = Header(None)):
    """The mesh currently on the stage, as flat float lists.

    A separate endpoint rather than a tool result on purpose: this is a few
    hundred kilobytes of geometry, and a tool result travels into the model's
    context. It also serves only what `show_hologram` has already opened, so the
    HUD cannot use it to read an arbitrary file off disk.
    """
    _auth(x_jarvis_token)
    from tools.holo_tools import current
    cur = current()
    if not cur.get("path"):
        return {"error": "nothing is on the stage"}
    import meshio
    if version == "prev":
        # The mesh from before the last edit (`<name>.prev.stl`, kept by
        # edit_part), for the before-and-after ghost. Still only ever the
        # model that is on the stage - a sibling of it, by construction.
        from pathlib import Path as _P
        p = _P(str(cur["path"]))
        prev = p.with_name(f"{p.stem}.prev.stl")
        if not prev.exists():
            return {"error": "no earlier version"}
        try:
            return await asyncio.to_thread(meshio.to_payload, str(prev))
        except meshio.BadMesh as e:
            return {"error": str(e)}
    try:
        # OFF THE EVENT LOOP. This is 0.48 s of numpy on a 38k-triangle mesh from
        # tier 3 — parse, weld, feature edges, centring — and it was running
        # inline. Harmless while the only models were 150-triangle brackets;
        # half a second of dead loop the moment a reconstructed mesh went up, in
        # the middle of whatever else he was saying.
        # A MODEL WITH NAMED PARTS GOES OVER AS NAMED PARTS. The manifest is
        # written beside the STL by whatever produced it — the generator
        # splitting its modules, or a fetch that pulled a whole part set — so
        # the stage does not need to know or care which one it was.
        import assembly
        from tools.holo_tools import remember_geometry
        named = assembly.read_manifest(cur["path"])
        if len(named) >= 2:
            payload = await asyncio.to_thread(meshio.assembly_payload, named)
        else:
            payload = await asyncio.to_thread(meshio.to_payload, cur["path"])
        # What the stage now knows (per-part sizes, whether it has colours)
        # goes back to the tool side, so "how big is the gauntlet" and "in
        # colour" answer from the same facts the stage is drawing.
        remember_geometry(payload)
        return payload
    except meshio.BadMesh as e:
        return {"error": str(e)}


@app.get("/holo/printcheck")
async def holo_printcheck(name: str = "", layers: bool = False,
                          x_jarvis_token: str | None = Header(None)):
    """Overhang triangles, and the real toolpath if the part has been sliced.

    Same reasoning as /holo/geometry: this is thousands of floats, so it goes to
    the HUD directly rather than through a tool result and the model's context.
    And like that endpoint it serves only what `inspect_part` has already looked
    at, so the HUD cannot use it to read an arbitrary file off disk.
    """
    _auth(x_jarvis_token)
    from tools.holo_tools import check_for, current
    got = check_for(name or (current().get("name") or ""))
    if not got:
        return {"error": "that part has not been checked"}
    rep = dict(got["report"])
    out = {"overhang_positions": rep.pop("_overhang_positions", []),
           "report": rep}
    if layers and got.get("gcode"):
        import gcode as _gc
        g = await asyncio.to_thread(_gc.parse, got["gcode"])
        # G-code is in BED coordinates — the slicer put the part in the middle of
        # a 220 mm bed, so a 20 mm cube's toolpath sits around X=110. The mesh on
        # the stage is centred on its own middle, so the toolpath is centred on
        # ITS own bounds to match. Centring both on the model's origin instead
        # would leave the preview half a bed away from the part it belongs to.
        xs = [p[i] for L in g.get("layers", []) for p in L["paths"] for i in range(0, len(p), 2)]
        ys = [p[i] for L in g.get("layers", []) for p in L["paths"] for i in range(1, len(p), 2)]
        if xs and ys:
            cx = (min(xs) + max(xs)) / 2.0
            cy = (min(ys) + max(ys)) / 2.0
            cz = g["z_max"] / 2.0
            for L in g["layers"]:
                L["z"] = round(L["z"] - cz, 3)
                L["paths"] = [[round(v - (cx if i % 2 == 0 else cy), 3)
                               for i, v in enumerate(p)] for p in L["paths"]]
        out["gcode"] = g
    return out


@app.get("/camera/status")
async def camera_status(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    from camera import camera
    return camera.status()


@app.post("/camera")
async def camera_set(body: dict, x_jarvis_token: str | None = Header(None)):
    """Turn the camera on, off, or the other way from however it is now."""
    _auth(x_jarvis_token)
    from camera import camera
    want = body.get("on")
    # Opening a USB device blocks for the best part of a second, so it goes to a
    # thread. The event loop is where he waits for answers.
    if want is None:
        return await asyncio.to_thread(camera.toggle)
    return await asyncio.to_thread(camera.start if want else camera.stop)


@app.get("/camera/stream")
async def camera_stream(token: str = "", x_jarvis_token: str | None = Header(None)):
    """The live view, as multipart JPEG.

    An <img> tag cannot send a header, so this one route also accepts the token
    as a query parameter — the same session token, on loopback only, and the
    header is still honoured when the caller can set one.
    """
    _auth(x_jarvis_token or token)
    import asyncio as _a

    from fastapi.responses import StreamingResponse

    from camera import camera

    async def frames():
        # The stream NEVER turns the camera on by itself. He said "toggle camera
        # view mode"; a page that opened the device merely by being rendered
        # would be a camera he did not ask for.
        #
        # It WAITS for each new frame rather than sleeping on its own clock.
        # Sleeping added up to another 1/15 s of lag on top of the capture path
        # and could re-send a frame the HUD already had — half of why his face
        # trailed him on screen. frame_after blocks in a thread so the event
        # loop, where he waits for answers, is never held.
        blank, seq = 0, -1
        while camera.is_on:
            data, seq = await _a.to_thread(camera.frame_after, seq, 1.0)
            if data is None:
                blank += 1
                if blank > 10:                       # ~10 s with nothing at all
                    break
                continue
            blank = 0
            yield (b"--frame\r\nContent-Type: image/jpeg\r\n"
                   b"Content-Length: " + str(len(data)).encode() + b"\r\n\r\n"
                   + data + b"\r\n")

    return StreamingResponse(
        frames(), media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store"})


@app.get("/metrics")
async def metrics(x_jarvis_token: str | None = Header(None)):
    _auth(x_jarvis_token)
    return {"summary": orchestrator.metrics.summary(),
            "recent": orchestrator.metrics.turns[-10:]}


@app.post("/text")
async def text_input(body: dict, x_jarvis_token: str | None = Header(None)):
    """Typed input path (secondary to voice) — runs the same turn pipeline."""
    _auth(x_jarvis_token)
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "text required")
    # `record: false` is how a test suite says "this exchange is not his". The
    # flag is a contextvar: the spawned turn copies it, and every transcript or
    # turn_stats write under it is skipped (recording.py). Default: his, recorded.
    import recording as _rec
    _rec_token = _rec.set_recording(body.get("record", True) not in (False, 0, "false", "no"))
    try:
        return await _text_turn(text)
    finally:
        _rec.reset(_rec_token)


async def _text_turn(text: str) -> dict:
    from tools.registry import registry as _registry
    if _registry.has_pending:
        if await orchestrator.try_voice_confirmation(text):
            return {"ok": True, "answered_confirmation": True}
        _registry.resolve_latest(False)          # a different request = implicit no
        for _ in range(50):
            if orchestrator.sm.state in (State.IDLE, State.INTERRUPTED):
                break
            await asyncio.sleep(0.1)
    # typing to him is as deliberate as saying his name: it ends sleep rather than
    # bouncing off it. Without this, sleep mode also silently disabled the text box.
    await orchestrator.wake_if_sleeping()
    # run_text_turn interrupts speech and waits out a working turn, so a typed
    # message is never silently dropped for being "busy"
    spawn(orchestrator.run_text_turn(text), name="text-turn")
    return {"ok": True}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    token = websocket.query_params.get("token", "")
    if SESSION_TOKEN and token != SESSION_TOKEN:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    await bus.attach(websocket)
    await websocket.send_json({"kind": "state", "state": orchestrator.sm.state.value})
    try:
        while True:
            await websocket.receive_text()  # client pings; content unused
    except WebSocketDisconnect:
        pass
    finally:
        await bus.detach(websocket)


def _declare_dpi_awareness() -> None:
    """Per-monitor DPI aware, before anything measures or clicks the screen.

    UIA hands back bounding rectangles in PHYSICAL pixels; a DPI-unaware
    process gets its SetCursorPos virtualised to LOGICAL ones. At 150 %
    scaling a fallback mouse click on a control without an Invoke pattern —
    text, custom, most XAML items — landed at two-thirds of the target, and
    the screenshot grid, `_screen_size` and mss disagreed about how big the
    screen was. Nothing in the sidecar declared awareness; this does, once.
    """
    try:
        import ctypes
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == -4
        if not ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)      # older fallback
    except Exception:
        logging.getLogger("jarvis").debug("could not declare DPI awareness", exc_info=True)


def main() -> None:
    global SESSION_TOKEN
    _declare_dpi_awareness()
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--token", default="")
    parser.add_argument("--token-stdin", action="store_true",
                        help="read the session token from stdin (keeps it out of argv)")
    args = parser.parse_args()
    if args.token_stdin and not args.token:
        try:
            args.token = (sys.stdin.readline() or "").strip()
        except Exception:
            args.token = ""
    # never run with auth disabled: an empty token would make every endpoint (file ops,
    # power, browser) open on loopback. If none was supplied, mint one — a manual caller
    # then has to read it from this process's command line, which is the intended bar.
    import secrets as _secrets
    SESSION_TOKEN = args.token or _secrets.token_hex(16)
    # Debug builds only: publish the token so the test harnesses can authenticate
    # (production keeps it in memory - it is never on the command line or on disk).
    if os.environ.get("JARVIS_DEBUG") == "1":
        try:
            from config import APP_DIR
            (APP_DIR / "session.token").write_text(SESSION_TOKEN, "utf-8")
        except Exception:
            pass

    import uvicorn
    # timeout_keep_alive: a second request QUEUED on a connection whose first
    # request is still running was being killed by the 5-second default, which
    # is every concurrent pair of tool calls from one client - verified
    # 2026-08-31: two quotes on one connection, second one ReadError, while two
    # separate connections both succeeded. Tools legitimately take longer than
    # five seconds.
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning",
                timeout_keep_alive=120)


if __name__ == "__main__":
    main()
