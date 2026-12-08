"""Microphone capture and speaker playback via sounddevice, asyncio-friendly."""
from __future__ import annotations

import asyncio
import time
import logging

import concurrent.futures as cf

import numpy as np
import sounddevice as sd

from config import config

log = logging.getLogger("jarvis.audio")

MIC_RATE = 16000
MIC_BLOCK = 1024  # 64 ms
# Below this peak a block is digital silence: a muted endpoint sends exact
# zeros, a live room never sits under -80 dBFS for a minute.
DIGITAL_SILENCE = 1e-4


def refresh_devices() -> bool:
    """PortAudio caches the device list at init; re-init so hot-plugged
    devices (the webcam mic) show up. Only call with no streams open.

    AND NEVER WITH AN ORPHAN ALIVE. An output write that hung leaves its
    stream deliberately unclosed with a writer thread still inside it — the
    handle is kept on purpose, because closing it under that thread takes the
    process down with no traceback. `Pa_Terminate` closes EVERY stream, orphans
    included, which is that exact crash by another route: one sleeping
    monitor, then one quiet microphone, and the sidecar was gone. Refused here
    rather than hoped about; the caller reopens by name without a re-init."""
    if _ORPHANS or _ORPHAN_POOLS:
        log.warning("audio: not re-initialising PortAudio while %d orphaned "
                    "stream(s) may still have a writer inside them", len(_ORPHANS))
        return False
    try:
        sd._terminate()
        sd._initialize()
        return True
    except Exception as e:
        log.debug("portaudio re-init failed: %s", e)
        return False


def resolve_input_device() -> tuple[int | None, str, bool]:
    """Pick the microphone.

    Priority: explicit user choice (audio.input_device) > a device whose name
    matches audio.preferred_input_names (the webcam) > system default.
    Returns (device_index_or_None, human_name, is_preferred).
    """
    explicit = config.get("audio", "input_device")
    devs = sd.query_devices()
    hostapis = sd.query_hostapis()
    mme = next((i for i, h in enumerate(hostapis) if "MME" in h["name"].upper()), None)
    _pats = [str(x).lower() for x in config.get("audio", "preferred_input_names",
                                                default=["C920", "Webcam", "Logitech"])]
    if explicit is not None:
        try:
            chosen = devs[int(explicit)]
            # NEVER open via WDM-KS/DirectSound: remap to the MME entry of the same
            # name (shared mode). A WDM-KS open takes the device exclusively and
            # every other app gets "Device in use".
            if chosen["hostapi"] != mme:
                for i, d in enumerate(devs):
                    if d["name"] == chosen["name"] and d["hostapi"] == mme and d["max_input_channels"] > 0:
                        log.info("remapped explicit mic choice to shared-mode entry %s", i)
                        return i, d["name"], any(pat in d["name"].lower() for pat in _pats)
                # no MME twin: ignore the explicit choice rather than go exclusive
                log.warning("explicit mic %s is not a shared-mode device — ignoring", explicit)
            else:
                return int(explicit), chosen["name"], any(pat in chosen["name"].lower() for pat in _pats)
        except Exception:
            # He configured a specific microphone and is about to silently get a
            # different one. Worth knowing before he wonders why it mishears him.
            log.warning('configured input device %r could not be used', explicit,
                        exc_info=True)
    patterns = [str(x).lower() for x in
                config.get("audio", "preferred_input_names",
                           default=["C920", "Webcam", "Logitech"])]
    # ONLY shared-mode host APIs. WDM-KS opens the device EXCLUSIVELY and
    # silences it for every other app (Wispr Flow, browser mic tests...).
    allowed = {}
    for idx, h in enumerate(sd.query_hostapis()):
        n = h["name"].upper()
        if "MME" in n:
            allowed[idx] = 0
        elif "WASAPI" in n:
            allowed[idx] = 1
    candidates = []
    for i, d in enumerate(devs):
        if d["max_input_channels"] <= 0 or d["hostapi"] not in allowed:
            continue
        name = d["name"].lower()
        if any(pat in name for pat in patterns):
            candidates.append((allowed[d["hostapi"]], i, d["name"]))
    if candidates:
        candidates.sort()
        _, idx, name = candidates[0]
        return idx, name, True
    try:
        di = sd.default.device[0]
        dname = devs[di]["name"]
        # the system default IS the webcam mic — that's still "preferred"
        return None, dname, any(pat in dname.lower() for pat in patterns)
    except Exception:
        return None, "system default", False


