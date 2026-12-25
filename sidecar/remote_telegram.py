"""JARVIS over Telegram — the same one JARVIS, different mouth.

Long-polls the Bot API (outbound only: no ports, no exposure) and runs incoming
messages through the EXACT turn pipeline voice uses — brain reflexes, fact
store, live web, LLM, persona. Replies with the spoken text; images, screenshots
and files ride along as real Telegram media. Risk-gated tools pause on inline
DO IT / NO buttons. Reminders and proactive alerts are pushed to the phone.

Security posture:
- The bot token is DPAPI-encrypted at rest (%APPDATA%/JARVIS/telegram.token.bin,
  decryptable only by this Windows user) — never in config.json, never in git.
- Exactly ONE chat may command JARVIS: pairing binds the first chat that sends
  /pair <code> (code printed to the log and /remote/telegram/status). Everyone
  else gets silence — not even an error, nothing to probe.
- Remote turns run with TTS suppressed (no speaking to an empty room) and the
  confirmation window widened to 120 s (phones are slower than voices).
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets as pysecrets
import time
from pathlib import Path

import httpx

from config import APP_DIR, config
from events import bus, spawn

log = logging.getLogger("jarvis.telegram")
# AT IMPORT, not at the start of the poll loop. httpx logs every request URL at
# INFO, and the bot token lives IN that URL. The poll loop silenced it — but
# `set_token` calls getMe BEFORE the loop starts, so saving a token in Settings
# wrote it to sidecar.log in plaintext exactly once, which is once too many.
logging.getLogger("httpx").setLevel(logging.WARNING)

MAX_VOICE_BYTES = 20_000_000        # Telegram's own download ceiling anyway

TOKEN_PATH = APP_DIR / "telegram.token.bin"
API = "https://api.telegram.org"


def _reply_parameters(message_id: int) -> str:
    """Thread an upload under a message, as a multipart form field (JSON).
    `reply_parameters` replaced `reply_to_message_id` in Bot API 7.0, and
    allow_sending_without_reply means a deleted parent costs the threading,
    never the upload."""
    import json
    return json.dumps({"message_id": int(message_id), "allow_sending_without_reply": True})


# ---------------------------------------------------------------- token at rest
def save_token(token: str) -> None:
    import win32crypt
    blob = win32crypt.CryptProtectData(token.encode(), "jarvis-telegram", None, None, None, 0)
    TOKEN_PATH.write_bytes(blob)


def load_token() -> str | None:
    try:
        if not TOKEN_PATH.exists():
            return None
        import win32crypt
        _, data = win32crypt.CryptUnprotectData(TOKEN_PATH.read_bytes(), None, None, None, 0)
        return data.decode()
    except Exception:
        log.exception("telegram token unreadable")
        return None



def _phone_payload(text: str) -> str | None:
    """'health', 'calendar' or 'reminders' if this is telemetry from his phone;
    None if it is something he said. Never raises: a bad detector here must
    not be able to swallow a real message or crash the poller."""
    try:
        from tools.health import looks_like_payload as _is_health
        if _is_health(text):
            return "health"
        from tools.phone import kind_of
        return kind_of(text)
    except Exception:
        log.debug("phone payload sniff failed", exc_info=True)
        return None


def _automated(text: str) -> bool:
    """A payload that names its type was sent by a Shortcut, not typed. It gets
    no receipt: at a five-minute cadence 'Logged 3 readings, sir.' is three
    hundred messages a day on his phone (2026-09-15)."""
    try:
        import json as _json
        return bool(str(_json.loads(text).get("type", "")).strip())
    except Exception:
        return False


def _health_payload(text: str) -> bool:
    """Is this telemetry rather than something he said? Never raises: a bad
    detector here must not be able to swallow a real message or crash the
    poller, so any failure answers 'no' and the text is treated as speech."""
    try:
        from tools.health import looks_like_payload
        return looks_like_payload(text)
    except Exception:
        log.debug("health payload sniff failed", exc_info=True)
        return False

# A reply that only acknowledges what he was sent. Not a request; not a turn.
ACK_ONLY = re.compile(
    # (no yes/no here: those may answer a clarifying question and must run)
    r"(?:ok|okay|k|kk|got it|noted|thanks|thank you|thx|ty|cheers|cool|alright|"
    r"all right|good|great|nice|fine|understood|roger|copy|"
    r"👍|👌|🙏|✅)[.!\s]*")


# "Done" under a reminder: the same as pressing its button.
DONE_ONLY = re.compile(
    r"(?:done|all done|did it|did that|done it|taken|took (?:them|it|my \w+)|"
    r"(?:they'?re|theyre|retainers are|retainers'?re) in|✅|✔️?)[.!\s]*")


# A REMARK ABOUT WHAT HE WAS SENT. "That's awful, thank you for telling me"
# ran as a full turn - thirty seconds - and came back "I'm sorry to hear
# that." (2026-09-14 10:42). It is an acknowledgement with feeling in it.
REMARK = re.compile(
    r"(?:oh |oh no,? |wow,? |damn,? |geez,? |jeez,? |man,? |yikes,? )?"
    r"(?:(?:that'?s|thats|that is|how|so|this is) "
    r"(?:so |really |very |pretty |just )?(?:awful|terrible|sad|horrible|tragic|crazy|wild|insane|scary|"
    r"unfortunate|good|great|interesting|nice|a shame|too bad)\b[^?]{0,50}"
    # ...thanks, as long as nothing is being ASKED after it
    r"|(?:thanks?|thank you)(?![^?]*\b(?:now|then|and|but|can|could|would|will|please|open|what|how|when|"
    r"where|why|who|tell|show|find|set|play|send)\b)[^?]{0,40})[.!\s]*")

# A message that starts the way a question does, question mark or not: he
# types "Where is it" and "Get me a location", never with the "?".
_QUESTIONISH = re.compile(
    r"^\s*(?:(?:and|so|ok|okay|jarvis|hey)[,.!]?\s+)*(?:where|what|who|whose|which|when|why|how|is|are|was|were"
    r"|any|anyone|anybody|can|could|did|do|does|has|have|will|would|should|get me|give me|tell me|send me)\b",
    re.I)


class TelegramBridge:
    def __init__(self) -> None:
        self.token: str | None = None
        self.bot_username = ""
        self.pairing_code: str | None = None
        self._task: asyncio.Task | None = None
        self._orch = None
        self._offset = 0
        self._turn_lock = asyncio.Lock()
        # collected during a remote turn by the bus listener
        self._collect: dict | None = None
        self._turn_done: asyncio.Event | None = None
        self._client: httpx.AsyncClient | None = None
        # urgent messages awaiting acknowledgement, token -> {text, at, sent}
        self._urgent: dict[str, dict] = {}

    # ------------------------------------------------------------- lifecycle
    def start(self, orchestrator) -> None:
        self._orch = orchestrator
        bus.add_listener(self._on_event)
        self.token = load_token()
        if not self.token:
            log.info("telegram bridge dormant: no token stored")
            return
        if not config.get("remote", "telegram_chat_id", default=None):
            self.pairing_code = f"{pysecrets.randbelow(1000000):06d}"
            log.info("telegram pairing code: %s", self.pairing_code)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._poll_loop())

    async def set_token(self, token: str) -> dict:
        """Verify with getMe FIRST, then store (encrypted) and (re)start polling.

        The order matters. This used to save and adopt the new token before
        asking Telegram about it, so one typo in Settings overwrote the working
        token on disk, the poller switched to the bad one, and the bridge sat
        at 401 every five seconds until he typed the right one again — while
        the endpoint had told him only that "Telegram rejected the token".
        """
        if self._orch is None:
            # The bridge was never started — remote.telegram is off in config,
            # so `start()` never ran and there is no orchestrator to hand a
            # message to. Saving a token here used to start polling anyway:
            # pairing "succeeded", and then every message he sent raised an
            # AttributeError that was swallowed, one traceback per message.
            return {"ok": False, "error": "Telegram is switched off in Settings — "
                                          "turn it on before adding a token"}
        candidate = token.strip()
        me = await self._api("getMe", _token=candidate)
        if not me:
            return {"ok": False, "error": "Telegram rejected the token"}
        await asyncio.to_thread(save_token, candidate)   # DPAPI + a file write, off the loop
        self.token = candidate
        self.bot_username = me.get("username", "")
        if not config.get("remote", "telegram_chat_id", default=None):
            self.pairing_code = f"{pysecrets.randbelow(1000000):06d}"
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._poll_loop())
        return {"ok": True, "bot": self.bot_username, "pairing_code": self.pairing_code}

    def status(self) -> dict:
        return {"configured": bool(self.token or TOKEN_PATH.exists()),
                "bot": self.bot_username,
                "paired": bool(config.get("remote", "telegram_chat_id", default=None)),
                "pairing_code": self.pairing_code,
                "polling": bool(self._task and not self._task.done())}

    # ------------------------------------------------------------- transport
    async def _api(self, method: str, http_timeout: float = 30, _token: str | None = None,
                   **params):
        """`params` go to Telegram as the JSON body; http_timeout is ours alone.
        (They used to be the same knob, which quietly disabled long polling.)
        `_token` lets set_token try a candidate without adopting it first."""
        token = _token or self.token
        if not token:
            return None
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10))
        try:
            r = await self._client.post(f"{API}/bot{token}/{method}",
                                        json=params, timeout=http_timeout)
            if r.status_code in (500, 502, 503, 504):
                # Telegram's own gateway coughing - every night near 20:11 it
                # answered with an HTML "Bad Gateway" page, and r.json() on it
                # wrote a forty-line traceback into his log. It is weather, not
                # a bug: one line, and the next poll tries again.
                log.info("telegram %s: HTTP %s from Telegram, will retry", method, r.status_code)
                return None
            data = r.json()
            if not data.get("ok"):
                log.warning("telegram %s: %s", method, data.get("description"))
                return None
            return data.get("result")
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
            log.info("telegram %s: %s, will retry", method, type(e).__name__)
            return None
        except Exception as e:
            # the type and a redacted message: the URL carries the bot token
            log.warning("telegram %s failed: %s %s", method, type(e).__name__,
                        str(e).replace(token, "<token>")[:200])
            return None

    # iCloud setup in progress: {'email': str | None, 'since': ts}; None when not.
    _icloud_pending: dict | None = None

    async def _icloud_setup(self, text: str, msg: dict, chat_id) -> bool:
        """The whole iCloud conversation. True when this message was part of it.

        "/icloud" starts it (or reports status when connected); the next message
        is read as the answer - a code on its own, or email and code in any
        order, dashes optional. The sign-in is probed before anything is kept;
        a refusal says what to check and stays in setup. Any message with a
        code in it is deleted from the chat."""
        import icloud as _ic
        t = (text or "").strip()
        low = t.lower()
        mid = msg.get("message_id")
        is_cmd = low.startswith("/icloud")
        pending = self._icloud_pending
        if pending and time.time() - pending.get("since", 0) > 1800:
            pending = self._icloud_pending = None          # he walked away; start over
        if not is_cmd and not pending:
            email, code = _ic.parse_credentials(t)
            if not code:
                return False                              # ordinary speech
            if not email and not _ic.only_a_code(t):
                return False       # "tell them that they..." is four words, not a code
            # a bare code with no setup running: he is clearly answering an
            # earlier guide, or pasting on his own initiative - take it
        if is_cmd:
            arg = low[len("/icloud"):].strip()
            if arg in ("off", "forget", "disconnect"):
                _ic.forget_credentials()
                self._icloud_pending = None
                await self._send("iCloud disconnected, sir.")
                return True
            if arg in ("", "help", "setup", "status"):
                st = _ic.status()
                if st.get("connected") and arg != "setup":
                    when = st.get("last_ok")
                    ago = f"{int((time.time() - when) / 60)} minutes ago" if when else "not yet"
                    err = f" The last attempt failed: {st['last_error']}." if st.get("last_error") and not when else ""
                    await self._send(f"iCloud is connected, sir: {st.get('events', 0)} events and "
                                     f"{st.get('reminders', 0)} reminders, last synced {ago}.{err} "
                                     "Send /icloud setup to re-enter a code, or /icloud off to disconnect.")
                    return True
                known = (_ic.load_credentials() or (None, None))[0]
                self._icloud_pending = {"email": known, "since": time.time()}
                await self._send(_ic.guide_text(known))
                return True
        # an answer: "/icloud email code", "email code", "code", "email"
        email, code = _ic.parse_credentials(t)
        if code and mid is not None:
            try:
                await self._api("deleteMessage", chat_id=chat_id, message_id=mid)
            except Exception:
                log.debug("could not delete the code message", exc_info=True)
        pending = self._icloud_pending or {"email": None, "since": time.time()}
        if email:
            pending["email"] = email
        self._icloud_pending = pending
        if email and not code:
            # he pasted the code first and was asked for the address: this is the
            # answer, so the code he already sent is used, never asked for again
            code = pending.pop("code", None)
        if not code:
            if email:
                await self._send(f"Got it: {email}. Now paste the sixteen-letter code, sir.")
            else:
                await self._send(_ic.guide_text(pending.get("email")))
            return True
        if not pending.get("email"):
            await self._send("I have the code, sir. Which email do you sign in to iCloud with? Send just the address.")
            pending["code"] = code
            return True
        await self._send("One moment, sir - checking the sign-in with Apple.")
        res = await _ic.probe(pending["email"], code)
        if res.get("refused"):
            await self._send(_ic.refused_text())
            return True
        if res.get("error"):
            await self._send(f"{res['error']} The code is safe to send again in a minute, sir.")
            return True
        try:
            await asyncio.to_thread(_ic.save_credentials, pending["email"], code)
        except Exception:
            log.exception("could not store the icloud credentials")
            await self._send("The sign-in worked but I couldn't store it, sir.")
            return True
        self._icloud_pending = None
        sync = await _ic.sync()
        if sync.get("error"):
            await self._send(f"Signed in and stored, sir, but the first sync failed: {sync['error']}")
        else:
            await self._send(f"Connected to iCloud, sir: {sync['events']} event"
                             f"{'s' if sync['events'] != 1 else ''} in the next week and "
                             f"{sync['reminders']} open reminder{'s' if sync['reminders'] != 1 else ''}. "
                             "I'll refresh every fifteen minutes, and I'll warn you ten minutes before anything on it.")
        return True

    async def _send(self, text: str, silent: bool = False,
                    reply_markup: dict | None = None) -> bool:
        """True only if every chunk was accepted. A send that failed used to be
        indistinguishable from one that landed, and delivery.py then remembered
        the message as told and charged the hourly budget for it.

        `silent` is Telegram's `disable_notification`: the message arrives
        without a sound (2026-11-07 - briefs, price moves and everything else
        that is not an emergency or his own reminder). `reply_markup` rides on
        the LAST chunk, so a button sits under the end of the message."""
        chat = config.get("remote", "telegram_chat_id", default=None)
        if not (chat and text):
            return False
        ok = True
        # Telegram caps messages at 4096 chars
        chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)]
        for n, chunk in enumerate(chunks):
            params: dict = {"chat_id": chat, "text": chunk}
            if silent:
                params["disable_notification"] = True
            if reply_markup and n == len(chunks) - 1:
                params["reply_markup"] = reply_markup
            res = await self._api("sendMessage", **params)
            if res is None:
                ok = False
            elif isinstance(res, dict):
                # the scanner desk edits its message as a call develops; it
                # reads this straight after the send returns (no await between)
                self.last_sent_id = res.get("message_id")
        return ok

    last_sent_id: int | None = None
    last_clip_id: int | None = None

    async def edit_text(self, message_id: int, text: str) -> bool:
        """Replace the text of a message already sent - silently: an edit never
        makes a sound. The scanner's message for a call grows as the call does
        (units on scene, injuries, transport) instead of becoming five."""
        chat = config.get("remote", "telegram_chat_id", default=None)
        if not (chat and message_id and text):
            return False
        params: dict = {"chat_id": chat, "message_id": int(message_id), "text": text[:4000]}
        # An edit REPLACES the buttons, and one that carries none removes them:
        # an unanswered URGENT keeps its "Got it" through every update.
        for token, item in self._urgent.items():
            if item.get("mid") == int(message_id):
                params["reply_markup"] = {"inline_keyboard": [[
                    {"text": "Got it", "callback_data": f"ack:{token}"}]]}
                break
        return await self._api("editMessageText", **params) is not None

    def _answers_pending(self, text: str) -> bool:
        """A TYPED (or spoken) YES IS A YES. The inline buttons carried the
        confirm_id and were the only thing that could answer a question; a
        reply of "Do it!" instead queued a brand-new turn, which then waited
        for the state machine to go idle — and it could not, because the tool
        was blocked on the very confirmation he had just answered.

        Called BEFORE the turn lock on purpose: taking that lock is what would
        put him behind the deadlock. Anything that is not a plain yes or no is
        a real message and runs as its own turn once the question resolves."""
        from tools.registry import registry as _reg
        if not _reg.awaiting_confirmation():
            return False
        from orchestrator import NO_WORDS, YES_WORDS
        if YES_WORDS.match(text):
            return _reg.answer_pending_confirmation(True)
        if NO_WORDS.match(text):
            return _reg.answer_pending_confirmation(False)
        return False

    async def _send_photo_url(self, url: str, caption: str = "") -> bool:
        chat = config.get("remote", "telegram_chat_id", default=None)
        if not chat:
            return False
        return await self._api("sendPhoto", chat_id=chat, photo=url,
                               caption=caption[:1000]) is not None

    async def _upload(self, path: str, kind: str = "photo", caption: str = "",
                      silent: bool = False, reply_to: int | None = None) -> bool:
        """sendPhoto/sendDocument from a local file (multipart)."""
        chat = config.get("remote", "telegram_chat_id", default=None)
        p = Path(path)
        if not chat or not p.exists() or p.stat().st_size > 49_000_000:
            return False
        method, field = ("sendPhoto", "photo") if kind == "photo" else ("sendDocument", "document")
        try:
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10))
            blob = await asyncio.to_thread(p.read_bytes)    # up to 49 MB: not on the loop
            data = {"chat_id": str(chat), "caption": caption[:1000]}
            if silent:
                data["disable_notification"] = "true"
            if reply_to:
                data["reply_parameters"] = _reply_parameters(reply_to)
            r = await self._client.post(
                f"{API}/bot{self.token}/{method}",
                data=data, files={field: (p.name, blob)}, timeout=120)
            got = r.json()
            if bool(got.get("ok")):
                self.last_clip_id = (got.get("result") or {}).get("message_id")
            return bool(got.get("ok"))
        except Exception:
            log.warning("telegram upload failed", exc_info=True)
            return False

    async def send_voice_clip(self, wav_path: str, caption: str = "", silent: bool = False,
                              reply_to: int | None = None) -> bool:
        """A short recording (the scanner desk's transmission) as a voice
        message he can play from the lock screen: WAV -> OGG/Opus with ffmpeg,
        then sendVoice. Without ffmpeg, or if it fails, the WAV goes as a
        document instead. True only if Telegram accepted one of them.
        `silent` sends it without a sound; `reply_to` threads it under the
        message it belongs to (the scanner's line for that call)."""
        chat = config.get("remote", "telegram_chat_id", default=None)
        src = Path(wav_path)
        if not chat or not self.token or not src.exists():
            return False
        import shutil
        import subprocess
        import tempfile
        ffmpeg = shutil.which("ffmpeg")
        ogg = Path(tempfile.gettempdir()) / f"{src.stem}-{pysecrets.token_hex(3)}.ogg"
        try:
            if ffmpeg:
                def _encode() -> bool:
                    r = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(src), "-ac", "1",
                                        "-c:a", "libopus", "-b:a", "32k", str(ogg)],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=30,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    return r.returncode == 0 and ogg.exists() and ogg.stat().st_size > 0
                try:
                    encoded = await asyncio.to_thread(_encode)
                except Exception:
                    log.warning("ffmpeg could not encode the clip", exc_info=True)
                    encoded = False
                if encoded:
                    try:
                        if self._client is None:
                            self._client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10))
                        blob = await asyncio.to_thread(ogg.read_bytes)
                        data = {"chat_id": str(chat), "caption": caption[:1000]}
                        if silent:
                            data["disable_notification"] = "true"
                        if reply_to:
                            data["reply_parameters"] = _reply_parameters(reply_to)
                        r = await self._client.post(
                            f"{API}/bot{self.token}/sendVoice",
                            data=data, files={"voice": (ogg.name, blob, "audio/ogg")}, timeout=60)
                        got = r.json()
                        if bool(got.get("ok")):
                            # the scanner desk reads this straight after the
                            # send returns: a reply to the recording finds its call
                            self.last_clip_id = (got.get("result") or {}).get("message_id")
                            return True
                    except Exception:
                        log.warning("telegram sendVoice failed", exc_info=True)
            return await self._upload(str(src), kind="document", caption=caption, silent=silent,
                                      reply_to=reply_to)
        finally:
            try:
                ogg.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------- the loop
    async def _poll_loop(self) -> None:
        # httpx logs the full request URL at INFO — and the bot token lives IN that
        # URL, so every poll was writing the token into sidecar.log in plaintext.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        me = await self._api("getMe")
        if me:
            self.bot_username = me.get("username", "")
        log.info("telegram bridge polling as @%s", self.bot_username or "?")
        while True:
            try:
                # `timeout` must be a BODY parameter for Telegram to hold the
                # connection open (long polling). As an httpx kwarg only, every
                # call returned instantly and we hammered the API every ~3 s.
                # "edited_message" is REQUIRED for live location. Telegram does
                # not merely ignore an update kind that is missing from this
                # list — it does not send it at all — and a live location share
                # is delivered by EDITING the original message each time he
                # moves. Without this the feature would have looked broken with
                # nothing in any log to explain why.
                updates = await self._api("getUpdates", http_timeout=70, timeout=50,
                                          offset=self._offset,
                                          allowed_updates=["message", "edited_message",
                                                           "callback_query"])
                if updates is None:
                    await asyncio.sleep(5)
                    continue
                for u in updates:
                    self._offset = max(self._offset, u["update_id"] + 1)
                    # SPAWNED, NOT AWAITED. This loop used to run each update
                    # inline, so while a remote turn sat waiting 120 s for his
                    # DO IT tap, getUpdates was never called again — and the
                    # tap, and the typed "Do it!", sat in Telegram's queue until
                    # the question had already expired. That is the whole of
                    # the 2026-09-04 transcript: "That question expired", then
                    # "I didn't get a yes", then two stray "Done, sir."s from
                    # the turns his answers started. The typed-yes fix was
                    # correct and never once executed in production, because
                    # the answer could not arrive while the question was open.
                    #
                    # `_turn_lock` already serialises turns, so spawning does
                    # not let two commands run at once; it only lets an ANSWER
                    # arrive while a command is waiting for one. It also acks
                    # the offset on the very next poll instead of after the
                    # turn, so a restart mid-turn no longer replays the command.
                    spawn(self._handle_update(u), name=f"tg-update:{u['update_id']}")
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("telegram poll crashed — retrying")
                await asyncio.sleep(10)

    async def _handle_update(self, u: dict) -> None:
        allowed = config.get("remote", "telegram_chat_id", default=None)
        # -- inline confirmation buttons ------------------------------------
        if "callback_query" in u:
            cq = u["callback_query"]
            # A button press has to be recognised as HIS, and the old test asked
            # whether the USER id equalled the CHAT id. Those are the same number
            # in a private chat and different everywhere else, and the value is
            # stored as whatever Telegram first sent - so a type or shape mismatch
            # silently dropped every tap. On 2026-08-31 he tapped "Got it" three
            # times and was chased anyway. Accept either identifier, compared as
            # text so 12345 and "12345" cannot disagree.
            who = {str(cq.get("from", {}).get("id")),
                   str((cq.get("message") or {}).get("chat", {}).get("id"))}
            if allowed and str(allowed) in who:
                data = cq.get("data", "")
                if data.startswith("confirm:"):
                    _, cid, ans = data.split(":", 2)
                    from tools.registry import registry
                    ok = registry.resolve_confirmation(cid, ans == "yes")
                    await self._api("answerCallbackQuery", callback_query_id=cq["id"],
                                    text="Done." if ok else "That question expired.")
                elif data.startswith("ack:"):
                    tok = data.split(":", 1)[1]
                    had = self._urgent.pop(tok, None)
                    log.info("telegram ack %s - %s", tok,
                             "chase stopped" if had else "nothing was pending")
                    await self._api("answerCallbackQuery", callback_query_id=cq["id"],
                                    text="Noted, sir.")
                elif data.startswith("done:"):
                    # THE REMINDER'S "DONE" (2026-11-07): this occurrence is
                    # recorded as done, so no nudge follows and "have I taken
                    # my supplements this week" has an answer. The button is
                    # taken off the message so it cannot be pressed twice.
                    occ = data.split(":", 1)[1]
                    ok = False
                    try:
                        from tasks.scheduler import scheduler
                        ok = occ.isdigit() and scheduler.mark_done(int(occ), via="telegram")
                    except Exception:
                        log.exception("could not record a reminder as done")
                    log.info("telegram: reminder occurrence %s marked done (%s)", occ, ok)
                    await self._api("answerCallbackQuery", callback_query_id=cq["id"],
                                    text="Marked done, sir." if ok else "Already noted, sir.")
                    m = cq.get("message") or {}
                    if m.get("message_id") is not None:
                        await self._api("editMessageReplyMarkup",
                                        chat_id=(m.get("chat") or {}).get("id"),
                                        message_id=m["message_id"],
                                        reply_markup={"inline_keyboard": []})
                elif data.startswith("clarify:"):
                    # tapping "The stock" is exactly saying it — it goes back in
                    # as the next thing he said, and the answer for it is already
                    # fetched and waiting
                    choice = data.split(":", 1)[1]
                    await self._api("answerCallbackQuery", callback_query_id=cq["id"])
                    spawn(self._remote_turn(choice), name="tg-clarify")
            elif allowed:
                log.warning("telegram: ignoring a button press from %s (paired to %s)",
                            who, allowed)
            return
        # An EDITED message is how a live location moves: Telegram edits the
        # original rather than sending a new one. Everything below applies to it
        # unchanged, including the allowed-chat check.
        edited = "edited_message" in u
        msg = u.get("message") or u.get("edited_message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        sender = (msg.get("from") or {}).get("id")
        text = (msg.get("text") or "").strip()
        # -- pairing: the ONLY thing an unpaired bridge responds to ----------
        if not allowed:
            if text.startswith("/pair") and self.pairing_code and \
                    text.split(maxsplit=1)[-1].strip() == self.pairing_code and sender == chat_id:
                config.set("remote", "telegram_chat_id", value=chat_id)
                self.pairing_code = None
                await self._api("sendMessage", chat_id=chat_id,
                                text="Paired. At your service, sir.")
                log.info("telegram paired to chat %s", chat_id)
            return
        if chat_id != allowed or sender != allowed:
            return   # silence for strangers — nothing to probe

        # -- phone-derived data, from the paired chat only --------------------
        # Deliberately AFTER the allowed-chat check and before anything is
        # treated as speech. These are readings, not requests: they are stored
        # and acknowledged quietly, never run as a turn.
        loc = msg.get("location")
        if loc:
            from tools import location as _loc
            ok = _loc.ingest(loc, label=(msg.get("venue") or {}).get("title", ""))
            # A live share edits the same message every few seconds. Answering
            # each one would be a message storm of exactly the kind that already
            # cost him a night's sleep — acknowledge the first, then stay quiet.
            if ok and not edited:
                await self._send("Got your location, sir.")
            return
        if edited:
            # "edited_message" exists here for live location, which Telegram
            # delivers by editing the original. A text edit took the same path
            # as a new message: fixing a typo in "delete the screenshot on my
            # desktop" ran the delete a second time, with a second DO IT.
            return
        kind = _phone_payload(text) if text else None
        if kind:
            if kind == "health":
                from tools import health as _health
                res = _health.ingest_payload(text)
                what = "health data"
            else:
                from tools import phone as _phone
                res = _phone.ingest_payload(text)
                what = {"calendar": "calendar", "status": "phone status"}.get(kind, "reminders")
            log.info("phone: %s payload - %s", kind,
                     res.get("error") or f"{res.get('stored', 0)} stored")
            if res.get("error"):
                await self._send(f"I couldn't read that {what}, sir — {res['error']}.")
            elif _automated(text):
                pass                              # a Shortcut sent it: no receipt
            elif res.get("stored"):
                unit = {"health": "reading", "calendar": "event", "status": "status"}.get(kind, "item")
                await self._send(f"Logged {res['stored']} {unit}"
                                 f"{'s' if res['stored'] != 1 else ''}, sir.")
            else:
                await self._send(f"Nothing in that payload was {what} I could use, sir.")
            return

        if not text:
            voice = msg.get("voice") or msg.get("audio") or msg.get("video_note")
            if voice:
                # A voice note is him looking at his phone as much as a typed
                # line is, so it stops a chase — and a spoken "yes" to an open
                # question answers it rather than queuing a turn behind it, the
                # same deadlock the typed path had.
                self.acknowledge_all()
                spoken = await self._hear(voice)
                if spoken and not self._answers_pending(spoken):
                    if await self._scanner_followup(spoken, msg):
                        return
                    await self._remote_turn(spoken)
                return
            photo = msg.get("photo")
            if photo:
                # Telegram sends the same photo at several sizes, smallest first;
                # the last is the largest and the only one worth looking at.
                await self._look_at_photo(photo[-1], (msg.get("caption") or "").strip())
                return
            if msg.get("document"):
                await self._send("I can't read documents yet, sir — send it as a photo "
                                 "if you want me to look at it.")
            return
        if await self._icloud_setup(text, msg, chat_id):
            return
        if text.strip().lower() in ("/setup phone", "/setup", "/phone"):
            # Everything the Shortcuts need, so he never has to go looking
            # for his chat id or guess at the payload shapes.
            from tools.phone import setup_text
            await self._send(setup_text(chat_id))
            return
        if text.strip().lower() in ("/status", "/health", "/how are you"):
            import self_report
            await self._send(self_report.status_text())
            return
        if text == "/start":
            await self._send("At your service. Ask me anything you would at the PC.")
            return
        self.acknowledge_all()        # he is looking at his phone; stop chasing
        if self._answers_pending(text):
            return
        # "Done" TYPED UNDER A REMINDER is the button pressed: the newest open
        # reminder in the last two hours is recorded as done (2026-11-07).
        if DONE_ONLY.fullmatch(text.strip().lower()):
            try:
                from tasks.scheduler import scheduler
                occ = scheduler.mark_latest_done(within_s=2 * 3600, via="telegram")
            except Exception:
                log.exception("could not record a typed done")
                occ = None
            if occ:
                log.info("telegram: %r recorded reminder occurrence %s as done", text[:20], occ)
                await self._send("Noted, sir.", silent=True)
                return
        # "OK" TO A MESSAGE IS NOT A REQUEST. He was sent the news, typed "ok",
        # and was told the time (2026-09-06): a bare acknowledgement with no
        # question open ran as a turn. It is an acknowledgement, and it is
        # answered with silence - the way a person's "ok" is.
        if ACK_ONLY.fullmatch(text.strip().lower()):
            log.info("telegram: %r acknowledged, not a turn", text[:20])
            return
        if len(text.split()) <= 12 and REMARK.fullmatch(text.strip().lower()):
            log.info("telegram: %r is a remark, not a turn", text[:30])
            if "thank" in text.lower():
                await self._send("Of course, sir.")
            return
        if await self._scanner_followup(text, msg):
            return
        await self._remote_turn(text)

    async def _scanner_followup(self, text: str, msg: dict) -> bool:
        """"Tell me more" about a scanner call (his words, 2026-11-08: "if I
        say okay, tell me more then Jarvis can [tell me] according to what's
        going on"). It is about a call when he REPLIES to that call's message,
        its recording or an earlier answer - then any question counts - or
        when the call is the last thing JARVIS sent him. Answered from the
        scanner desk: what is going on now, fact-checked. True when it was
        his, answered or not; False sends it on as a turn."""
        try:
            from scanner_desk import ASK_WINDOW_S, FOLLOW_RE, FOLLOWUP_RE, SCANNER_ASK_RE, desk
            reply = int((msg.get("reply_to_message") or {}).get("message_id") or 0)
            t = (text or "").strip()
            short = len(t.split()) <= 14
            generic = bool(FOLLOWUP_RE.match(t))
            # where / how bad / is it over, and "let me know when it's out":
            # his own words during the 2026-12-11 fire, none of which counted
            specific = short and bool(SCANNER_ASK_RE.match(t))
            follow = short and bool(FOLLOW_RE.search(t))
            # A REPLY to a call's message that asks something is about that
            # call - and he types without question marks, so a question is also
            # one that STARTS like one. A remark replied to it ("that's near my
            # friend's house") is still a remark.
            asks = t.endswith("?") or bool(_QUESTIONISH.match(t))
            if not (generic or specific or follow or (reply and asks)):
                return False
            inc = desk.call_for_followup(reply, self.last_sent_id)
            if not inc and not reply and (specific or follow):
                # the last thing sent may be an answer or an update rather than
                # the call's own message: a question only a scanner call answers
                # goes to the call he was told about most recently
                inc = desk.latest_told(ASK_WINDOW_S)
            if not inc:
                return False
        except Exception:
            log.exception("telegram: could not look for the scanner call behind %r", (text or "")[:40])
            return False
        log.info("telegram: %r is about scanner call #%s%s", text[:40], inc["id"], " (follow)" if follow else "")
        if follow:
            said = desk.follow(int(inc["id"]))
            if await self._send(said):
                desk.note_more(int(inc["id"]), self.last_sent_id)
            return True
        chat = config.get("remote", "telegram_chat_id")

        async def typing() -> None:
            # Telegram shows "typing..." for five seconds per action; the
            # account can take the model half a minute
            while True:
                await self._api("sendChatAction", chat_id=chat, action="typing")
                await asyncio.sleep(4.5)
        shown = spawn(typing(), name="tg-scanner-typing")
        try:
            written, _ = await desk.tell_more(int(inc["id"]))
        except Exception:
            log.exception("telegram: tell-me-more for scanner call #%s failed", inc["id"])
            written = "I couldn't read that call just now, sir."
        finally:
            if isinstance(shown, asyncio.Task):
                shown.cancel()
        if await self._send(written):
            desk.note_more(int(inc["id"]), self.last_sent_id)
        return True

    # ------------------------------------------------------------- the turn
    def _on_event(self, evt: dict) -> None:
        """Bus listener (sync): collect what a remote turn produces; forward
        reminders and proactive alerts even when no turn is running."""
        kind = evt.get("kind")
        # Reminders and proactive alerts are NOT forwarded from here any more.
        # delivery.py decides where they go — speak them if he is at the machine,
        # send them if he is not — and it calls send_proactive() itself. Echoing
        # them here as well sent everything twice, once to the room and once to
        # the phone, whether or not he was in the room.
        c = self._collect
        if c is None:
            return
        if kind == "turn_done":
            c["text"] = evt.get("text") or c.get("text", "")
            if self._turn_done:
                self._turn_done.set()
        elif kind == "images":
            c["images"] = [im.get("src") for im in (evt.get("images") or [])][:4]
            c["images_query"] = evt.get("query", "")
        elif kind == "tool_call" and evt.get("status") == "success":
            res = evt.get("result")
            # WHAT THIS TURN ACTUALLY DID to the machine, so the reply can show
            # him rather than assert. See CHANGED_THE_DESKTOP below.
            c.setdefault("did", []).append(evt.get("tool"))
            if evt.get("tool") in ("take_screenshot", "screenshot_grid") \
                    and isinstance(res, dict) and res.get("path"):
                c["screenshot"] = res["path"]
                c["grid"] = res.get("grid")
        elif kind == "file_preview":
            c["file"] = evt.get("path")
        elif kind == "confirmation_required":
            spawn(self._send_gate(evt), name="tg-gate")
        elif kind == "clarify":
            # the question carries its own options, so the plain reply text would
            # only repeat it
            c["asked"] = True
            spawn(self._send_choice(evt), name="tg-clarify-ask")

    # TOOLS THAT CHANGE WHAT HIS SCREEN LOOKS LIKE.
    #
    # His instruction, verbatim: "if I ever ask Jarvis to do anything on my
    # computer — minimizing something, opening something, deleting something,
    # whatever I ask him to do — he should always send me a screenshot so I can
    # see that he had done it and then I can instruct him further afterwards."
    #
    # That is a better protocol than words, because from the phone he cannot
    # check. "File removed, sir." is a claim; a picture of the desktop is
    # evidence, and it is also the context for his next instruction — in the
    # exchange that prompted this he had to type "show me" after every single
    # action.
    #
    # An explicit set rather than a risk tier: LOW covers plenty of tools that
    # change nothing visible (remembering a fact, setting a watch), and a
    # screenshot after those is noise. ADD TO THIS LIST when a new tool moves
    # something on screen.
    CHANGED_THE_DESKTOP = {
        "minimize_window", "maximize_window", "close_window", "focus_window",
        "show_desktop", "restore_windows",
        "open_application", "close_application", "open_url", "open_with_windows",
        "search_in_browser",
        "delete_file", "move_file", "rename_file", "empty_recycle_bin",
        "restore_from_recycle_bin",
        "click_screen", "type_text", "press_keys", "scroll_screen",
    }

    MAX_PHOTO_BYTES = 15_000_000

    async def _look_at_photo(self, photo: dict, caption: str = "") -> None:
        """A photo he sent, described back to him. Never raises into the poller.

        Downloaded to a temp file and DELETED afterwards. A picture he sent from
        his phone is not something this program should quietly accumulate on
        disk — the vision model needs a path, and that is the only reason a copy
        exists at all.
        """
        import os
        import tempfile
        size = int(photo.get("file_size") or 0)
        if size > self.MAX_PHOTO_BYTES:
            await self._send(f"That photo is {size // 1_000_000} MB, sir — a little "
                             "large for me to look at.")
            return
        meta = await self._api("getFile", file_id=photo.get("file_id"))
        path = (meta or {}).get("file_path")
        if not path:
            await self._send("I couldn't fetch that photo, sir.")
            return
        tmp = None
        try:
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10))
            r = await self._client.get(f"{API}/file/bot{self.token}/{path}", timeout=90)
            # NOT raise_for_status(): its exception message carries the full
            # URL, and the URL carries the bot token — straight into the
            # traceback that log.exception below writes to sidecar.log.
            if r.status_code != 200:
                raise RuntimeError(f"telegram file download returned HTTP {r.status_code}")
            suffix = os.path.splitext(path)[1] or ".jpg"
            fd, tmp = tempfile.mkstemp(prefix="jarvis-tg-", suffix=suffix)
            with os.fdopen(fd, "wb") as fh:
                fh.write(r.content)
            from tools.vision_analyze import analyze_object
            res = await analyze_object(tmp, caption)
            await self._send(res.get("analysis") or
                             f"I couldn't make that out, sir — {res.get('error', 'no idea why')}.")
        except Exception:
            log.exception("telegram photo analysis failed")
            await self._send("I couldn't look at that photo, sir.")
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    log.debug("could not remove %s", tmp, exc_info=True)

    async def _hear(self, voice: dict) -> str:
        """A voice note, in his own words. Downloads it, decodes it and runs the
        same recogniser the microphone uses, so talking to him from the other
        side of the country is the same as talking to him from the chair."""
        from audio.decode import Undecodable, to_pcm16k
        from audio.stt import stt

        size = int(voice.get("file_size") or 0)
        if size > MAX_VOICE_BYTES:
            await self._send(f"That note is {size // 1_000_000} MB, sir — a little long "
                             "for me. Under a couple of minutes, if you would.")
            return ""
        meta = await self._api("getFile", file_id=voice.get("file_id"))
        path = (meta or {}).get("file_path")
        if not path:
            await self._send("I couldn't fetch that voice note, sir.")
            return ""
        try:
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10))
            r = await self._client.get(f"{API}/file/bot{self.token}/{path}", timeout=60)
            if r.status_code != 200:      # never raise_for_status: the URL holds the token
                raise RuntimeError(f"telegram file download returned HTTP {r.status_code}")
            audio = await asyncio.to_thread(to_pcm16k, r.content)
        except Undecodable as e:
            log.warning("voice note undecodable: %s", e)
            await self._send("I couldn't make out that recording, sir.")
            return ""
        except Exception:
            log.exception("voice note download failed")
            await self._send("I couldn't fetch that voice note, sir.")
            return ""
        heard = (await stt.transcribe(audio) or "").strip()
        if not heard:
            await self._send("I couldn't make out that recording, sir.")
            return ""
        log.info("voice note: %.1fs -> %r", len(audio) / 16000, heard[:60])
        # Show what was understood before acting on it: a misheard word is
        # otherwise invisible, and he is not in the room to notice.
        await self._send(f"“{heard}”")
        return heard

    async def send_proactive(self, text: str, tier: str = "notable",
                             subject: str = "", silent: bool = False,
                             buttons: list | None = None) -> bool:
        """Something he did not ask for, reaching him where he is.

        Urgent carries an acknowledge button and keeps asking until he taps it:
        the whole point of the tier is that it must not be missed. Everything
        else is said once.

        `silent` (decided by delivery/notify_policy) sends it without a sound;
        a silent urgent is not chased - a repeat nobody hears is just clutter.
        `buttons` are [(label, callback_data)] under the message (a reminder's
        "Done").

        Returns whether Telegram ACCEPTED it. delivery.py used to treat this as
        fire-and-forget: a network blip or a revoked token while he was away
        meant an alert that never left was remembered as told, charged to the
        hourly budget, and answered later as though he had heard it.
        """
        chat = config.get("remote", "telegram_chat_id", default=None)
        if not chat or not text:
            return False
        markup = ({"inline_keyboard": [[{"text": str(lbl)[:40], "callback_data": str(data)[:64]}
                                        for lbl, data in buttons]]} if buttons else None)
        if tier != "urgent":
            return await self._send(text, silent=silent, reply_markup=markup)
        token = pysecrets.token_hex(4)
        params: dict = {"chat_id": chat, "text": text,
                        "reply_markup": {"inline_keyboard": [[
                            {"text": "Got it", "callback_data": f"ack:{token}"}]]}}
        if silent:
            params["disable_notification"] = True
        sent = await self._api("sendMessage", **params)
        if sent is None:
            return False                 # nothing to chase: he never got it
        if isinstance(sent, dict):
            self.last_sent_id = sent.get("message_id")
        if silent:
            log.info("telegram urgent sent silently (sound budget spent), not chased: %r", text[:70])
            return True
        self._urgent[token] = {"text": text, "at": time.time(), "sent": 1, "mid": self.last_sent_id}
        log.info("telegram urgent %s sent, chasing until acknowledged: %r",
                 token, text[:70])
        spawn(self._chase(token), name="tg-urgent-chase")
        return True

    async def _chase(self, token: str) -> None:
        """Keep asking until he acknowledges.

        Telegram bots cannot place calls — there is no such method in the Bot
        API — so this is the honest substitute Nicholas chose: repeat, on a
        widening interval, and stop the moment he answers. His phone is never
        silenced, which is the one weakness of doing it this way.
        """
        from delivery import URGENT, _in_quiet_hours, delivery
        chat = config.get("remote", "telegram_chat_id", default=None)
        # ONE follow-up at night, three by day. The chase is deliberate and he
        # asked for it, but it reaches a phone beside a sleeping man: three
        # repeats per alert, times however many alerts fire, is how a safety
        # feature turns into the thing he switches off.
        waits = (600,) if _in_quiet_hours() else (300, 300, 600)
        for wait in waits:
            await asyncio.sleep(wait)
            item = self._urgent.get(token)
            if not item:
                log.info("telegram chase %s stopping - he acknowledged it", token)
                return                              # acknowledged, or replied to
            # A chase is a message on his phone like any other, so it answers to
            # the same hourly ceiling. Without this the cap counted only the
            # FIRST send of each alert and quietly permitted four times as many.
            if not delivery.has_budget(URGENT):
                log.warning("telegram chase %s stopping - the hourly message "
                            "budget is spent", token)
                break
            # ...and every chase SOUNDS, so it spends the daily sound budget
            # too (2026-11-07); a silent chase would be clutter, so it stops.
            if delivery.sound_budget_left() <= 0:
                log.warning("telegram chase %s stopping - today's sounding budget "
                            "is spent", token)
                break
            item["sent"] += 1
            await self._api(
                "sendMessage", chat_id=chat,
                text=f"Still unanswered, sir — {item['text']}",
                reply_markup={"inline_keyboard": [[
                    {"text": "Got it", "callback_data": f"ack:{token}"}]]})
            delivery.note_sent()
            delivery.note_sounded()
        if self._urgent.pop(token, None):
            log.info("telegram chase %s giving up - never acknowledged", token)

    def acknowledge_all(self) -> int:
        """Any message from him counts as having seen it."""
        n = len(self._urgent)
        if n:
            log.info("telegram: he replied, so %d chase(s) stop", n)
        self._urgent.clear()
        return n

    async def _send_choice(self, evt: dict) -> None:
        """Ask which reading he meant — one tap, no typing. Both answers are
        already being fetched while this sits on his phone."""
        chat = config.get("remote", "telegram_chat_id", default=None)
        if not chat:
            return
        opts = [str(o) for o in (evt.get("options") or [])][:3]
        await self._api("sendMessage", chat_id=chat,
                        text=str(evt.get("question") or "Which did you mean, sir?"),
                        reply_markup={"inline_keyboard": [[
                            {"text": o.title(), "callback_data": f"clarify:{o}"}
                            for o in opts]]})

    async def _send_gate(self, evt: dict) -> None:
        chat = config.get("remote", "telegram_chat_id", default=None)
        if not chat:
            return
        cid = evt.get("confirm_id", "")
        await self._api("sendMessage", chat_id=chat,
                        text=f"Before I do this — {evt.get('tool', '?').replace('_', ' ')} "
                             f"({evt.get('risk', '?')} risk). Proceed?",
                        reply_markup={"inline_keyboard": [[
                            {"text": "DO IT", "callback_data": f"confirm:{cid}:yes"},
                            {"text": "NO", "callback_data": f"confirm:{cid}:no"}]]})

    @staticmethod
    async def _recycle(path: str) -> None:
        """Send a delivered screenshot to the Recycle Bin — recoverable, not gone."""
        try:
            from tools.file_tools import FOF_ALLOWUNDO, FO_DELETE, _QUIET, _shell_op
            await asyncio.to_thread(_shell_op, FO_DELETE, str(path), None,
                                    _QUIET | FOF_ALLOWUNDO)
        except Exception:
            log.warning("could not recycle %s", path, exc_info=True)

    async def _remote_turn(self, text: str) -> None:
        from tools.registry import registry
        async with self._turn_lock:
            # wait for quiet — a turn sent mid-speech would be dropped
            for _ in range(30):
                if self._orch.sm.state.value in ("idle", "sleeping"):
                    break
                await asyncio.sleep(2)
            # NOT surfacing. A message from his phone must not wake the PC's
            # monitor or pull the window to the front — he found this himself,
            # messaging at night with the screen off and having the screen come
            # on. The state machine still has to leave SLEEPING, because the turn
            # path only runs from IDLE.
            await self._orch.wake_if_sleeping(surface=False)
            self._collect = {"text": ""}
            self._turn_done = asyncio.Event()
            self._orch.remote_turn = True
            registry.confirm_timeout = 120
            await self._api("sendChatAction", chat_id=config.get("remote", "telegram_chat_id"),
                            action="typing")
            try:
                await self._orch.run_text_turn(text)
                try:
                    await asyncio.wait_for(self._turn_done.wait(), timeout=240)
                except asyncio.TimeoutError:
                    # Not "Done, sir." A turn that never signalled completion
                    # is a turn that failed or is still going, and the only
                    # honest thing to send is that. This used to fall through
                    # to the default reply four minutes later.
                    log.warning("remote turn for %r did not finish in 240s", text[:60])
                    self._collect["timed_out"] = True
                c = self._collect
                # SHOW HIM, DON'T TELL HIM. If the turn moved something on his
                # desktop and did not already take a picture, take one now — he
                # should never have to type "show me" after asking for something
                # to be minimised or deleted, and the picture is the context for
                # whatever he says next.
                if (not c.get("screenshot")
                        and set(c.get("did") or []) & self.CHANGED_THE_DESKTOP
                        and config.get("remote", "screenshot_after_actions",
                                       default=True)):
                    try:
                        shot = await registry.execute("take_screenshot", {})
                        got = (shot or {}).get("result") or {}
                        # A BLANK CAPTURE IS NOT A PHOTO. With the screen locked
                        # the tool now answers {"error": "blank capture..."} and
                        # no path; nothing is sent, and the line he gets says
                        # what happened instead of showing a black rectangle.
                        if isinstance(got, dict) and got.get("error"):
                            log.info("no photo for the phone: %s", got["error"])
                        elif isinstance(got, dict) and got.get("path"):
                            c["screenshot"] = got["path"]
                    except Exception:
                        log.warning("could not photograph the result", exc_info=True)

                if not c.get("asked"):        # the question went with its buttons
                    line = c.get("text") or ""
                    # NO "Done, sir." IN FRONT OF A PICTURE. His words: "he
                    # doesn't need to say screenshot saved every time — I'll know
                    # he took a screenshot by him actually showing me." A caption
                    # that says nothing the image does not is one more thing to
                    # read on a phone.
                    if c.get("timed_out") and not line.strip():
                        line = ("That one didn't come back to me, sir — I'm not "
                                "certain it finished. Worth checking.")
                    if line.strip() or not c.get("screenshot"):
                        await self._send(line or "Done, sir.")
                for url in c.get("images", []):
                    if url and not await self._send_photo_url(url):
                        break   # DDG thumbs occasionally refuse Telegram's fetch
                if c.get("screenshot"):
                    await self._upload(c["screenshot"], "photo",
                                       caption=(f'Say "click C4" — grid {c["grid"]}'
                                                if c.get("grid") else ""))
                    # remote screenshots are a MESSAGE, not a file the user wanted:
                    # once it's on the phone it goes to the bin, so the desktop and
                    # the screenshots folder don't fill up with them.
                    if config.get("remote", "recycle_screenshots", default=True):
                        await self._recycle(c["screenshot"])
                if c.get("file"):
                    await self._upload(c["file"], "document")
            finally:
                self._orch.remote_turn = False
                registry.confirm_timeout = 30
                self._collect = None
                self._turn_done = None


telegram = TelegramBridge()
