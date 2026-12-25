"""System diagnostics: real health checks per subsystem + repair actions."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import psutil

from config import APP_DIR, config, secrets

log = logging.getLogger("jarvis.diagnostics")


async def run_diagnostics() -> list[dict]:
    from audio.io import mic
    from audio.stt import stt
    from audio.tts import tts, VOICES_DIR
    from llm.llama_server import llama
    from llm.vision_server import vision
    from memory.store import memory
    from tasks.scheduler import scheduler

    checks: list[dict] = []

    def add(name: str, status: str, detail: str, repairable: bool = False):
        checks.append({"name": name, "status": status, "detail": detail,
                       "repairable": repairable})

    # LLM
    if await llama.healthy():
        src = "shared server" if llama.external else "managed"
        add("AI Engine", "ok", f"{llama.model_name} ({src})")
    else:
        add("AI Engine", "error", "llama-server not responding", repairable=True)

    # Brain (reflex router)
    try:
        from brain.router import brain
        if brain.example_count:
            st = brain.stats
            add("Brain", "ok", f"{brain.example_count} examples, {len(__import__('brain.skills', fromlist=['SKILLS']).SKILLS) - 1} skills "
                f"(reflex {st['reflex']} / llm {st['llm']}, learned {st['learned']})")
        else:
            add("Brain", "warn", "no examples loaded yet", repairable=False)
    except Exception as e:
        add("Brain", "error", f"brain unavailable: {e}")

    # STT
    add("Speech Recognition", "ok" if stt._model is not None else "warn",
        stt.label if stt._model is not None else "not loaded yet (loads on first use)",
        repairable=True)

    # TTS
    voice = str(config.get("tts", "voice"))
    if voice.startswith("en_"):
        loaded = getattr(tts.piper, "_voice", None) is not None
        available = (VOICES_DIR / f"{voice}.onnx").exists()
        engine = "Piper"
    elif tts._active() is tts.pocket:
        # it reported the voice he does not use: "george (Kokoro, loads on first
        # use)" on every check while Pocket was up and speaking (2026-12-25)
        loaded = tts.pocket.running
        available = tts.pocket.installed()
        engine = "Pocket"
    else:
        from audio.tts import KOKORO_DIR
        loaded = getattr(tts.kokoro, "_k", None) is not None
        available = (KOKORO_DIR / "kokoro-v1.0.onnx").exists()
        engine = "Kokoro"
    if loaded:
        add("Voice Synthesis", "ok", f"{voice} ({engine})")
    elif available:
        add("Voice Synthesis", "warn", f"{voice} ({engine}, loads on first use)", repairable=True)
    else:
        add("Voice Synthesis", "error", f"{engine} voice files missing — will fall back", repairable=False)

    # Microphone
    if mic._stream is None:
        add("Microphone", "error", "not capturing", repairable=True)
    elif mic.using_preferred:
        add("Microphone", "ok", f"{mic.device_name} (webcam mic)", repairable=True)
    else:
        add("Microphone", "warn", f"{mic.device_name} — webcam mic not detected, using fallback",
            repairable=True)
    # "capturing" says a stream is open; a muted endpoint keeps one open and
    # sends zeros. The endpoint's own mute flag is the only check that sees it
    # (audio/capture_mute.py, COM on its own thread).
    if mic._stream is not None:
        try:
            from audio.capture_mute import capture_muted
            muted = await asyncio.to_thread(capture_muted, mic.device_name)
        except Exception:
            muted = None
        if muted:
            add("Microphone Mute", "error", "muted at the system level — he cannot be heard",
                repairable=False)
        elif muted is None:
            add("Microphone Mute", "warn", "could not read the endpoint's mute state")
        else:
            add("Microphone Mute", "ok", "not muted")

    # Wake word
    from audio.wake import wake
    mode = config.get("wake", "mode", default="push_to_talk")
    if mode in ("wake_word", "both"):
        add("Wake Word", "ok" if wake._model is not None else "warn",
            f"'hey jarvis' active (mode: {mode})" if wake._model is not None
            else "model not loaded", repairable=False)
    else:
        add("Wake Word", "ok", "disabled (push-to-talk mode)")

    # Room audio. This one is here because when it breaks it breaks SILENTLY:
    # the check simply answers "nothing is playing" forever and the follow-up
    # window stays open to whatever is on television. It failed exactly that way
    # once (COM is per-thread, and it runs on a worker thread), so it reports
    # whether it can actually read the audio sessions rather than being trusted.
    if not config.get("wake", "ignore_while_audio_plays", default=False):
        add("Room Audio", "ok", "not used (his name is never required)")
    else:
        try:
            from audio import output_watch
            playing, who = await output_watch.scan_now()
            if output_watch._broken:
                add("Room Audio", "warn",
                    "cannot read what is playing - the follow-up window stays open")
            else:
                add("Room Audio", "ok",
                    f"{who} is playing - his name is required" if playing
                    else "nothing else is playing")
        except Exception as e:
            add("Room Audio", "warn", f"cannot read what is playing ({type(e).__name__})")

    # Markets. The key lives in Windows Credential Manager and the Rust core
    # pushes it in at startup; the sidecar only ever holds it in memory. So a
    # sidecar that restarts without that push looks exactly like a man who never
    # had a key — and tells him to go and add the one he already added. Say it
    # out loud instead of letting it degrade quietly.
    if secrets.get("finnhub_api_key"):
        add("Markets", "ok", "Finnhub key loaded")
    else:
        add("Markets", "warn",
            "no Finnhub key in this session — live prices are unavailable. If you "
            "already added one, it was lost when the sidecar restarted; reopening "
            "JARVIS restores it.")

    # Vision
    vm = Path(config.get("vision", "model",
                         default=r"C:\AI\models\gemma-3-4b-it-q4_0.gguf"))
    if vision.running:
        add("Vision", "ok", "model loaded (auto-stops when idle)")
    elif vm.exists():
        add("Vision", "ok", "available (loads on demand)")
    else:
        add("Vision", "error", "vision model files missing")

    # Web search
    from search_brave_web import brave_web
    from tools.builtin import LAST_SEARCH
    last = LAST_SEARCH
    if last.get("ts") and last.get("results") == 0:
        # the only report that reflects reality: the last search really did come back empty
        add("Web Search", "error",
            f"last search returned nothing ({last.get('provider') or 'all providers blocked'})"
            + (" — add a Brave Search API key in Settings" if not secrets.get("brave_api_key") else ""))
    elif (last.get("ts") and last.get("results")
          and str(last.get("provider") or "").lower() == "wikipedia"):
        add("Web Search", "warn",
            f"limited — {last.get('provider')} only (general web search is bot-blocked). "
            "No current prices or availability. Add a Brave Search API key in Settings.")
    elif last.get("ts") and last.get("results"):
        add("Web Search", "ok", f"{last['results']} results via {last.get('provider')}")
    elif secrets.get("brave_api_key"):
        add("Web Search", "ok", "Brave Search API key configured (untested this session)")
    elif brave_web.available:
        # it said "bot-blocked, Wikipedia only" after every restart, the night
        # DuckDuckGo had just returned nine results: report what is known
        add("Web Search", "ok", "ready, no key needed (nothing searched since I started)")
    else:
        add("Web Search", "error", "no search provider available — add a Brave Search API key in Settings")

    # Memory
    try:
        n = memory.db.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        add("Memory", "ok", f"{n} memories stored")
    except Exception as e:
        add("Memory", "error", str(e))

    # Scheduler
    add("Tasks", "ok" if scheduler._task and not scheduler._task.done() else "error",
        f"{len(scheduler.list_pending())} pending" if scheduler._task else "not running",
        repairable=True)

    # Resources
    vmem = psutil.virtual_memory()
    disk = psutil.disk_usage(str(APP_DIR.anchor))
    add("System RAM", "ok" if vmem.percent < 92 else "warn",
        f"{vmem.percent:.0f}% used ({round(vmem.used/1e9, 1)} / {round(vmem.total/1e9, 1)} GB)")
    add("Disk", "ok" if disk.percent < 90 else "warn",
        f"{disk.percent:.0f}% used, {round(disk.free/1e9)} GB free")

    return checks


async def repair(subsystem: str) -> dict:
    """Best-effort repair actions per subsystem."""
    from audio.io import mic
    from audio.stt import stt
    from audio.tts import tts
    from llm.llama_server import llama
    from tasks.scheduler import scheduler

    name = subsystem.lower()
    try:
        if name in ("ai engine", "llm"):
            await llama.stop()
            ok = await llama.ensure()
            return {"ok": ok, "action": "restarted llama-server"}
        if name in ("speech recognition", "stt"):
            stt.reload()
            await stt.warmup()
            return {"ok": True, "action": "reloaded whisper"}
        if name in ("voice synthesis", "tts"):
            tts.reload()
            await tts.warmup()
            return {"ok": True, "action": "reloaded voice"}
        if name == "microphone":
            mic.restart()
            return {"ok": True, "action": "restarted microphone"}
        if name == "tasks":
            scheduler.start()
            return {"ok": True, "action": "restarted scheduler"}
    except Exception as e:
        log.exception("repair %s failed", subsystem)
        return {"ok": False, "error": str(e)}
    return {"ok": False, "error": f"no repair action for '{subsystem}'"}