class Microphone:
    # AUDIO A TEST PUSHED IN IS NOT HIM SPEAKING. /debug/inject_audio feeds the
    # same queue the hardware does — deliberately, so the wake and capture loops
    # are exercised for real — which left nothing downstream able to tell the
    # two apart. On 2026-09-08 that cost two suite runs: voice_ux_e2e injected a
    # wake, /health.last_voice_s said "he spoke 5s ago", and the guard that
    # exists to keep the suites off his machine stopped them on the suites' own
    # noise, one line before the barge-in test everything was waiting for.
    injected_until: float = 0.0

    """Continuous 16 kHz mono capture broadcast to any number of subscribers.

    Each consumer (utterance capture, wake-word watcher, barge-in watcher) gets
    its own queue so they never steal frames from each other.
    """

    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()
        self._stream: sd.InputStream | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.device_name: str = "not started"
        self.using_preferred: bool = False
        self.last_frame_at: float = 0.0
        # ...and the last frame that was not digital silence (see _put).
        self.last_sound_at: float = 0.0
        # True only when the last start() could not open ANY device. The device
        # watch retries on this, not on "no stream open": a stream is also
        # closed, deliberately and briefly, while a debug utterance is fed.
        self.failed: bool = False
        # HOW LOUD THE ROOM IS, a minute at a time (E.V., 2026-12-07): the mean
        # power of every block that was not JARVIS talking, as dBFS, for the
        # last 24 hours. tools/wellbeing.py compares the last half hour with
        # his own quiet. Numbers only - no audio is kept.
        import collections as _c
        self.minute_levels: _c.deque = _c.deque(maxlen=1440)   # (minute_start_ts, dbfs)
        self._lvl_minute = 0
        self._lvl_energy = 0.0
        self._lvl_count = 0
        # legacy single-consumer queue, kept for existing call sites
        self.queue: asyncio.Queue[np.ndarray] = self.subscribe()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def start(self) -> None:
        if self._stream is not None:
            return
        # The reopen paths run OFF the loop (asyncio.to_thread), where there is
        # no running loop to ask for. Since the audit of 2026-09-04, every one of
        # them failed with "no running event loop" before touching the driver:
        # the self-heal that was meant to bring the mic back never could. Keep
        # the loop we were first bound to; it is the only one there is.
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            if self._loop is None:
                raise
        try:
            self._start()
        except Exception:
            self.failed = True
            raise
        self.failed = False

    def _start(self) -> None:
        device, name, preferred = resolve_input_device()

        def _cb(indata, frames, t, status):
            if status:
                log.debug("mic status: %s", status)
            block = indata[:, 0].copy()
            try:
                self._loop.call_soon_threadsafe(self._put, block)
            except RuntimeError:
                pass

        def _open(dev):
            st = sd.InputStream(samplerate=MIC_RATE, channels=1, dtype="float32",
                                blocksize=MIC_BLOCK, device=dev, callback=_cb)
            st.start()
            return st

        try:
            self._stream = _open(device)
            api = (sd.query_hostapis()[sd.query_devices()[device]["hostapi"]]["name"]
                   if device is not None else "default")
            self.device_name, self.using_preferred = name, preferred
            log.info("microphone: %s via %s%s", name, api,
                     " (preferred webcam mic)" if preferred else "")
        except Exception as e:
            # never leave the assistant deaf: fall back to the system default
            log.warning("could not open %s (%s) — falling back to system default", name, e)
            self._stream = _open(None)
            self.device_name, self.using_preferred = "system default", False
        import time as _t
        self.last_sound_at = _t.time()   # a fresh stream gets its minute before it is called silent
        log.info("microphone started")

    def _put(self, block: np.ndarray) -> None:
        import time as _t
        self.last_frame_at = _t.time()
        # A muted endpoint keeps delivering frames - of exact zeros. Frames
        # "arriving" is what every watch judged the microphone by, so a mute
        # looked like a dead wake word. One max() per 64 ms block is the
        # cheapest honest answer to "is anything actually coming in".
        if block.size and float(abs(block).max()) > DIGITAL_SILENCE:
            self.last_sound_at = self.last_frame_at
        try:
            self._level(block, self.last_frame_at)
        except Exception:
            pass                    # a level reading must never cost a frame
        for q in list(self._subs):
            try:
                q.put_nowait(block)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(block)
                except asyncio.QueueEmpty:
                    pass

    def _level(self, block: np.ndarray, now: float) -> None:
        """Fold one block into this minute's room level. Blocks while JARVIS is
        speaking (or just finished) are left out: his own voice is not the room."""
        minute = int(now // 60)
        if minute != self._lvl_minute:
            if self._lvl_count:
                mean = self._lvl_energy / self._lvl_count
                db = 10.0 * float(np.log10(mean + 1e-12))
                self.minute_levels.append((self._lvl_minute * 60.0, db))
            self._lvl_minute = minute
            self._lvl_energy = 0.0
            self._lvl_count = 0
        if not block.size or now < self.injected_until:
            return
        try:
            if now - speaker.last_write_at < 2.0:
                return
        except Exception:
            pass
        self._lvl_energy += float(np.square(block, dtype=np.float64).sum())
        self._lvl_count += int(block.size)

    @staticmethod
    def drain_queue(q: asyncio.Queue) -> None:
        while not q.empty():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                break

    def drain(self) -> None:
        self.drain_queue(self.queue)

    def restart(self) -> None:
        """Apply a changed input device."""
        self.stop()
        self.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        # A STOPPED MIC IS NOT "STILL ON THE WEBCAM". `using_preferred` stayed
        # True across a stop, so when the reopen after it failed, the device
        # watch saw `present == using_preferred` and never tried again — deaf
        # until restart, with nothing on the HUD. Stopped means nothing chosen.
        self.using_preferred = False
        self.device_name = "not started"
        self.last_frame_at = 0.0


# --- the writer's own threads ---------------------------------------------------
# A PortAudio write that never returns leaks the thread that made it, for good.
# asyncio.to_thread uses the DEFAULT executor, which is also where all 58 of the
# sync tool handlers run - so a handful of dead output devices over a long
# session would quietly eat that pool until nothing could open a file or read the
# clipboard, and nobody would connect the two.
#
# So the audio writer gets its own small pool. When a write hangs, the worker is
# written off; once they are all written off, the pool is replaced (the old one
# is never shut down - its threads are still stuck inside the driver, and joining
# them is exactly the wait we are refusing to make).
_WRITER_THREADS = 2
_writer_pool: "cf.ThreadPoolExecutor | None" = None
_writers_lost = 0


def _writer_executor() -> "cf.ThreadPoolExecutor":
    global _writer_pool, _writers_lost
    if _writer_pool is None or _writers_lost >= _WRITER_THREADS:
        if _writer_pool is not None:
            log.warning("audio: all %d writer threads are stuck - starting a fresh "
                        "pool (the old one is abandoned, not joined)", _WRITER_THREADS)
            _ORPHAN_POOLS.append(_writer_pool)
        _writer_pool = cf.ThreadPoolExecutor(
            max_workers=_WRITER_THREADS, thread_name_prefix="jarvis-audio-write")
        _writers_lost = 0
    return _writer_pool


def _writer_lost() -> None:
    global _writers_lost
    _writers_lost += 1
    log.warning("audio: writer thread %d of %d is stuck in the driver",
                _writers_lost, _WRITER_THREADS)


_ORPHAN_POOLS: list = []


# Output streams whose writer thread never came back. They are kept - not
# closed, not dropped - because a stream freed while a PortAudio thread is
# still inside it takes the process down with no traceback. A handful of
# leaked handles over a session is the cheapest possible price for that.
_ORPHANS: list = []


class SpeakerStalled(RuntimeError):
    """The output device stopped accepting audio (unplugged / slept / switched)."""


class Speaker:
    """Plays float32 chunks; cancellable mid-stream for barge-in.

    PortAudio safety: closing a stream while another thread is blocked inside
    write() crashes natively. abort() first unblocks the writer, then the
    close happens under the write lock so the two can never overlap.
    """

    def __init__(self) -> None:
        import threading
        self._stream: sd.OutputStream | None = None
        self._rate: int | None = None
        self._wlock = threading.Lock()
        # When we last put sound into the room. The room-audio check reads the
        # OUTPUT device, which hears JARVIS too — without this he would take his
        # own voice for a television and start demanding his name back.
        self.last_write_at = 0.0
        # Clear while `wake_and_verify` is still proving the speakers are up
        # after a dark screen; a reply that arrives meanwhile waits for it
        # (bounded) instead of opening its own stream against the same
        # half-awake endpoint.
        self._settled = asyncio.Event()
        self._settled.set()

    def _ensure(self, rate: int) -> sd.OutputStream:
        if self._stream is None or self._rate != rate:
            self.close()
            device = config.get("audio", "output_device")
            t0 = time.time()
            self._stream = sd.OutputStream(
                samplerate=rate, channels=1, dtype="float32", device=device)
            self._stream.start()
            self._rate = rate
            # WHAT WAKING THE SPEAKERS COSTS. His are the monitor's, over
            # DisplayPort, asleep whenever the panel is - and the open is
            # where that time goes. Unmeasured, it looked like JARVIS
            # thinking slowly (2026-09-08).
            took = time.time() - t0
            if took > 0.25:
                log.info("output device took %d ms to open", int(took * 1000))
        return self._stream

    def prewarm(self, rate: int) -> None:
        """Open the output device NOW, off the loop, and never raise.

        Called the moment the wake word fires. The answer is one to four
        seconds away; the speakers have that long to come up, instead of the
        first syllable paying for it."""
        def _open() -> None:
            try:
                self._ensure(rate)
            except Exception:
                log.debug("prewarming the output device failed", exc_info=True)
        try:
            _writer_executor().submit(_open)
        except Exception:
            log.debug("could not schedule an output prewarm", exc_info=True)

    async def reopen_when_ready(self, rate: int, timeout: float = 2.5) -> float:
        """After a dark screen has been woken: drop any stream opened while
        the endpoint was asleep, wait for the endpoint to report ACTIVE, then
        open a fresh one. Returns the seconds waited.

        A stream bound to a sleeping DisplayPort endpoint takes every write
        and plays it nowhere - no stall, no error, no sound (2026-09-15).
        Only a stream opened AFTER the endpoint is back is worth writing to.
        When WASAPI cannot be asked, a fixed moment is given instead.
        """
        from audio.output_watch import endpoint_active
        t0 = time.time()
        # DROP IT, DO NOT CLOSE IT HERE. stream.stop() against a sleeping
        # DisplayPort endpoint blocked the EVENT LOOP for eight seconds on
        # 2026-09-17 17:55 - he said "Hey Jarvis" twice into the silence and
        # the greeting came twelve seconds late. The stale stream is handed to
        # a throwaway thread to die in its own time.
        stale, self._stream, self._rate = self._stream, None, None
        if stale is not None:
            _ORPHANS.append(stale)
            import threading

            def _shut(s=stale) -> None:
                # With the write lock in hand there is no writer inside this
                # stream, so once it is closed it is no orphan at all - and
                # leaving it on the list kept PortAudio from ever being
                # re-initialised again after the first dark-screen wake.
                # No lock (a Speaker built without __init__, as gates do)
                # means the stream cannot be proven writer-free: it closes
                # but stays on the orphan list, the safe side.
                lock = getattr(self, "_wlock", None)
                got = lock.acquire(timeout=3.0) if lock is not None else False
                try:
                    try:
                        s.abort()
                        s.close()
                    except Exception:
                        pass
                    if got:
                        try:
                            _ORPHANS.remove(s)
                        except ValueError:
                            pass
                finally:
                    if got:
                        lock.release()
            threading.Thread(target=_shut, name="jarvis-audio-stale", daemon=True).start()
        loop = asyncio.get_running_loop()
        while True:
            state = await loop.run_in_executor(_writer_executor(), endpoint_active)
            if state is None:
                await asyncio.sleep(1.5)                  # cannot ask: give it a moment
                break
            if state or time.time() - t0 >= timeout:
                break
            await asyncio.sleep(0.2)
        waited = time.time() - t0
        self.prewarm(rate)
        log.info("audio: display was dark - reopened the speakers after %d ms (endpoint %s)",
                 int(waited * 1000), {True: "active", False: "still asleep", None: "unknown"}[state])
        return waited

    # A chime the endpoint meter does not register went nowhere. Silence reads
    # 0.000 exactly; the chime at any sane volume reads well above this.
    AUDIBLE_PEAK = 0.005
    # How long a reply will wait for the speakers to be proven up.
    _SETTLE_WAIT_S = 9.0

    async def _play_measured(self, chunk: np.ndarray, rate: int) -> float | None:
        """Play one chunk and return the peak the default endpoint showed
        meanwhile (None when the meter cannot be read)."""
        from audio.output_watch import peak_sampler
        secs = len(chunk) / float(rate)

        async def _play() -> None:
            try:
                await self._play_now(chunk, rate)
            except SpeakerStalled as e:
                log.info("audio: the chime stalled while being verified: %s", e)

        peak, _ = await asyncio.gather(
            asyncio.to_thread(peak_sampler, secs + 0.3), _play())
        return peak

    async def wake_and_verify(self, chime: np.ndarray | None, chime_rate: int,
                              rate: int, deadline: float = 8.0) -> bool:
        """After a dark screen: reopen the speakers and PROVE the chime came out.

        `reopen_when_ready` trusts WASAPI's DEVICE_STATE, and on 2026-10-27
        15:53 that said ACTIVE 6 ms after the wake while the DisplayPort link
        was still coming up: the stream it opened was bound to an endpoint
        that then went away, and the chime, the greeting and "I can hear you,
        sir" all played to nothing for a minute. The only honest check is the
        outcome: play the chime and read the endpoint's own meter. Nothing
        seen means nothing heard - wait, reopen, chime again, until it is
        seen or the deadline passes. Replies wait on `_settled` meanwhile.
        """
        t0 = time.time()
        tries = 0
        self._settled.clear()
        try:
            while True:
                tries += 1
                try:
                    await self.reopen_when_ready(rate)
                except Exception:
                    log.debug("could not reopen the speakers after the wake", exc_info=True)
                if chime is None or not len(chime):
                    return True
                peak = await self._play_measured(chime, chime_rate)
                if peak is None:
                    log.info("audio: the chime was played; the endpoint meter cannot be "
                             "read here, so it is taken on trust")
                    return True
                if peak >= self.AUDIBLE_PEAK:
                    log.info("audio: the chime reached the speakers (peak %.2f) on try %d, "
                             "%d ms after the wake", peak, tries, int((time.time() - t0) * 1000))
                    return True
                if time.time() - t0 + 0.8 >= deadline:
                    log.error("audio: the chime went nowhere %d times in %.1f s (peak %.3f) - "
                              "the speakers did not come up with the display", tries,
                              time.time() - t0, peak)
                    return False
                log.info("audio: the chime went nowhere (peak %.3f) - the speakers are not "
                         "up yet; reopening", peak)
                await asyncio.sleep(0.8)
        finally:
            self._settled.set()

    def stop_playback(self) -> None:
        """Stop what is playing and STAY READY. Never closes the stream.

        `abort()` closes it, so after a barge-in the chime and then the reply
        each paid a fresh Pa_OpenStream against speakers that had just been
        told to stop - "quiet for a little bit too long, and then the audio
        kicked on", 2026-09-08. PortAudio can abort a stream and start it
        again without closing: the buffered audio is dropped, the device
        stays awake, and the next write goes straight out.
        """
        self._epoch += 1          # nothing already in flight may still play
        stream = self._stream
        if stream is None:
            return
        try:
            stream.abort()        # drops everything buffered, immediately
            stream.start()        # ...and it is open and ready for the reply
        except Exception:
            log.debug("could not restart the output stream - closing it",
                      exc_info=True)
            self._release(stream, "stop_playback")

    silent_until: float = 0.0   # self-test mode: synthesize but don't play (no 3 AM chatter)

    # How long the output is presumed unusable after a write hangs. Long enough
    # that a whole reply is routed to the phone rather than dribbling out one
    # stalled chunk at a time; short enough that plugging headphones back in is
    # noticed within a minute.
    _DEAF_OUTPUT_S = 60.0
    _deaf_output_until: float = 0.0

    # Bumped by `stop_playback`. A chunk already on its way to the device when
    # he cut in belongs to the reply he interrupted: with the stream now kept
    # OPEN across a barge-in, it would actually be heard. It is dropped by
    # comparing this against the value captured when the write was queued.
    _epoch: int = 0

    async def play_chunk(self, chunk: np.ndarray, rate: int) -> bool:
        """Play one chunk - after the speakers are settled (see wake_and_verify)."""
        if not self._settled.is_set():
            try:
                await asyncio.wait_for(self._settled.wait(), self._SETTLE_WAIT_S)
            except asyncio.TimeoutError:
                log.warning("audio: the speakers were still being verified after %.0f s; "
                            "playing anyway", self._SETTLE_WAIT_S)
        return await self._play_now(chunk, rate)

    async def _play_now(self, chunk: np.ndarray, rate: int) -> bool:
        """Play one chunk. NEVER blocks the turn forever: PortAudio's write is a
        blocking call, and when the output device disappears mid-sentence (a
        headset disconnects, the monitor speakers sleep, the default device
        changes) it never returns — on 2026-08-27 that wedged a whole turn in
        SPEAKING for 90 minutes and JARVIS answered nothing, on any channel,
        until he was restarted. A write that overruns its own audio duration by
        a wide margin means the device is gone: abort it and self-heal.

        Returns True only if audio was actually WRITTEN. Silent mode returns
        False, and callers that open a microphone "because he just heard me"
        must look at that — a mic opened after a suppressed announcement is a
        mic listening in a room nobody spoke to."""
        if time.time() < self.silent_until:
            await asyncio.sleep(len(chunk) / float(rate) * 0.25)   # keep timing roughly real
            return False
        # A device that just refused to accept audio will refuse the next chunk
        # too. Without this, every sentence pays the full write budget again to
        # rediscover the same sleeping monitor - twelve seconds a chunk, with
        # the turn stalled behind it. Fail immediately instead, so the caller
        # can fall back to the phone while the speakers are unavailable.
        if time.time() < self._deaf_output_until:
            raise SpeakerStalled("the audio output device is not accepting data")
        secs = len(chunk) / float(rate)
        epoch = self._epoch          # the playback this chunk belongs to

        async def _attempt(budget: float) -> bool:
            """One bounded write. False means the device did not take it in time.

            NOTHING here may wait on the writer lock from this thread: that is
            the deadlock that froze him for forty minutes on 2026-08-30. The
            executor call is bounded by wait_for and the stuck thread is
            abandoned, never joined.
            """
            def _write() -> None:
                # THE OPEN HAPPENS HERE TOO, on the writer thread, under the
                # same wait_for budget as the write. `_ensure` was called on
                # the event loop before this closure, and Pa_OpenStream against
                # a DisplayPort endpoint that has gone to sleep can hold for
                # seconds — which held the HUD, HTTP and the wake word with it.
                stream = self._ensure(rate)
                with self._wlock:
                    # ...and not a chunk of the reply he just interrupted. The
                    # stream is kept OPEN across a barge-in now, so a stale
                    # write would actually be heard (2026-09-08).
                    if stream.closed or epoch != self._epoch:
                        return
                    try:
                        self.last_write_at = time.time()
                        stream.write(chunk.reshape(-1, 1))
                        self.last_write_at = time.time()
                    except Exception as e:
                        log.debug("write after abort: %s", e)

            try:
                loop = asyncio.get_running_loop()
                await asyncio.wait_for(
                    loop.run_in_executor(_writer_executor(), _write), timeout=budget)
                return True
            except asyncio.TimeoutError:
                _writer_lost()        # that thread is not coming back
                self.abort()          # unblocks it, closes the stream
                self._stream = None   # reopen against the CURRENT default device
                self._rate = None
                return False

        # generous: only a dead device exceeds this
        if await _attempt(max(5.0, secs * 4 + 3.0)):
            return True

        # ONE RETRY, ON A FRESH STREAM, BEFORE GIVING UP FOR A MINUTE.
        #
        # His monitor blanks after sixty seconds and its speakers are on
        # DisplayPort, so they are asleep most of the time he is not typing —
        # and a sleeping endpoint refuses the first write and then wakes when a
        # new stream is opened against it. The attempt above has just closed the
        # old stream and cleared it, so this one opens a new one.
        #
        # On 2026-09-02 he asked for a part, heard nothing at all, and the
        # sixty-second lockout covered his entire test. One retry turns the
        # common case — speakers merely asleep — into a delay instead of silence.
        #
        # Deliberately a SHORT budget: if the device is really gone this costs
        # three seconds, not another full one. And strictly once — a retry loop
        # against a dead device is the hang this whole file exists to prevent.
        log.info("audio: the output device refused a write; reopening once")
        if await _attempt(3.0):
            log.info("audio: the device took it on a fresh stream — it was asleep")
            return True

        self._deaf_output_until = time.time() + self._DEAF_OUTPUT_S
        log.error("audio write hung twice (%.1fs of audio) — output device is not "
                  "accepting data even on a fresh stream; not trying again for %.0fs",
                  secs, self._DEAF_OUTPUT_S)
        raise SpeakerStalled("the audio output device stopped responding")

    # How long either of these will wait for the writer thread before deciding
    # it is never coming back. Short on purpose: this runs on the event loop.
    _LOCK_WAIT_S = 0.75

    def _release(self, stream, how: str) -> None:
        """Close a stream without ever blocking the caller.

        THIS IS THE ONE THAT FROZE HIM. Both of these used `with self._wlock:`,
        guarded by the comment "writer has returned; safe to close" - and on
        2026-08-30 at 19:40 the writer had NOT returned. A dead output device
        left PortAudio's blocking write stuck while holding the lock; the
        timeout handler then tried to take that same lock from the EVENT LOOP
        THREAD, and the whole assistant stopped: no speech, no HTTP, no wake
        word, for forty minutes, with the process still running so the
        supervisor never noticed.

        `stream.abort()` is supposed to unblock the writer. When the device is
        gone it does not always manage it, so waiting on the lock can never be
        unbounded. A leaked stream object costs a handle; a blocked event loop
        costs the entire assistant.
        """
        got = self._wlock.acquire(timeout=self._LOCK_WAIT_S)
        try:
            if got:
                # The writer is out. Ours to close.
                try:
                    stream.close()
                except Exception:
                    log.debug('closing the audio stream failed', exc_info=True)
            else:
                # ABANDONED, and that has to mean it. The first version of this
                # said "abandoning" in the log and then called stream.close()
                # anyway, on both paths - closing a PortAudio stream while
                # another thread is still blocked inside write() on it frees a C
                # resource out from under that thread. On 2026-08-31 at 07:01 the
                # device died again, this fix held the event loop open exactly as
                # intended, and then the process died anyway with no traceback,
                # twenty seconds later. Not closing costs a handle and a thread.
                # Closing costs the process.
                _ORPHANS.append(stream)   # and keep it alive: letting the GC
                # finalise it would close it just as surely, only later and less
                # predictably, with the writer still inside.
                log.warning("audio: writer thread still stuck after %s; abandoning "
                            "the stream (%d orphaned so far) rather than blocking "
                            "the loop or closing it underneath the writer",
                            how, len(_ORPHANS))
                # THE LOCK GOES WITH THE STREAM IT WAS GUARDING.
                #
                # That thread is stuck inside write() and is never coming back,
                # so it holds this lock forever. Keeping it as THE lock means
                # every future stream — on a device that may be perfectly
                # healthy — queues behind a dead one and times out. The retry
                # added on 2026-09-02 for sleeping DisplayPort speakers failed
                # for exactly this reason: it opened a fresh stream and then
                # blocked on the old stream's lock.
                #
                # The invariant is per-stream — do not close stream X while a
                # thread is writing to stream X — so a new stream deserves a new
                # lock. The orphan keeps the old one; it is never released again
                # (orphans are kept alive deliberately, never closed).
                import threading as _th
                self._wlock = _th.Lock()
            if self._stream is stream:
                self._stream = None
                self._rate = None
        finally:
            if got:
                self._wlock.release()

    def abort(self) -> None:
        """Immediately stop output (drops buffered audio). Never blocks."""
        stream = self._stream
        if stream is None:
            return
        try:
            stream.abort()  # asks PortAudio to unblock any in-flight write
        except Exception:
            log.debug('aborting the audio stream failed', exc_info=True)
        self._release(stream, "abort")

    def close(self) -> None:
        stream = self._stream
        if stream is None:
            return
        try:
            stream.stop()
        except Exception:
            log.debug('stopping the audio stream failed', exc_info=True)
        self._release(stream, "close")


mic = Microphone()
speaker = Speaker()
