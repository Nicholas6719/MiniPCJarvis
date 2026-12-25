"""JARVIS reflex skills: things JARVIS can do by itself, without the LLM.

Each skill has seed phrasings (the brain learns more from real use), a slot
extractor that pulls arguments out of the utterance, and a speak() template.
If the extractor can't find what it needs, the request falls through to the LLM.
"""
from __future__ import annotations

import datetime as dt
import random
import re
from dataclasses import dataclass, field
from typing import Callable

# ---------- persona ----------

_last_honorific = [False]     # never two lines running


_REGRET = re.compile(r"^I (?:couldn't|could not|can't|cannot)\b")


def polish(line: str, kind: str = "ack") -> str:
    """The single place every spoken reflex line gets its voice.

    Bad news in the films is almost never blunt — it is softened first ("I'm afraid
    the suit isn't ready, sir"), so a flat "I couldn't open Spotify" gets the same
    treatment about half the time, and leans harder on the honorific when it does.
    """
    from config import config
    line = (line or "").strip()
    if _REGRET.search(line):
        if random.random() < 0.5:
            line = "I'm afraid " + line   # the pattern always starts with the pronoun
        # bad news leans on the honorific harder than a routine acknowledgement does,
        # so this tracks the configured rate rather than fixing its own number
        base = float(config.get("persona", "honorific_rate", default=0.55))
        return honorific(line, kind, rate=min(0.95, base * 1.5))
    return honorific(line, kind)


def want_honorific(rate: float | None = None) -> bool:
    """Decide whether THIS reply should carry the honorific.

    The frequency decision lives here, not in the language model — asked to manage its
    own rate the model either ignored it (11%) or ran away with it (60%, seven replies
    in a row). Deciding here and telling it plainly for the turn gives the reflex path
    and the LLM path one shared rhythm, including "never two lines running".
    """
    from config import config
    if rate is None:
        rate = float(config.get("persona", "honorific_rate", default=0.55))
    if _last_honorific[0] or random.random() >= rate:
        _last_honorific[0] = False
        return False
    _last_honorific[0] = True
    return True


def without_honorific(line: str) -> str:
    """Strip the honorific out of a reply before it goes back into the model's context.

    Left in, it snowballs: the model sees three replies ending in "sir", concludes that
    is the register, and then ends every single reply that way (measured 60% and climbing,
    with seven back-to-back runs). It cannot hold "don't use it twice running" on its own.
    Scrubbing its own history breaks the feedback loop at the source, so each turn is
    decided fresh from the prompt — and nothing the user sees or hears is changed.
    """
    line = re.sub(r",\s*sir\b", "", line or "", flags=re.I)
    line = re.sub(r"^sir,\s*", "", line, flags=re.I).strip()
    return line[:1].upper() + line[1:] if line else line


def honorific(line: str, kind: str = "ack", rate: float | None = None) -> str:
    """Address him the way JARVIS actually does.

    Measured over 97 JARVIS lines from the films: 37% carry "sir", almost always either
    opening something he raises himself ("Sir, the city is taking fire.") or closing an
    acknowledgement ("Very good, sir."). Reflex replies never went through the language
    model, which is why he had effectively stopped saying it at all.
    """
    from config import config
    word = str(config.get("persona", "honorific", default="sir")).strip()
    if rate is None:
        rate = float(config.get("persona", "honorific_rate", default=0.55))
    line = (line or "").strip()
    if not word or rate <= 0 or not line:
        return line
    if re.search(rf"\b{re.escape(word)}\b", line, re.I):
        _last_honorific[0] = True         # already addressed him; don't do it again next line
        return line
    if len(line) > 120 or line.count(".") > 2:
        _last_honorific[0] = False        # long report: an honorific reads as clutter
        return line
    if _last_honorific[0] or random.random() >= rate:
        _last_honorific[0] = False
        return line
    _last_honorific[0] = True
    if kind == "alert":
        return f"{word.capitalize()}, {line[0].lower()}{line[1:]}"
    if line.endswith(("?", "!")):
        return f"{line[:-1]}, {word}{line[-1]}"
    if line.endswith("."):
        return f"{line[:-1]}, {word}."
    return f"{line}, {word}."


# ---------- slot extractors ----------

_NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
              "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20,
              "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
              "eighty": 80, "ninety": 90, "hundred": 100, "half": 50, "max": 100, "full": 100}


_ONES = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
         "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
         "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
         "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
         "seventy": 70, "eighty": 80, "ninety": 90}
_WORD_ALIAS = {"half": 50, "max": 100, "maximum": 100, "full": 100, "hundred": 100}


def _number(text: str) -> int | None:
    m = re.search(r"\b(\d{1,3})\b", text)
    if m:
        return int(m.group(1))
    # "in AN hour", "in A minute", "in A FEW minutes". The article is the number
    # — but ONLY in front of a unit of time. A bare "a" meaning 1 everywhere is
    # the mistake that cost him seven pictures in query_clean ("a few pictures
    # of spider-man" became one picture), so the unit is required, not optional.
    m = re.search(r"\b(?:a|an)\s+(few\s+)?(?:second|minute|hour|day|week|month)s?\b",
                  text.lower())
    if m:
        return 3 if m.group(1) else 1
    toks = re.findall(r"[a-z]+", text.lower())
    # combine an adjacent tens + ones ("twenty five" -> 25); else take the first number word
    for i, w in enumerate(toks):
        if w in _TENS:
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            return _TENS[w] + (_ONES[nxt] if nxt in _ONES and _ONES[nxt] < 10 else 0)
        if w in _ONES:
            return _ONES[w]
        if w in _WORD_ALIAS:
            return _WORD_ALIAS[w]
    return None


def slots_volume(t: str) -> dict | None:
    n = _number(t)
    return {"percent": max(0, min(100, n))} if n is not None else None


_NOT_AN_APP = {"it", "that", "this", "the pc", "the computer", "computer", "pc", "everything",
               "all windows", "all the windows", "all", "the window", "windows", "down the pc",
               "down the computer", "up", "down", "the tab", "this tab", "the browser",
               # "run along" is a dismissal, not a request to launch an app called "along";
               # the launch verbs are common English words and catch these by accident.
               "along", "over", "away", "off", "out", "back", "ahead", "again", "late",
               "yourself", "himself", "jarvis", "there", "here", "now", "quiet", "dark"}


# The keys he actually names out loud. Deliberately a list rather than "any
# word after press": "press on" and "press ahead" are not keystrokes, and a
# router that accepts anything there would type gibberish into his desktop.
_NAMED_KEYS = ("enter", "return", "escape", "esc", "tab", "space", "spacebar",
               "backspace", "delete", "del", "up", "down", "left", "right",
               "home", "end", "page up", "page down", "f1", "f2", "f3", "f4",
               "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12")
# A combination, said the way people say it: "control s", "ctrl+s", "alt tab",
# "windows d". The modifier names are spelled out because he says "control",
# not "ctrl", when he is talking rather than typing.
_MODS = {"control": "ctrl", "ctrl": "ctrl", "alt": "alt", "shift": "shift",
         "windows": "win", "win": "win", "command": "ctrl", "cmd": "ctrl"}
_KEY_ALIAS = {"return": "enter", "esc": "escape", "del": "delete",
              "spacebar": "space", "page up": "pageup", "page down": "pagedown"}


def slots_press(t: str) -> dict | None:
    """Which key, from how he said it. None when no key was actually named."""
    m = re.search(r"\b(?:press|hit|tap|push)\s+(?:the\s+)?"
                  r"(?:(control|ctrl|alt|shift|windows|win|command|cmd)\s*\+?\s*)?"
                  r"([a-z0-9]+(?:\s+(?:up|down))?)\b", t)
    if not m:
        return None
    mod, key = m.group(1), (m.group(2) or "").strip()
    key = _KEY_ALIAS.get(key, key)
    if mod:
        # A single letter or digit is a real shortcut; "control the volume" is not.
        if len(key) != 1 and key not in _NAMED_KEYS:
            return None
        return {"keys": f"{_MODS[mod]}+{key}"}
    if key in _KEY_ALIAS.values() or key in _NAMED_KEYS:
        return {"keys": key}
    return None


def slots_app(t: str) -> dict | None:
    m = re.search(r"\b(?:open|launch|start|run|fire up|bring up|put on|close|quit|exit|kill)\s+(?:up\s+)?(?:the\s+|my\s+)?([a-z0-9 .+#-]{2,40}?)(?:\s+(?:for me|please|now|app|application))*[.!?]*$", t)
    if not m:
        return None
    name = m.group(1).strip()
    if not name or name in _NOT_AN_APP:
        return None
    # "put on some music" is a media request, not an app called "some music"
    if re.fullmatch(r"(?:some\s+|the\s+)?(?:music|tunes|songs?|a\s+song)", name):
        return None
    # "kill the video" / "close that video" is TURN THAT OFF, not an app
    # called "video" (2026-12-03: it routed to close_app)
    if re.fullmatch(r"(?:that\s+|this\s+)?(?:videos?|movie|film|show|stream|audio|sound|that|this|it)", name):
        return None
    # a bare generic word or a phrase that reads like a sentence, not an app name
    if name.startswith(("down ", "off ", "the ", "all ")) or len(name.split()) > 3:
        return None
    if re.search(r"https?://|\b\w+\.(?:com|org|net|io|gov|edu|co|tv|ai)\b", name):
        return None  # a website, not an app -> the LLM routes it to open_url
    if re.search(r"\.(?:xlsx?|docx?|pptx?|pdf|txt|md|csv|png|jpe?g|gif|mp[34]|zip|json|log)$", name):
        return None  # a document -> the LLM finds/opens the file instead of launching an app
    # And finally: IS it an app? The router canonicalises "open|launch|start|run|
    # put on ..." onto one seed sentence, so it matches at cosine 1.00 and the
    # threshold never gets a say - "open a bank account", "run a diagnostic" and
    # "put on a movie" all arrived here as open_app. Worse, open_app speaks
    # first, so he heard "Opening a bank account." before anything was tried.
    # A name that matches nothing installed is not an app; refusing the slot
    # hands the turn to the LLM, which can answer it properly.
    try:
        from tools.builtin import looks_launchable
        if not looks_launchable(name):
            return None
    except Exception:
        pass                      # never let the check itself break the skill
    return {"name": name}


_KNOWN_SITES = {
    "youtube": "youtube.com", "reddit": "reddit.com", "netflix": "netflix.com", "gmail": "mail.google.com",
    "amazon": "amazon.com", "wikipedia": "wikipedia.org", "github": "github.com", "twitch": "twitch.tv",
    "google": "google.com", "google docs": "docs.google.com", "google drive": "drive.google.com",
    "chatgpt": "chatgpt.com", "claude": "claude.ai", "linkedin": "linkedin.com", "instagram": "instagram.com",
    "twitter": "x.com", "espn": "espn.com", "hulu": "hulu.com", "ebay": "ebay.com", "printables": "printables.com",
    "thingiverse": "thingiverse.com", "outlook": "outlook.office.com", "canvas": "canvas.instructure.com",
}
_GO_TO = re.compile(r"^\s*(?:please\s+)?(?:go to|head (?:over )?to|take me to|pull up|bring up|navigate to)\s+"
                    r"(?:the\s+)?(?P<site>[a-z][a-z ]{1,24}?)(?:\s+(?:website|site|page))?\s*[.!?]*$", re.I)


def slots_site(t: str) -> dict | None:
    # "Go to youtube" names a place, not a URL - and with no URL this skill
    # stepped aside and the NEXT one paused his music (battery, 2026-09-17).
    g = _GO_TO.match(t or "")
    if g and g.group("site").strip().lower() in _KNOWN_SITES:
        return {"url": _KNOWN_SITES[g.group("site").strip().lower()]}
    m = re.search(r"(https?://\S+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|gov|edu|co|tv|ai|uk|ca)\b(?:/\S*)?)", t)
    return {"url": m.group(1)} if m else None


def say_site(slots: dict, res: dict) -> str:
    url = str(slots.get("url", "")).replace("https://", "").replace("http://", "").rstrip("/")
    return f"Opening {url} in your browser." if "error" not in res else f"I couldn't open {url}."


_SITE_WANTS_ANSWER = re.compile(r"\b(and|then|tell|what|read|summar\w*|say|says|find|look|check|show me)\b")


def site_direct(text: str) -> bool:
    """'open youtube.com' -> just open it; 'open x and tell me ...' -> let the LLM read it."""
    return not _SITE_WANTS_ANSWER.search(text.lower())


_TEACH_HEAD = re.compile(
    r"^(?:from now on[, ]*|ok[, ]*|okay[, ]*)?(?:when(?:ever)? i say|if i say|teach you(?: that)?(?: when i say)?)\s+",
    re.I)
_TEACH_CONNECTOR = re.compile(r"\s*(?:,|\bthen\b|\byou should\b|\byou\b|\bi want you to\b|\bthat means\b|\bit means\b|\bdo\b)\s*", re.I)


_ACTION_VERBS = {"mute", "unmute", "open", "close", "launch", "start", "quit", "set", "take", "lock",
                 "play", "pause", "skip", "search", "show", "remind", "turn", "go", "put", "lower",
                 "raise", "grab", "screenshot", "remember", "silence", "crank", "fire", "bring", "load"}


def slots_teach(t: str) -> dict | None:
    m = _TEACH_HEAD.search(t)
    if not m:
        return None
    rest = t[m.end():].strip(" ,.!?\"'")
    # "lights out, mute and open spotify" | "good night then lock the computer"
    parts = _TEACH_CONNECTOR.split(rest, maxsplit=1)
    if len(parts) != 2:
        # no comma/connector survived speech-to-text: split where the action verb starts
        words = rest.split()
        idx = next((i for i in range(1, len(words)) if words[i] in _ACTION_VERBS), None)
        if idx is None:
            return None
        parts = [" ".join(words[:idx]), " ".join(words[idx:])]
    phrase, action = parts[0].strip(" ,\"'"), parts[1].strip(" ,\"'")
    if len(phrase) < 2 or len(action) < 3:
        return None
    return {"phrase": phrase, "action": action}


_CORRECTION = re.compile(
    r"^(?:nope|no no no|not that one|not that|that's not it|that's not what i meant|that is wrong|that's wrong|wrong|no)\b(?!\s+(?:thanks?|thank you))"
    r"[,.!\s]*(?:i meant|i said|i wanted|i want|actually|do|it's|its)?[,\s]*(?P<rest>.*)$", re.I)


def slots_correction(t: str) -> dict | None:
    m = _CORRECTION.search(t)
    if not m:
        return None
    rest = m.group("rest").strip(" ,.")
    if re.fullmatch(r"(?:that's wrong|that is wrong|wrong|that|it|no|nope)?", rest):
        rest = ""
    return {"rest": rest}


_FOLDER_WORDS = {"desktop": "desktop", "documents": "documents", "document": "documents", "docs": "documents",
                 "downloads": "downloads", "download": "downloads", "pictures": "pictures", "photos": "pictures",
                 "picture": "pictures", "images": "pictures"}


def slots_folder(t: str) -> dict | None:
    for w, root in _FOLDER_WORDS.items():
        if re.search(rf"\b{w}\b", t):
            return {"path": root}
    return None


def say_folder(slots: dict, res: dict) -> str:
    if "error" in res:
        return "I couldn't open that folder."
    n = res.get("count", 0)
    return f"Here's your {slots['path']}: {n} item{'s' if n != 1 else ''}."


_FIND_A = re.compile(r"(?:file|folder|document)s?\s+(?:called|named|with|containing)\s+(.+?)"
                     r"(?:\s+(?:in|on|under)\s+(?:my\s+)?(desktop|documents|downloads|pictures))?[.!?]*$")
_FIND_B = re.compile(r"\b(?:find|search for|look for|locate|where is|where's)\s+(?:my\s+|the\s+|a\s+)?(.+?)"
                     r"(?:\s+(?:in|on|under)\s+(?:my\s+)?(desktop|documents|downloads|pictures))?[.!?]*$")


_FIND_C = re.compile(r"\bsearch\s+(?:my\s+)?(desktop|documents|downloads|pictures)\s+for\s+(.+?)[.!?]*$")


_MAKE_A_FILE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?(?:create|make|write|draft|start|compose|build|generate|"
    r"put together|type up)\b.*\b(?:document|doc|docx|spreadsheet|workbook|essay|letter|report|outline|"
    r"notes?|file|table|list)\b", re.I)


def slots_find(t: str) -> dict | None:
    # "Create a word document with my notes on photosynthesis" came here at
    # 1.00 and SEARCHED for a file called "my notes on photosynthesis"
    # (2026-09-17). Making a file is never finding one.
    if _MAKE_A_FILE.search(t or ""):
        return None
    mc = _FIND_C.search(t)
    if mc:
        return {"query": mc.group(2).strip(" '\""), "folder": mc.group(1)}
    m = _FIND_A.search(t) or _FIND_B.search(t)
    if not m:
        return None
    q = re.sub(r"^(?:file|folder|document)s?\s+", "", m.group(1).strip(" '\""))
    q = re.sub(r"\s+(?:file|folder|document)s?$", "", q)
    q = re.sub(r"\s+(?:in the name|from earlier|on my computer|on this pc)$", "", q)
    if not q or len(q) < 2:
        return None
    out = {"query": q}
    if m.group(2):
        out["folder"] = m.group(2)
    return out


_FOLDER_ONLY = re.compile(r"^(?:my\s+|the\s+)?(?:desktop|documents?|downloads?|pictures?|files?|folders?)$")


def say_find(slots: dict, res: dict) -> str:
    if "error" in res:
        return "I couldn't search for that."
    n = res.get("count", 0)
    if n == 0:
        return f"I couldn't find anything called {slots['query']}."
    first = res.get("results", [{}])[0]
    if n == 1:
        return f"Found it: {first.get('name')} in your {first.get('where')}."
    return f"I found {n} matches; the closest is {first.get('name')} in your {first.get('where')}."


def say_bin(_s: dict, res: dict) -> str:
    if "error" in res:
        return res["error"] if res["error"].startswith("nothing") else "I couldn't read the recycle bin."
    n = res.get("count", 0)
    if n == 0:
        return "Your recycle bin is empty."
    items = res.get("items", [])
    names = ", ".join(i["name"] for i in items[:3])
    if n <= 3:
        return f"The recycle bin has {n} item{'s' if n != 1 else ''}: {names}."
    return f"The recycle bin has {n} items. The most recent are {names}."


def say_restore(slots: dict, res: dict) -> str:
    if "error" in res:
        return res["error"] + "."
    return f"Restored {res.get('restored')}."


_RESTORE = re.compile(r"\b(?:restore|undelete|put\s+back|bring\s+back|recover|undo\s+the\s+delete)\b"
                      r"(?:\s+(?:the|my|that)?\s*)?(.{2,60}?)?(?:\s+from\s+(?:the\s+)?(?:recycle\s*bin|trash))?[.!?]*$")


def slots_restore(t: str) -> dict | None:
    m = _RESTORE.search(t)
    if not m:
        return None
    name = (m.group(1) or "").strip(" '\"")
    name = re.sub(r"^(?:file|folder|document)s?\s+(?:called|named)\s+", "", name)
    return {"name": name} if len(name) >= 2 else None



# ---- markets and news (realm 2: live every time, never cached) ---------------
_TICKER_LEAD = re.compile(
    r"\b(?:price|quote|stock|share[s]?|trading at|worth|cost of|how much is|"
    r"how'?s|hows|what'?s|whats|is)\b", re.I)
# A company can appear after a preposition ("price OF apple", "say about apple")
# or straddled by the question itself ("what's APPLE trading at", "is NVIDIA a buy").
_CO_PATTERNS = [
    re.compile(r"\b(?:price|quote|target|rating|ratings|recommendations?)\s+(?:of|for|on)\s+(?P<n>.+?)(?:\s+stock|\s+shares?)?[.!?]*$", re.I),
    re.compile(r"\b(?:about|regarding|on)\s+(?P<n>.+?)[.!?]*$", re.I),
    re.compile(r"\b(?:what'?s|whats|how'?s|hows|how is|what is|how are)\s+(?P<n>.+?)\s+(?:trading|doing|stock|shares?|at|priced)\b", re.I),
    re.compile(r"^\s*(?:is|are)\s+(?P<n>.+?)\s+(?:a|an)\s+(?:good\s+)?(?:buy|sell|hold)\b", re.I),
    re.compile(r"\b(?:of|for)\s+(?P<n>.+?)[.!?]*$", re.I),
]
# trailing words that are never part of a company name
_CO_TAIL = re.compile(
    r"\s*\b(?:stock|stocks|shares?|share price|stock price|price|quote|doing|today|"
    r"right now|now|at|a buy|a good buy|a sell|a hold|currently|this morning)\b\s*$", re.I)
# Checked BEFORE and AFTER the article strip: "the market" and the "market" it
# becomes must both be refused, or "how's the market doing" asks Finnhub for a
# company called Market instead of falling through to the market-wide skill.
_STOP_CO = {"market", "markets", "stock market", "economy", "news", "it", "that",
            "them", "things", "stocks", "shares", "portfolio", "my portfolio",
            "everything", "analysts", "wall street", "s and p", "sp 500", "dow",
            "nasdaq", "the market", "the markets", "the stock market", "the economy",
            "the news", "the analysts"}


def _company_from(t: str) -> str | None:
    for pat in _CO_PATTERNS:
        m = pat.search(t)
        if not m:
            continue
        name = re.sub(r"\s+", " ", m.group("n")).strip(" .?!'\"")
        for _ in range(3):                     # "nvidia stock price" -> "nvidia"
            trimmed = _CO_TAIL.sub("", name).strip()
            if trimmed == name:
                break
            name = trimmed
        if name.lower() in _STOP_CO:
            return None
        name = re.sub(r"^(?:the|a|an)\s+", "", name, flags=re.I).strip()
        if (name and name.lower() not in _STOP_CO and 1 < len(name) <= 34
                and name.lower() not in ("the", "a", "an", "this", "that", "my")):
            return name
    return None


def slots_quote(t: str) -> dict | None:
    """"what's apple trading at" -> {'symbol': 'apple'}. Refuses when no company is
    named, so "how's the market doing" falls through to the market-wide skill."""
    if not _TICKER_LEAD.search(t):
        return None
    name = _company_from(t)
    return {"symbol": name} if name else None


def say_quote(slots: dict, res: dict) -> str:
    if "error" in res:
        return res["error"]
    d, pct = res.get("change", 0), res.get("percent", 0)
    way = "up" if d > 0 else "down" if d < 0 else "flat"
    if way == "flat":
        return f"{res['name']} is at {res['price']} dollars, flat on the day."
    return (f"{res['name']} is at {res['price']} dollars, {way} "
            f"{abs(d)} or {abs(pct)} percent today.")


def slots_analyst(t: str) -> dict | None:
    name = _company_from(t)
    return {"symbol": name} if name else None


def say_analyst(slots: dict, res: dict) -> str:
    if "error" in res:
        return res["error"]
    n = res.get("analysts", 0)
    line = (f"Of {n} analysts covering {res['name']}, {res['buy']} say buy, "
            f"{res['hold']} hold and {res['sell']} sell.")
    if res.get("target_mean"):
        line += f" Their average price target is {res['target_mean']} dollars."
    return line


def say_press(sl: dict, res: dict) -> str:
    if isinstance(res, dict) and res.get("error"):
        return res["error"]
    key = (sl or {}).get("keys", "")
    return f"Pressed {key}." if key else "Done, sir."


_NOT_TO_PHONE = re.compile(
    r"\b(?:call|ring|dial|facetime)\b"
    r"|\b(?:text|message|tell|email|notify|phone|write to)\s+(?:my\s+|your\s+|the\s+)?"
    r"(?:mom|dad|mother|father|mum|parents|brother|sister|wife|husband|girlfriend|boyfriend|friend|"
    r"professor|teacher|boss|doctor|dentist|everyone|someone|somebody|them|him|her)\b", re.I)


def slots_to_phone(t: str) -> dict | None:
    """HIS phone, for something that exists. "Call mom" went here as a reflex and
    texted HIM "Sent to your phone, sir." (2026-09-17 20:10). Calling anyone, or
    messaging anyone but him, is not this and is not anything."""
    if _NOT_TO_PHONE.search(t or ""):
        return None
    return {}


def say_to_phone(_s: dict, res: dict) -> str:
    if "error" in res:
        return res["error"]
    return "Sent to your phone, sir."


def say_article(_s: dict, res: dict) -> str:
    if "error" in res:
        return res["error"]
    title = (res.get("title") or "").strip()
    return f"Opening it: {title}." if title else "Opening it now."


def say_take(_s: dict, res: dict) -> str:
    """The market view. Already composed as speech by analyst.py - do not rebuild
    it here, or the judgement decays back into the list of prices he rejected."""
    if "error" in res:
        return res["error"]
    return res.get("spoken") or "I couldn't get a read on the market right now."


def say_spoken(_s: dict, res: dict) -> str:
    """Market intelligence composes its own speech (market_intel.py): the
    numbers as a sentence, the story from the desks, the experts. Rebuilding
    it here would turn it back into the list of prices he rejected."""
    if "error" in res:
        return res["error"]
    return res.get("spoken") or "I couldn't get a read on that just now."


_EARNINGS_WINDOW = [
    (re.compile(r"\btoday\b", re.I), 1),
    (re.compile(r"\btomorrow\b", re.I), 2),
    (re.compile(r"\bnext (?:two|2) weeks\b|\bfortnight\b", re.I), 14),
    (re.compile(r"\bnext week\b", re.I), 14),
    (re.compile(r"\bthis week\b|\bcoming (?:days|week)\b", re.I), 7),
]


def slots_earnings(t: str) -> dict | None:
    """'any earnings this week' -> 7 days; 'tomorrow' -> 2; default a week."""
    for pat, days in _EARNINGS_WINDOW:
        if pat.search(t):
            return {"days": days}
    return {}


def say_watchlist(_s: dict, res: dict) -> str:
    """His own names, biggest mover first — that is the one he wants to hear."""
    if "error" in res:
        return res["error"]
    rows = res.get("stocks") or []
    if not rows:
        return "None of your stocks came back just now."
    parts = []
    for r in rows[:5]:
        pct = r.get("percent") or 0
        way = "up" if pct > 0 else "down" if pct < 0 else "flat"
        parts.append(f"{r['name']} is {way} {abs(pct)} percent at {r['price']} dollars"
                     if way != "flat" else
                     f"{r['name']} is flat at {r['price']} dollars")
    return "; ".join(parts) + "."


def say_markets(_s: dict, res: dict) -> str:
    if "error" in res:
        return res["error"]
    parts = []
    for m in res.get("markets", []):
        p = m["percent"]
        way = "up" if p > 0 else "down" if p < 0 else "flat"
        parts.append(f"{m['name']} is {way} {abs(p)} percent" if way != "flat"
                     else f"{m['name']} is flat")
    return ("; ".join(parts) + ".") if parts else "No market data came back."


_NEWS_TOPICS = {
    "world": "world", "international": "world", "global": "world",
    "us": "us", "national": "us", "america": "us", "american": "us",
    "business": "business", "market": "business", "markets": "business",
    "financial": "business", "finance": "business", "economy": "business",
    "tech": "technology", "technology": "technology",
    "science": "science", "space": "science",
    "sport": "sports", "sports": "sports",
    "local": "local", "boston": "local", "massachusetts": "local",
}
_NEWS_ABOUT = re.compile(r"\b(?:about|on|regarding|around|to do with)\s+(.{2,40}?)[.!?]*$", re.I)


def slots_news(t: str) -> dict | None:
    out: dict = {}
    for word, topic in _NEWS_TOPICS.items():
        if re.search(r"\b" + word + r"\b", t):
            out["topic"] = topic
            break
    m = _NEWS_ABOUT.search(t)
    if m:
        q = m.group(1).strip(" .?!'\"")
        q = re.sub(r"^(?:the|a|an)\s+", "", q, flags=re.I).strip()
        # "news about technology" is a topic, not a keyword search
        if q and q.lower() not in _NEWS_TOPICS and len(q) > 2:
            out["query"] = q
    return out


def _headline_lines(items: list, limit: int) -> str:
    return " ".join(f"{i['headline']}, from {i['source']}, {i['when']}."
                    for i in items[:limit])


def say_news(slots: dict, res: dict) -> str:
    if "error" in res:
        return res["error"]
    items = res.get("items") or []
    if not items:
        return "Nothing came back just now."
    what = slots.get("query") or ("top" if res.get("topic") == "top" else res.get("topic", "top"))
    head = f"Here's the latest on {what}." if slots.get("query") else f"Here's the {what} news."
    return head + " " + _headline_lines(items, 3)


def say_breaking(_s: dict, res: dict) -> str:
    if "error" in res:
        return res["error"]
    if res.get("nothing_breaking"):
        latest = res.get("latest") or []
        return ("Nothing breaking in the last few hours. The most recent is: "
                + _headline_lines(latest, 1)) if latest else "Nothing breaking right now."
    return "Breaking in the last few hours. " + _headline_lines(res.get("items") or [], 3)


_SWITCH = re.compile(r"\b(?:switch (?:over )?to|focus on|focus|go back to|jump to|bring me to|show me the)\s+(?:the\s+|my\s+)?(.+?)(?:\s+window|\s+app)?[.!?]*$")


def slots_switch(t: str) -> dict | None:
    m = _SWITCH.search(t)
    if not m:
        return None
    name = m.group(1).strip()
    # "What do you think I should focus on tonight" ran focus_window("tonight")
    # and answered "I don't see a tonight window open" (2026-09-17 19:05).
    if re.search(r"\b(?:should|think|need to|want to|have to|trying to|going to|can't|cannot|help me)\b", t or "", re.I) \
            or re.fullmatch(r"(?:the\s+)?(?:tonight|today|tomorrow|this week|now|first|next|school|studying|"
                            r"(?:my\s+)?(?:work|studies|homework|exam|exams|essay|classes|assignment|project|reading))", name, re.I):
        return None
    # "go back to full screen" is about JARVIS's own window, not an app
    # called "full screen" (it looked for one, 2026-09-17).
    if re.fullmatch(r"(?:the\s+)?full[ -]?(?:screen|size|window)(?:\s+(?:again|mode))?", name, re.I):
        return None
    # "switch to a british voice" is about HIS voice, not a window title
    if re.search(r"\b(?:voice|accent|language|tone)\b", name):
        return None
    # NOR IS A NUMBER A WINDOW. "focus on number 6" means the sixth picture on
    # screen; it came here at 1.00 confidence and sent JARVIS looking for a
    # window called "number 6". Nobody names a window after a bare number, so
    # declining lets the picture-picking skill have it instead.
    # ...and dictation writes the number as a WORD: "focus on image eight" went
    # looking for a window called "image eight" (2026-09-06).
    if re.fullmatch(r"(?:the\s+)?(?:image|picture|photo|pic|number|no\.?|#)?\s*"
                    rf"(?:number\s*)?(?:\d{{1,2}}|{_CARD})\s*(?:one|image|picture|photo|pic)?",
                    name, re.I):
        return None
    return {"title": name} if 1 < len(name) <= 40 else None


def say_switch(slots: dict, res: dict) -> str:
    if "error" in res:
        return f"I don't see a {slots['title']} window open."
    return f"Switching to {res.get('focused') or slots['title']}."


_WATCH_METRIC = [("cpu", r"\bcpu\b|\bprocessor\b"), ("ram", r"\bram\b|\bmemory\b"),
                 ("disk_free_gb", r"\bdisk\b|\bstorage\b|\bdrive\b|\bspace\b"), ("battery", r"\bbattery\b")]
_WATCH_HEAD = re.compile(r"\b(?:tell me|let me know|warn me|alert me|notify me|ping me|say something)\b")


# EVENTS, not thresholds. "Tell me when the download finishes" has no number in
# it and nothing to compare: it is a one-shot watch (standing.py), and each
# extractor below REFUSES anything that is not its kind so the router's
# refusal chain hands the sentence to the next skill rather than the model.
_WATCH_ANY = re.compile(r"\bwatch\b|\bkeep an eye on\b|\bwatch(?:ing)? for\b")
_FINISH = re.compile(r"\b(?:finish(?:es|ed)?|is (?:finished|done|complete|over|through)|(?:has|have) finished|"
                     r"done|completes?|completed|ends?|ended|wraps up|exits?|closes|stops running|stops|quits)\b")
_DL_WORDS = re.compile(r"\bdownload(?:s|ing|ed)?\b")
_FILE_WORDS = re.compile(r"\b(?:file|appears|shows up|lands|arrives|turns up|comes in)\b")
_CHARGE_WORDS = re.compile(r"\b(?:battery|charged|charge|charging|hits|reaches|percent)\b")
_THRESHOLD = re.compile(r"\b(?:above|over|exceeds|more than|higher than|below|under|drops below|less than|lower than|falls under|drops|falls|passes)\b\s*(\d{1,4})")
_BELOW = re.compile(r"\b(?:below|under|drops|falls|less than|lower than|dies|dying|low)\b")
_CANCEL = re.compile(r"\b(?:stop|cancel|never mind|nevermind|quit|forget)\b")


def _is_event_watch(t: str) -> bool:
    if not (_WATCH_HEAD.search(t) or _WATCH_ANY.search(t)):
        return False
    if _THRESHOLD.search(t) or _CANCEL.search(t):
        return False
    if re.match(r"^(?:download|get|grab|fetch|save|install|run|start|open)\b", t):
        return False                # an ORDER that ends "...and tell me when it's done"
    return bool(_FINISH.search(t) or _DL_WORDS.search(t) or _FILE_WORDS.search(t)
                or re.search(r"\b(?:charged|fully charged|full)\b", t)
                or re.search(r"\bbattery\b.*\b(?:hits|reaches|gets to|is at)\b\s*\d", t))


def slots_watch(t: str) -> dict | None:
    if not _WATCH_HEAD.search(t) and not re.search(r"\bwatch\b|\bkeep an eye on\b", t):
        return None
    if _is_event_watch(t):
        return None                 # a finish, a download, a file, a charge: not mine
    metric = next((m for m, pat in _WATCH_METRIC if re.search(pat, t)), None)
    if not metric:
        return None
    m = re.search(r"\b(above|over|exceeds|more than|higher than|hits|reaches|passes|below|under|drops below|less than|lower than|falls under)\b\s*(\d{1,4})", t)
    if not m:
        return None
    if metric == "battery" and m.group(1) in ("hits", "reaches"):
        return None                 # "when the battery hits 80" is a charge event, once
    op = "<" if m.group(1) in ("below", "under", "drops below", "less than", "lower than", "falls under") else ">"
    out = {"metric": metric, "op": op, "value": int(m.group(2))}
    h = re.search(r"\bfor\s+(\d{1,3})\s*(?:minutes?|mins?)\b", t)
    if h:
        out["for_min"] = int(h.group(1))
    return out


def say_watch(slots: dict, res: dict) -> str:
    return "Okay. " + str(res.get("watching", "I'll keep an eye on it.")) if "error" not in res else "I couldn't set that up."


_IT_WORDS = re.compile(r"^(?:it|it's|its|that|that's|this|the|my|that one|this one|the thing|everything|stuff|all)$")


def _event_target(t: str, stop: re.Pattern) -> str:
    """The thing between 'when/once/after/if' and the verb that says it is
    over: 'tell me when handbrake finishes' -> 'handbrake'; 'the build is
    done' -> 'build'. Empty when it is only 'it'."""
    m = re.search(r"\b(?:when|once|after|if|whenever)\s+(.+?)\s*(?=" + stop.pattern + r")", t)
    if not m:
        m = re.search(r"\b(?:on|for)\s+(.+?)\s*(?=" + stop.pattern + r"|$)", t)
    if not m:
        return ""
    name = m.group(1).strip()
    name = re.sub(r"^(?:the|my|that|this|our|a|an)\s+", "", name)
    name = re.sub(r"\s+(?:is|has|have|gets|get|are|will be|finally|actually)\s*$", "", name).strip()
    name = re.sub(r"\b(?:program|process|app|application|job|task|thing)\s*$", "", name).strip()
    if not name or _IT_WORDS.match(name):
        return ""
    return name[:40]


def slots_watch_process(t: str) -> dict | None:
    if not _is_event_watch(t) or _DL_WORDS.search(t) or _CHARGE_WORDS.search(t):
        return None
    if _FILE_WORDS.search(t) and not _FINISH.search(t):
        return None
    if not _FINISH.search(t):
        return None
    name = _event_target(t, _FINISH)
    if not name:
        return None                 # "tell me when it's done" with no 'it': the model may ask
    return {"name": name}


def say_watch_process(slots: dict, res: dict) -> str:
    if "error" in res:
        return str(res["error"]) if res["error"].endswith("sir.") else "I couldn't set that up, sir."
    return str(res.get("watching") or "I'll keep an eye on it, sir.")


def slots_watch_download(t: str) -> dict | None:
    if not _is_event_watch(t) or not _DL_WORDS.search(t):
        return None
    if _FOLDER_WORD.search(t) and _FILE_WORDS.search(t):
        return None                 # "a file appears IN downloads" is a folder watch
    name = ""
    m = re.search(r"\bwhen\s+(?:the\s+|my\s+)?(.+?)\s+(?:finishes|is done|has finished|completes|is finished|lands|arrives|comes in)\s+downloading\b", t)
    if m:
        name = m.group(1).strip()
    else:
        m = re.search(r"\bdownload(?:ing)?\s+of\s+(?:the\s+)?([a-z0-9 ._-]{2,40}?)\s+(?:finishes|is done|has finished|completes|is finished|lands|arrives)", t)
        if m:
            name = m.group(1).strip()
    if _IT_WORDS.match(name) or name in ("download", "downloads", "my download", "the download", "file", "that file", "the file"):
        name = ""
    return {"name": name}


def say_watch_download(slots: dict, res: dict) -> str:
    return str(res.get("watching") or "I'll keep an eye on the downloads, sir.") if "error" not in res else "I couldn't set that up, sir."


_FOLDER_WORD = re.compile(r"\b(?:in|into|on|to)\s+(?:my\s+|the\s+)?(downloads|download folder|documents|desktop|pictures|photos)\b")


def slots_watch_file(t: str) -> dict | None:
    if not _is_event_watch(t) or _CHARGE_WORDS.search(t):
        return None
    if not _FILE_WORDS.search(t):
        return None
    f = _FOLDER_WORD.search(t)
    if not f:
        return None
    if _DL_WORDS.search(t) and not f.group(1).startswith("download"):
        return None                 # "...finishes downloading" is the download watch's
    folder = f.group(1).split()[0]
    m = re.search(r"\b(?:when|once|if|whenever)\s+(?:a\s+|an\s+|the\s+|my\s+)?(.+?)\s+(?:appears|shows up|lands|arrives|turns up|comes in|is in|gets)\b", t)
    pattern = (m.group(1).strip() if m else "")
    pattern = re.sub(r"\b(?:file|something|anything|new file|a file)\b", "", pattern).strip(" .,")
    pattern = re.sub(r"\s+(?:called|named)\s*$", "", pattern).strip()
    named = re.search(r"\b(?:called|named)\s+([a-z0-9._ -]{2,40}?)\s+(?:appears|shows up|lands|arrives|turns up)", t)
    if named:
        pattern = named.group(1).strip()
    if _IT_WORDS.match(pattern) or pattern in ("new", "a new"):
        pattern = ""                # "a file", "something": any new file there
    return {"pattern": pattern[:60], "folder": folder}


def say_watch_file(slots: dict, res: dict) -> str:
    if "error" in res:
        return str(res["error"]) if str(res["error"]).endswith(".") else "I couldn't set that up, sir."
    return str(res.get("watching") or "I'll keep an eye on that folder, sir.")


def slots_watch_story(t: str) -> dict | None:
    """ "let me know if you hear more about that" -> the story just discussed;
    "...more about the Framingham fire" -> that."""
    m = re.search(r"\b(?:more|anything else|updates?|news) (?:about|on|regarding|with) (.+?)[.?!]*$", (t or "").lower())
    about = (m.group(1).strip() if m else "")
    if re.fullmatch(r"(?:that|this|it|that story|this story|that one|the story|them|those)", about or "that"):
        about = ""
    return {"about": about}


def say_watch_story(slots: dict, res: dict) -> str:
    return str(res.get("watching") or res.get("error") or "I couldn't set that up, sir.")


def slots_watch_battery(t: str) -> dict | None:
    if not (_WATCH_HEAD.search(t) or _WATCH_ANY.search(t)):
        return None
    if _THRESHOLD.search(t) or _BELOW.search(t):
        return None                 # falling levels are the metric rule's
    if not re.search(r"\b(?:battery|charged|charge|charging)\b", t):
        return None
    if re.search(r"\bphone\b", t):
        return None                 # his phone's battery is the phone's business (awareness)
    m = re.search(r"\b(\d{1,3})\s*(?:%|percent)?\b", t)
    if m and re.search(r"\b(?:hits|reaches|gets to|is at|at|to)\s+" + m.group(1), t):
        return {"percent": max(1, min(100, int(m.group(1))))}
    if re.search(r"\b(?:charged|full|fully|done charging|finished charging|topped up)\b", t):
        return {"percent": 100}
    return None


def say_watch_battery(slots: dict, res: dict) -> str:
    if "error" in res:
        return str(res["error"]) if str(res["error"]).endswith("sir.") else "I couldn't set that up, sir."
    return str(res.get("watching") or "I'll keep an eye on the battery, sir.")


def slots_watch_list(t: str) -> dict | None:
    if not re.search(r"\b(?:watching|waiting|keeping an eye|keep an eye|monitoring|keeping track|watches|watch list|watching for|looking out for)\b", t):
        return None
    if re.search(r"\b(?:tell me|let me know|warn me|alert me|notify me|ping me)\s+(?:when|if|once)\b", t):
        return None                 # setting one, not asking about them
    if _CANCEL.search(t):
        return None                 # dropping one is unwatch's
    return {}


def say_watch_list(_s: dict, res: dict) -> str:
    return str(res.get("spoken") or "I'm not watching for anything at the moment, sir.")


def slots_unwatch(t: str) -> dict | None:
    if not re.search(r"\b(?:stop|quit|cancel|forget about)\b.*\b(?:watching|monitoring|alert|alerts|warning|telling me|rule|rules|watch|waiting)\b", t) and \
            not re.search(r"\bstop (?:watching|monitoring|waiting)\b", t) and \
            not re.search(r"\b(?:never mind|forget)\b.*\b(?:download|build|battery|watch)\b", t):
        return None
    metric = next((m for m, pat in _WATCH_METRIC if re.search(pat, t)), None)
    out: dict = {"metric": metric}
    if not metric:
        # an EVENT watch, named: "stop watching for the download", "cancel
        # the handbrake watch". Nothing named means everything.
        m = re.search(r"\b(?:watching|waiting|monitoring|about|cancel|forget about)\s+(?:for\s+|on\s+)?(?:the\s+|my\s+|that\s+)?([a-z0-9 ._-]{2,40}?)\s*(?:watch|alert|rule|finishing|finish|one)?\s*$", t)
        name = (m.group(1).strip() if m else "")
        name = re.sub(r"\b(?:everything|all of it|all of them|them all|all)\b", "", name).strip()
        if name and not _IT_WORDS.match(name):
            out["watch"] = name
    return out


def say_unwatch(slots: dict, res: dict) -> str:
    n = res.get("removed", 0)
    return "Done, I've stopped watching that." if n else "I wasn't watching anything like that."


_WX_PLACE = re.compile(r"\b(?:in|for|at|around)\s+(?!the\b)([a-z][a-z .'-]{2,40}?)(?:\s+(?:right now|today|tomorrow|tonight|this (?:morning|afternoon|evening)|now))?[.!?]*$")


def slots_weather(t: str) -> dict | None:
    if not re.search(r"\b(?:weather|forecast|temperature|rain|raining|snow|snowing|hot|cold|humid|umbrella|degrees)\b", t):
        return None
    if re.search(r"\bon\s+(?:mars|the moon|venus|jupiter|saturn|pluto|mercury|neptune|uranus|the sun)\b", t):
        return None   # astronomy trivia, not a forecast
    out: dict = {"when": "tomorrow" if re.search(r"\btomorrow\b", t) else "now"}
    t = re.sub(r"\b(?:tomorrow|today|tonight|right now|now|this (?:morning|afternoon|evening|weekend))\b", " ", t)
    t = re.sub(r"\b(?:for|in|at|around)\s+(?=(?:for|in|at|around)\b)", "", t)   # "for tomorrow in X" -> "in X"
    t = re.sub(r"\s+", " ", t).strip()
    m = _WX_PLACE.search(t)
    if m:
        place = m.group(1).strip()
        if place not in ("my area", "my town", "my city", "here", "home"):
            out["location"] = place
    return out


def say_weather(slots: dict, res: dict) -> str:
    if "error" in res:
        return res["error"] + "."
    loc = res.get("location", "your area").split(",")[0]
    now = res.get("now", {})
    if slots.get("when") == "tomorrow" and "tomorrow" in res:
        d = res["tomorrow"]
        rain = f", with a {d['rain_chance']} percent chance of rain" if d.get("rain_chance") not in (None, 0) else ""
        return f"Tomorrow in {loc}: {d['conditions']}, high of {d['high']} and low of {d['low']}{rain}."
    d = res.get("today", {})
    feels = f", feels like {now['feels_like']}" if abs(now.get("feels_like", now.get("temp", 0)) - now.get("temp", 0)) >= 3 else ""
    rain = f" There's a {d['rain_chance']} percent chance of rain today." if d.get("rain_chance", 0) and d["rain_chance"] >= 30 else ""
    return f"It's {now.get('temp')} degrees and {now.get('conditions')} in {loc}{feels}. Today's high is {d.get('high')}, low {d.get('low')}.{rain}"


_UI_VIEWS = {"files": "files", "file": "files", "apps": "apps", "app": "apps", "windows": "apps", "system": "system",
             "browser": "browser", "web": "browser", "memory": "memory", "memories": "memory", "tasks": "tasks",
             "reminders": "tasks", "diagnostics": "diagnostics", "settings": "settings", "conversation": "conversation",
             "chat": "conversation", "media": "media", "pictures": "media", "research": "research",
             "history": "history", "about": "about", "voice": "settings", "options": "settings"}

_ORDINALS = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "sixth": 5,
             "seventh": 6, "eighth": 7, "1st": 0, "2nd": 1, "3rd": 2, "4th": 3,
             "one": 0, "two": 1, "three": 2, "four": 3}

# PICKING A PICTURE BY NUMBER, which is how he actually refers to them. The
# grid is four across and two down, so the number IS the layout order: 1-4 along
# the top, then back to the left for 5. Nothing here needs to know that — the
# index is the position in the list — but it is the thing he is reading off the
# screen, so it is written down.
_CARD = (r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|"
         r"eleven|twelve)")
_CARD_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
               "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
               "twelve": 12}


def _num_word(w: str) -> int | None:
    w = (w or "").strip().lower()
    if w.isdigit():
        return int(w)
    return _CARD_WORDS.get(w)


# "image number 6", "image 4", "focus on number 3", "picture six", "number 6".
# A bare number needs "number"/"image"/"picture" in front of it: "show me 5
# images of spiderman" must stay a search, not a demand for image five.
_IMAGE_INDEX = re.compile(
    r"\b(?:image|picture|photo|pic|number|no\.?|#)\s*"
    rf"(?:number\s*)?(?P<n>{_CARD})\b"
    r"|\bfocus\s+(?:on\s+)?(?:the\s+)?(?:image|picture|photo|pic|number|#)?\s*"
    rf"(?P<n2>{_CARD})\b", re.I)
# "just give me 1 through 4", "only 2 to 5", "show 1-4"
_IMAGE_RANGE = re.compile(
    rf"\b({_CARD})\s*(?:-|–|to|through|thru|until)\s*({_CARD})\b", re.I)

_KEEP_FOR = re.compile(r"\b(?:keep|pin|hold)\b.*?\bfor\s+(?:the next\s+)?(an?\s+|\d+\s*|one\s+|two\s+|five\s+|ten\s+|fifteen\s+|twenty\s+|thirty\s+)?(hour|hours|minutes?|min)\b")
# Named for its one job. This used to be a second `_NUM_WORDS`, silently
# shadowing the fuller dict at the top of the file for every runtime caller —
# and a third definition (for finger counts) then landed on top of BOTH and
# turned this dict into a tuple, crashing "keep it for ten minutes". One name,
# one meaning.
_PIN_AMOUNTS = {"a": 1, "an": 1, "one": 1, "two": 2, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}


def slots_ui(t: str) -> dict | None:
    # "close this tab" is a BROWSER tab, not the HUD. It used to be in this
    # list, so the browser tab stayed open, the HUD panels vanished, and he
    # heard "Done." — while "close the panels" is the HUD and stays.
    if re.search(r"\b(?:close|quit)\b.*\b(?:tab|tabs|window)\b", t):
        return None
    if re.search(r"\b(?:hide|close|clear|dismiss)\b.*\b(?:everything|all|the panels?|the stage|that|this|it)\b|^(?:hide|dismiss)\b", t):
        return {"action": "hide"}
    # "bring that back" / "bring back the pictures" — restore the last stage (§6.3)
    if re.search(r"\bbring\b.*\bback\b|\brestore\b.*\b(?:that|it|the stage|the panel)\b|\bput (?:that|it) back\b", t):
        return {"action": "restore"}
    # "keep it for ten minutes" — a timed pin
    mk = _KEEP_FOR.search(t)
    if mk:
        amount, unit = (mk.group(1) or "").strip(), mk.group(2)
        n = int(amount) if amount.isdigit() else _PIN_AMOUNTS.get(amount, 10)
        return {"action": "pin", "minutes": n * 60 if unit.startswith("hour") else n}
    if re.search(r"\b(?:pin|keep)\b.*\b(?:that|this|it|the panel|the tab|open|up)\b", t):
        return {"action": "pin"}
    if re.search(r"\bunpin\b|\bstop pinning\b|\blet it (?:go|fade)\b", t):
        return {"action": "unpin"}
    # A RANGE: "just give me one to four", "only show 2-5".
    # Checked before the single-index rules, or "1 to 4" is read as "1".
    mr = _IMAGE_RANGE.search(t)
    if mr:
        lo = _num_word(mr.group(1))
        hi = _num_word(mr.group(2))
        if lo and hi and 1 <= lo <= hi <= 24:
            return {"action": "range", "from": lo - 1, "to": hi - 1}

    # ONE OF THE PICTURES, BY NUMBER. His numbering, and it is what the grid
    # already does: four across the top, then back to the left and down — so the
    # index is simply the order they were laid out in.
    #
    # This used to accept ORDINALS only ("the third one"), and cardinals are how
    # he actually talks: "image number 6" got no reflex at all, and "focus on
    # number 6" went to the WINDOW switcher, which went looking for a window
    # called "number 6". The word "focus" was owned by switching windows.
    mi = _IMAGE_INDEX.search(t)
    if mi:
        n = _num_word(mi.group("n") or mi.group("n2") or "")
        if n and 1 <= n <= 24:
            return {"action": "focus", "index": n - 1}

    # image focus: "bigger", "zoom in on the third one", "show me the second one"
    if re.search(r"\b(?:bigger|enlarge|zoom in|blow (?:it|that) up|full ?size)\b", t) or \
       re.search(r"\b(?:show|focus|zoom)\b.*\bthe\s+(?:first|second|third|fourth|fifth|sixth|seventh|eighth|1st|2nd|3rd|4th)\s+(?:one|image|picture|photo|pic)\b", t):
        mo = re.search(r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth|1st|2nd|3rd|4th)\b", t)
        return {"action": "focus", "index": _ORDINALS.get(mo.group(1), 0) if mo else 0}
    if re.search(r"\b(?:smaller|zoom out|back to the grid|show (?:them|the grid|all of them)( again)?)\b", t):
        return {"action": "focus", "index": None}
    # old tab-era phrasings land on the settings stage — the nearest designed surface
    # ...unless the menu is Windows' own: "open the start menu" opened JARVIS's
    # settings panel and answered "Here you go."
    if re.search(r"\b(?:start|context|file|edit|right[- ]click)\s+menu\b", t):
        return None
    if re.search(r"\b(?:show|bring up|pull up|open|display)\b.*\b(?:tabs|menu|navigation|nav|the bar|panels|hidden)\b", t):
        return {"action": "show", "view": "settings"}
    # "show settings", "open the history", "pull up diagnostics" — suffix optional now
    m = re.search(r"\b(?:show|bring up|pull up|open|go to|display|switch to)\b\s+(?:me\s+)?(?:the\s+|my\s+|your\s+)?([a-z]+)\s*(?:tab|panel|view|screen|page)?\b", t)
    if m and m.group(1) in _UI_VIEWS:
        return {"action": "show", "view": _UI_VIEWS[m.group(1)]}
    # "settings, history" / bare "settings" — land on a section directly
    ms = re.search(r"^(?:settings|options)\b[,:]?\s*([a-z]+)?$", t)
    if ms:
        sec = ms.group(1)
        return {"action": "show", "view": _UI_VIEWS.get(sec or "settings", "settings")}
    return None


def say_ui(slots: dict, res: dict) -> str:
    a = slots.get("action")
    if a == "pin" and slots.get("minutes"):
        n = slots["minutes"]
        return f"I'll keep it up for {n // 60} hour{'s' if n >= 120 else ''}." if n >= 60 else f"I'll keep it up for {n} minutes."
    return {"hide": "Done.", "pin": "Pinned.", "unpin": "Unpinned.", "restore": "Bringing it back.",
            "focus": "There."}.get(a, "Here you go.")


_PC_NOT_JARVIS = re.compile(r"\b(computer|pc|laptop|machine|desktop|workstation|windows|system)\b", re.I)


# "what time should i go to bed" is a question, not an order to stand down.
_SLEEP_QUESTION = re.compile(
    r"^\s*(?:what|when|how|why|where|which|should|do|does|did|can|could|is|are|tell me|give me)\b", re.I)


_BREAK_WORDS = {"one": 1, "two": 2, "three": 3, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20}
_BREAK = re.compile(
    r"\b(?:take|give me|i need|grab|have)\s+(?:a\s+)?(one|two|three|five|ten|fifteen|twenty|\d{1,2})"
    r"(?:\s*-?\s*min(?:ute)?s?)?(?:\s+(?:minute\s+)?break)?\b", re.I)


def break_minutes(t: str) -> int:
    """'take five' -> 5, 'give me ten minutes' -> 10, 'take a break' -> 0.

    E.V.'s "take five" (Spider-Man: Brand New Day, 2026-12-03): standby with
    a clock on it, then a quiet check-in. 0 means an ordinary standby."""
    m = _BREAK.search(t or "")
    if not m:
        return 0
    w = m.group(1).lower()
    n = int(w) if w.isdigit() else _BREAK_WORDS.get(w, 0)
    return n if 1 <= n <= 60 else 0


def slots_sleep(t: str) -> dict | None:
    """'go to sleep' is him; 'put the COMPUTER to sleep' is the machine (power_action),
    and 'how many hours should I sleep' is a question about sleep, not a dismissal.
    'wake up' embeds NEAR the sleep seeds (same topic) — without the guard he answers
    a wake request by going back to sleep."""
    if _PC_NOT_JARVIS.search(t):
        return None
    # "give me five minutes" starts with "give me", which reads as a question
    # below - but a number of minutes is a break, not a question (E.V. audit).
    early = break_minutes(t)
    if early and not re.search(r"\bin\s+(?:a|an|one|\d+)\s*(?:hours?|minutes?|min)\b", t):
        return {"minutes": early}
    if _SLEEP_QUESTION.search(t):
        return None
    if re.search(r"\bwake\b|\bget up\b|\bcome back\b|\bi'?m back\b|\bmorning\b", t):
        return None
    # "minimize everything" is about the WINDOWS; "be quieter" is about volume;
    # "go to sleep in an hour" is a timer we don't have — all better honest than wrong
    if re.search(r"\b(?:minimize|close|hide)\b.*\b(?:everything|all)\b", t):
        return None
    if re.search(r"\bquieter\b|\bquiet(?:er)?\s+down\b|\blower your voice\b", t):
        return None
    if re.search(r"\bin\s+(?:a|an|one|\d+)\s*(?:hours?|minutes?|min)\b", t):
        return None
    mins = break_minutes(t)
    return {"minutes": mins} if mins else {}


def say_sleep(slots: dict, res: dict) -> str:
    if "error" in res:
        return "I couldn't step aside."
    mins = int((slots or {}).get("minutes") or 0)
    if mins:
        import datetime as _dt
        back = (_dt.datetime.now() + _dt.timedelta(minutes=mins)).strftime("%I:%M").lstrip("0")
        word = {1: "one", 2: "two", 3: "three", 5: "five", 10: "ten", 15: "fifteen", 20: "twenty"}.get(mins, str(mins))
        return f"Taking {word}, sir. I'll check in at {back}."
    return "Standing by."


def say_lock(_: dict, res: dict) -> str:
    return "Locking." if "error" not in res else "I couldn't lock the computer."


def say_media(slots: dict, res: dict) -> str:
    return {"play_pause": "Done.", "next": "Skipping.", "previous": "Going back.",
            "stop": "Stopped."}.get(slots.get("action", ""), "Done.") if "error" not in res else "I couldn't control playback."


def slots_media_stop(t: str) -> dict | None:
    """'turn that off' is the playing video or music - never the PC, the
    camera, the microphone, a light or the scanner, which have their own words."""
    if re.search(r"\b(?:computer|pc|screen|monitor|camera|webcam|mic|microphone|lights?|scanner|alarm|"
                 r"reminder|notifications?|wifi|bluetooth)\b", t or "", re.I):
        return None
    return {}


def say_media_stop(_: dict, res: dict) -> str:
    if "error" in res:
        return str(res["error"])
    if res.get("nothing"):
        return "Nothing's playing, sir."
    if res.get("still"):
        return f"I pressed stop, but {res.get('what') or 'it'} is still playing, sir."
    return "Video's off." if res.get("video") else "Turned off."


def say_clipboard(_: dict, res: dict) -> str:
    # UNREACHABLE IS NOT EMPTY. A locked screen made OpenClipboard fail, and
    # this said "Your clipboard is empty." over the error - a confident answer
    # to a question it could not read. The tool now says which it was.
    if "error" in res:
        return "I can't reach the clipboard; the screen may be locked."
    text = str(res.get("text") or "").strip()
    if not text:
        if res.get("note"):
            return "Your clipboard holds something that isn't text."
        return "Your clipboard is empty."
    return "Your clipboard has: " + (text[:200] + ("..." if len(text) > 200 else ""))


# "THIS" IS THE CLIPBOARD (or the Word selection). A sentence that names
# something else - "fix this bug", "summarise this article", "translate my
# essay" - is not the clipboard, and the model should have it instead.
_THIS = re.compile(r"\b(?:this|that|it|what i (?:just )?copied|my clipboard|the clipboard)\b")
_THIS_IS_SOMETHING_ELSE = re.compile(
    r"\b(?:this|that)\s+(?:bug|error|code|function|file|article|page|site|website|"
    r"document|essay|email|message|chat|paragraph|section|sentence|word|line|"
    r"image|picture|video|screen|window|model|render|part|project|problem|issue)\b")


def slots_this(t: str) -> dict | None:
    if not _THIS.search(t) or _THIS_IS_SOMETHING_ELSE.search(t):
        return None
    return {}


_STYLE = re.compile(
    r"\b(?:to be|to sound|so (?:it|that it)(?:'s| is| sounds)|sound|more|less)\s+"
    r"(?P<style>[a-z][a-z -]{2,40}?)\s*[.!?]*$")
_STYLE_WORD = re.compile(
    r"\b(?P<style>formal|informal|casual|friendlier|friendly|polite|professional|"
    r"shorter|longer|simpler|clearer|concise|warmer|firmer|softer|plainer|"
    r"less angry|more polite|more formal|more casual|more professional)\b")


def slots_rewrite(t: str) -> dict | None:
    if slots_this(t) is None:
        return None
    m = _STYLE.search(t) or _STYLE_WORD.search(t)
    style = (m.group("style").strip() if m else "")
    for verb in ("simplify", "simplifies"):
        if verb in t and not style:
            style = "simpler"
    if "shorter" in t and not style:
        style = "shorter"
    return {"style": style} if style else {}


_LANGUAGE = re.compile(
    r"\b(?:into|to|in)\s+(?P<lang>[a-z]+(?:\s+(?:chinese|creole))?)\s*[.!?]*$")
_NOT_A_LANGUAGE = {"me", "it", "this", "that", "words", "english words", "plain",
                   "text", "speech", "the", "a", "an"}


def slots_translate(t: str) -> dict | None:
    if slots_this(t) is None:
        return None
    m = _LANGUAGE.search(t)
    if not m:
        return {}                      # the tool asks which language
    lang = m.group("lang").strip()
    if lang in _NOT_A_LANGUAGE:
        return {}
    return {"language": lang}


def slots_screenshot(t: str) -> dict | None:
    # "screenshot with the grid" is the REMOTE click-grid capture, a different tool
    if re.search(r"\bgrid\b", t):
        return None
    out: dict = {}
    m = re.search(r"\b(?:to|in|on|into)\s+(?:my\s+|the\s+)?(desktop|documents?|downloads?|pictures?)\b", t)
    if m:
        out["destination"] = m.group(1)
    m = re.search(r"\b(?:as|named?|called?)\s+['\"]?([a-z0-9 _-]{1,40}?)['\"]?[.!?]*$", t)
    if m:
        out["filename"] = m.group(1).strip()
    return out  # empty dict = defaults


_QUERY_LEAD = re.compile(
    r"^(?:hey\s+)?(?:jarvis[,.]?\s+)?(?:can you\s+|could you\s+|please\s+|would you\s+)?"
    r"(?:search(?:\s+the\s+web|\s+online|\s+google)?\s+for|search(?:\s+the\s+web)?|look\s+up|google|"
    r"find(?:\s+me)?(?:\s+online)?|web\s+search(?:\s+for)?|research)\s+", re.I)


# "another design", "a similar one", "a different version" — a demonstrative
# with nothing to look up. Anything naming a subject ("another design for a
# bracket") is a real search and is left alone.
_NO_SUBJECT_FIND = re.compile(
    r"(?:me\s+)?(?:a\s+|an\s+|the\s+)?"
    r"(?:another|similar|different|other|new)\s+"
    r"(?:design|version|one|take|option|idea|reference|picture|image)s?"
    r"(?:\s+(?:of|for)\s+(?:that|it|this|the\s+same))?", re.I)


# An explicit request for a printable MODEL rather than for reading material.
# "stl" and "printable" are the words that separate the two; "3d model of X" on
# its own is ambiguous enough that it stays a search unless one of those is
# present or the verb was "download".
_WANTS_A_MODEL = re.compile(
    r"\bstl\b|\bprintable\b|\b3d\s*(?:model|print|file)s?\b", re.I)


def slots_search(t: str) -> dict | None:
    # "FIND ME X ON AMAZON" IS NOT A WEB SEARCH (his rule, 2026-09-22): naming
    # the site is the instruction to open it. Step aside; site_browse is next.
    if slots_site_find(t) is not None:
        return None
    q = _QUERY_LEAD.sub("", t.strip(), count=1).strip(" .?!")
    q = re.sub(r"\b(please|for me)\b", "", q).strip(" .?!")
    if _FOLDER_ONLY.match(q):
        return None   # "search my documents" means the user's files, not the web
    # "FIND ANOTHER DESIGN" IS NOT A WEB SEARCH. `_CANON` rewrites "find X" into
    # the search form, so this arrived here at 1.00 and he got a web search for
    # the words "another design". There is no subject in it — it is about the
    # thing already on the stage — so this steps aside and the next-best skill
    # (holo_again, which re-renders from a different reference) gets its turn.
    if _NO_SUBJECT_FIND.fullmatch(q):
        return None
    # "FIND ME A 3D MODEL OF X" IS NOT A WEB SEARCH EITHER. `_CANON` turns every
    # "find X" into the search form, so this arrived here at 1.00 and he would
    # have got a page of links instead of a model on the stage. Stepping aside
    # hands it to model_find, which follows it all the way to a file.
    if _WANTS_A_MODEL.search(q):
        return None
    return {"query": q} if len(q) >= 3 and q != t.strip() else None


# "in my browser" / "in brave" — the ONLY thing that sends a picture or a search
# out of the HUD. His rule: the app is meant to be an OS, so what he asks to see
# is shown INSIDE it unless he says otherwise.
_IN_BROWSER = re.compile(
    r"\bin\s+(?:my\s+|the\s+)?(?:browser|brave|chrome|firefox|edge)\b"
    r"|\bon\s+(?:my\s+)?(?:browser|brave)\b", re.I)
_MEDIA_WORD = re.compile(r"\b(?:picture|photo|image|pic|shot|wallpaper)s?\b", re.I)


def slots_browser_search(t: str) -> dict | None:
    """Only fires when he NAMED the browser. Everything else stays in the HUD."""
    if not _IN_BROWSER.search(t):
        return None
    stripped = _IN_BROWSER.sub(" ", t).strip(" .?!,")
    if len(stripped) < 3:
        return None
    return {"query": stripped,
            "kind": "images" if _MEDIA_WORD.search(t) else "web"}


def say_browser_search(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"I couldn't open that, sir — {res['error']}."
    return f"Opening {res.get('searched', 'it')} in your browser, sir."


def slots_images(t: str) -> dict | None:
    """Shares the tools' cleaner so "show me iron man" and "show me 5 images of
    spiderman" both become keywords (+count). Only fires when something was
    actually command phrasing — a kNN misroute of plain prose stays None."""
    from tools.query_clean import clean_image_query
    # "pictures FROM my trip" are the user's own photos, not a web search
    if re.search(r"\bfrom\s+(?:my|our|the)\b", t):
        return None
    # A 3D IMAGE IS NOT AN IMAGE SEARCH. "Create me a three D image of
    # Spider-Man's spider emblem" scored 0.84 for THIS skill — "image of X"
    # looks exactly like a picture search and the "3d" is one small word — and
    # then `clean_image_query` left the sentence unchanged, so it returned None
    # and the whole thing fell to the model, which said "Sure." and did nothing.
    #
    # Stepping aside explicitly is better than losing on score: the router gives
    # the next-best skill a turn when an extractor refuses, and the next-best
    # here is holo_make, which is what he meant.
    if re.search(r"\b(?:3d|3\s*d|three\s*d|hologram|holographic)\b", t) and \
       re.search(r"\b(?:make|create|build|generate|design|model|print|turn)\b", t):
        return None
    # "...in my browser" is the one case that leaves the HUD. Step aside so it
    # reaches browser_search; without the guard this skill takes it at 1.00 and
    # renders into the media panel he explicitly asked to bypass.
    if _IN_BROWSER.search(t):
        return None
    q, count = clean_image_query(t.strip())
    if not q or q == t.strip().strip(" .?!"):
        return None
    out: dict = {"query": q}
    if count:
        out["count"] = count
    return out


# "every night at 9" is a STANDING reminder, not one Sunday evening. Without
# this it was set once, for the next 9 pm, and the confirmation said "Sunday" —
# so the only way to get a daily reminder was to notice and argue about it.
_RECURRING = (
    (re.compile(r"\bevery\s+(?:week)?day\b|\bevery\s+(?:night|evening|morning|"
                r"afternoon)\b|\b(?:daily|each\s+day|each\s+night|every\s+single\s+day)\b"
                r"|\bevery\s+day\b", re.I), "daily"),
    (re.compile(r"\bevery\s+week\b|\bweekly\b|\bevery\s+(?:monday|tuesday|wednesday|"
                r"thursday|friday|saturday|sunday)\b", re.I), "weekly"),
    (re.compile(r"\bevery\s+weekday\b|\bon\s+weekdays\b|\bweekdays\b|"
                r"\bmonday\s+(?:to|through)\s+friday\b", re.I), "weekdays"),
)


def _recurrence_in(t: str) -> str:
    # weekdays is checked last because "every weekday" also matches the daily
    # pattern's "every day"; the most specific reading should win
    found = "none"
    for pat, name in _RECURRING:
        if pat.search(t):
            found = name
    return found


_TIMER = re.compile(
    r"\b(?:set|start|put on|give me)\s+(?:a\s+|an\s+)?(?:\w+\s+)?timer\s+(?:for\s+)?"
    r"(\d{1,3}|[a-z]+(?:[ -][a-z]+)?)\s+(second|sec|minute|min|hour|hr)s?\b", re.I)
_ALARM = re.compile(r"\b(?:set\s+(?:an?\s+|my\s+)?alarm|wake me(?: up)?)\b", re.I)


def slots_reminder_any(t: str) -> dict | None:
    """Reminders, and the two things that are reminders by another name: a
    timer ("set a timer for ten minutes") and an alarm ("wake me up at six
    thirty"). Both went to the model before 2026-09-17, which has no clock."""
    s = t or ""
    m = _TIMER.search(s)
    if m:
        n = _number(m.group(1))
        if n is None:
            return None
        unit = m.group(2).lower()
        mins = n * 60 if unit.startswith(("hour", "hr")) else (max(1, round(n / 60)) if unit.startswith("sec") else n)
        return {"minutes_from_now": int(mins), "text": "your timer is up"}
    out = slots_reminder(s)
    if _ALARM.search(s):
        if out is None:
            out = slots_reminder(s + " to wake up")
        if out is not None and not str(out.get("text") or "").strip():
            out["text"] = "wake up"
    return out


def slots_reminder(t: str) -> dict | None:
    out: dict = {}
    m = re.search(r"\bin\s+(\d{1,3}|[a-z]+)\s+(minute|minutes|min|mins|hour|hours|hr)\b", t)
    if m:
        n = _number(m.group(1))
        if n is None:
            return None
        out["minutes_from_now"] = n * (60 if m.group(2).startswith(("hour", "hr")) else 1)
    else:
        # DIGITS OR WORDS. A Telegram voice note arrives transcribed as
        # "every day for seven PM" and the digit-only pattern matched
        # nothing, so this skill stepped aside and the LIST skill answered
        # "set a reminder..." with the reminders he already had (2026-09-07
        # 06:13). Whisper writes small numbers as words often enough.
        m = re.search(r"\b(?:at|for|by)\s+(\d{1,2}|[a-z]+)(?::(\d{2})|\s+(fifteen|thirty|forty[ -]five))?"
                      r"\s*(am|pm|a\.m\.|p\.m\.|o'?clock)?\b", t, re.I)
        if not m or (not m.group(1).isdigit() and _number(m.group(1)) is None):
            return None
        h = int(m.group(1)) if m.group(1).isdigit() else int(_number(m.group(1)) or 0)
        if not 0 <= h <= 24:
            return None
        mi = int(m.group(2) or 0)
        if m.group(3):
            mi = {"fifteen": 15, "thirty": 30}.get(m.group(3), 45)
        ap = (m.group(4) or "").replace(".", "").lower()
        if ap == "oclock":
            ap = ""
        evening = bool(re.search(r"\b(tonight|this evening|this afternoon)\b", t))
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
        elif not ap and evening and 1 <= h <= 11:
            h += 12                       # "at 9 tonight" -> 21:00
        out["at_time"] = f"{h:02d}:{mi:02d}"
        if re.search(r"\btomorrow\b", t):
            out["date"] = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        else:
            # "every Monday at 9" has to START on a Monday, or the weekly
            # repeat lands on whatever day it happened to be set — it read
            # back "every Sunday" for a reminder asked for on Mondays.
            days = ("monday", "tuesday", "wednesday", "thursday",
                    "friday", "saturday", "sunday")
            named = next((i for i, d in enumerate(days)
                          if re.search(r"\b" + d + r"s?\b", t, re.I)), None)
            if named is not None:
                today = dt.date.today()
                ahead = (named - today.weekday()) % 7
                if ahead == 0 and (h, mi) <= (dt.datetime.now().hour,
                                              dt.datetime.now().minute):
                    ahead = 7                      # today's has already gone
                out["date"] = (today + dt.timedelta(days=ahead)).isoformat()
    m = re.search(r"\b(?:to|that)\s+(.+?)(?:\s+(?:in|at|for|by)\s+\d\S*.*)?[.!?]*$", t)
    text = m.group(1).strip() if m else ""
    text = re.sub(r"^(?:remind me to|remind me|to)\s+", "", text).strip()
    # "to make sure I take my supplements" is a reminder to take them
    text = re.sub(r"^(?:make sure|be sure|ensure|see)\s+(?:that\s+)?(?:i|you)\s+", "", text,
                  flags=re.I).strip()
    # "every night" belongs to the schedule, not to the thing being remembered
    text = re.sub(r"\b(?:every|each)\s+(?:single\s+)?"
                  r"(?:day|night|evening|morning|afternoon|week|weekday)\b\s*", "",
                  text, flags=re.I).strip(" ,")
    # politeness is addressed to him, not part of what he is holding on to
    text = re.sub(r"\s*\b(?:please|thanks|thank you)\b\s*$", "", text, flags=re.I).strip(" ,")
    if not text:
        return None
    out["text"] = text
    rec = _recurrence_in(t)
    if rec != "none":
        out["recurrence"] = rec
    return out


_SET_REQUEST = re.compile(
    r"\b(?:set|create|add|make|schedule|put)\b[\w\s]{0,12}?\breminder\b|\bremind me\b", re.I)


def slots_reminders(t: str) -> dict | None:
    """LISTING steps aside from an order to SET one. "Set a reminder every
    day for seven PM to make sure I take my supplements" was answered with
    the reminders he already had (2026-09-07 06:13): the set skill could
    not read "seven" and stepped aside, and this one, with no guard, took
    the sentence. An instruction is never a question about the list."""
    if _SET_REQUEST.search(t or "") and re.search(r"\b(?:to|that)\b", t or ""):
        return None
    return {}


def slots_remember(t: str) -> dict | None:
    # "Remember my face" is enrollment, not a fact. _CANON folds every
    # "remember ..." onto this skill's canonical form, so the refusal has to
    # live here: return None and the router hands the turn to the next-best
    # skill (face_learn). Without this, "remember my face" stored the two words
    # "my face" as a memory and he was never enrolled.
    if re.search(r"\b(?:my face|what i look like|my appearance)\b", t, re.I):
        return None
    m = re.search(r"\bremember\s+(?:that\s+)?(.+?)[.!?]*$", t)
    return {"content": m.group(1).strip()} if m and len(m.group(1)) > 3 else None


# ---------- speak templates ----------

_CITY_TZ = {
    "tokyo": "Asia/Tokyo", "japan": "Asia/Tokyo", "london": "Europe/London", "england": "Europe/London",
    "uk": "Europe/London", "paris": "Europe/Paris", "france": "Europe/Paris", "berlin": "Europe/Berlin",
    "germany": "Europe/Berlin", "rome": "Europe/Rome", "italy": "Europe/Rome", "madrid": "Europe/Madrid",
    "spain": "Europe/Madrid", "amsterdam": "Europe/Amsterdam", "dublin": "Europe/Dublin", "ireland": "Europe/Dublin",
    "moscow": "Europe/Moscow", "dubai": "Asia/Dubai", "india": "Asia/Kolkata", "mumbai": "Asia/Kolkata",
    "delhi": "Asia/Kolkata", "beijing": "Asia/Shanghai", "shanghai": "Asia/Shanghai", "china": "Asia/Shanghai",
    "hong kong": "Asia/Hong_Kong", "singapore": "Asia/Singapore", "seoul": "Asia/Seoul", "korea": "Asia/Seoul",
    "sydney": "Australia/Sydney", "melbourne": "Australia/Melbourne", "australia": "Australia/Sydney",
    "auckland": "Pacific/Auckland", "new zealand": "Pacific/Auckland", "hawaii": "Pacific/Honolulu",
    "honolulu": "Pacific/Honolulu", "alaska": "America/Anchorage", "los angeles": "America/Los_Angeles",
    "la": "America/Los_Angeles", "california": "America/Los_Angeles", "san francisco": "America/Los_Angeles",
    "seattle": "America/Los_Angeles", "las vegas": "America/Los_Angeles", "denver": "America/Denver",
    "colorado": "America/Denver", "phoenix": "America/Phoenix", "arizona": "America/Phoenix",
    "chicago": "America/Chicago", "texas": "America/Chicago", "dallas": "America/Chicago", "houston": "America/Chicago",
    "new york": "America/New_York", "boston": "America/New_York", "miami": "America/New_York",
    "florida": "America/New_York", "washington": "America/New_York", "toronto": "America/Toronto",
    "vancouver": "America/Vancouver", "mexico city": "America/Mexico_City", "mexico": "America/Mexico_City",
    "sao paulo": "America/Sao_Paulo", "brazil": "America/Sao_Paulo", "buenos aires": "America/Argentina/Buenos_Aires",
    "lima": "America/Lima", "santiago": "America/Santiago", "cairo": "Africa/Cairo", "egypt": "Africa/Cairo",
    "johannesburg": "Africa/Johannesburg", "south africa": "Africa/Johannesburg", "lagos": "Africa/Lagos",
    "istanbul": "Europe/Istanbul", "turkey": "Europe/Istanbul", "tel aviv": "Asia/Jerusalem", "israel": "Asia/Jerusalem",
    "bangkok": "Asia/Bangkok", "thailand": "Asia/Bangkok", "manila": "Asia/Manila", "philippines": "Asia/Manila",
    "jakarta": "Asia/Jakarta", "lisbon": "Europe/Lisbon", "portugal": "Europe/Lisbon", "stockholm": "Europe/Stockholm",
    "sweden": "Europe/Stockholm", "zurich": "Europe/Zurich", "switzerland": "Europe/Zurich", "athens": "Europe/Athens",
    "greece": "Europe/Athens", "utc": "UTC", "gmt": "UTC",
}
_TIME_IN = re.compile(r"\b(?:time|clock)\b.*?\b(?:in|at|for)\s+(?:the\s+)?([a-z][a-z .]{1,24}?)(?:\s+(?:right now|now|today|currently))?\s*[?.!]*$", re.I)


def slots_time_in(t: str) -> dict | None:
    m = _TIME_IN.search(t or "")
    if not m:
        return None
    place = re.sub(r"\s+", " ", m.group(1).strip(" .").lower())
    return {"place": place, "tz": _CITY_TZ[place]} if place in _CITY_TZ else None


def say_time_in(slots: dict, _res: dict) -> str:
    from zoneinfo import ZoneInfo
    there = dt.datetime.now(ZoneInfo(slots["tz"]))
    here = dt.datetime.now().astimezone()
    h = there.hour % 12 or 12
    clock = f"{h}:{there.minute:02d} {'AM' if there.hour < 12 else 'PM'}"
    day = ""
    if there.date() > here.date():
        day = " tomorrow"
    elif there.date() < here.date():
        day = " yesterday"
    return f"It's {clock}{day} in {slots['place'].title()}."


def say_emergencies(_s: dict, res: dict) -> str:
    if res.get("error"):
        return str(res["error"])
    items = res.get("emergencies") or []
    if not items:
        return "Nothing near you right now, sir."
    if len(items) == 1:
        return f"One thing, sir: {items[0]['text']}"
    return f"{len(items)} things, sir. " + " ".join(i["text"] for i in items[:3])


# THE SCANNER DESK (scanner_desk.py, 2026-11-07): his police scanner. The
# desk composes every answer itself; these only pick the question and the town.
_SCANNER_TOWN = re.compile(
    r"\b(?:in|around|near|over in|out in|about|from|for)\s+(?:the\s+)?(?:town of\s+|city of\s+)?"
    r"([a-z][a-z .'-]{2,40}?)"
    r"(?:\s+(?:right now|today|tonight|this morning|this afternoon|this evening|now|lately|"
    r"on the scanner|on the radio))*\s*[?.!]*$")


def slots_scanner_town(t: str) -> dict | None:
    """"what's happening in Natick" -> {'town': 'Natick'}. Only a Massachusetts
    town (geo) counts: "what's happening in the world" is the news, and steps
    aside for it."""
    m = _SCANNER_TOWN.search((t or "").lower())
    if not m:
        return None
    words = m.group(1).strip(" .'-").split()
    if not words:
        return None
    import geo
    for cand in (" ".join(words), " ".join(words[:2]), words[0]):
        town = geo.town(cand)
        if town:
            return {"town": town.name}
    return None


def say_scanner(_s: dict, res: dict) -> str:
    if res.get("error"):
        return str(res["error"])
    return res.get("spoken") or "I couldn't read the scanner just now, sir."


_NOTE = re.compile(
    r"^\s*(?:please\s+)?(?:take|make|jot|write)\s+(?:a\s+|this\s+|that\s+)?(?:quick\s+)?(?:note|down)"
    r"(?:\s+to self)?(?:\s+(?:called|named|titled)\s+(?P<name>[^:,]{2,60}?)(?=\s*[:,-]))?\s*(?:[:,-]|\bthat\b|\bsaying\b)?\s*(?P<body>.*)$"
    r"|^\s*note to self\s*[:,-]?\s*(?P<body2>.*)$", re.I)


def slots_note_take(t: str) -> dict | None:
    """A note is a FILE. "Take a note called X: ..." was answered "Note saved"
    after remember_fact ran and nothing was written (2026-09-17)."""
    m = _NOTE.match(t or "")
    if not m:
        return None
    body = (m.group("body") or m.group("body2") or "").strip(" .")
    if len(body) < 3:
        return None                  # "take a note" alone: let him be asked what it says
    name = (m.group("name") or "").strip() or ("Note " + dt.date.today().isoformat())
    return {"name": name, "content": body[0].upper() + body[1:]}


def say_note_take(slots: dict, res: dict) -> str:
    if res.get("error"):
        return str(res["error"])
    return str(res.get("spoken") or f"Noted in {slots.get('name')}, sir.")


_DOC_READ = re.compile(
    r"\b(?:read(?: me)?|open and read|what does)\s+(?:me\s+)?(?:the\s+|my\s+)?"
    r"(?:word\s+)?(?:document|doc|docx|file|note|essay|spreadsheet|sheet|pdf|paper)\s+"
    r"(?:called|named|titled)\s+(?P<name>.+?)(?:\s+say)?\s*[?.!]*$", re.I)


def slots_doc_read(t: str) -> dict | None:
    m = _DOC_READ.search(t or "")
    return {"path": m.group("name").strip(" '\"")} if m else None


def say_doc_read(slots: dict, res: dict) -> str:
    """'Read me' means read it, not find it (2026-09-17: 'Found it: outline.docx')."""
    if res.get("error"):
        return str(res["error"])
    text = str(res.get("text") or "").strip()
    if not text:
        return f"{slots.get('path')} is empty, sir."
    words = text.split()
    if len(words) > 220:
        return " ".join(words[:220]) + "... and it goes on, sir - that's the first part."
    return text


_CANNOT = (
    ("call", re.compile(r"\b(?:call|ring|dial|facetime|video call|phone)\b(?!\s+number)", re.I)),
    ("message", re.compile(r"\b(?:text|message|sms|dm|tell|notify|ping)\s+(?:my\s+|your\s+|the\s+)?"
                            r"(?:mom|dad|mother|father|mum|parents|brother|sister|wife|husband|girlfriend|boyfriend|"
                            r"friend|professor|teacher|boss|doctor|dentist|everyone|someone|somebody|them|him|her|[a-z]+)\b", re.I)),
    ("email", re.compile(r"\b(?:e-?mail|send (?:an? )?(?:e-?mail|message) to)\b", re.I)),
    ("order", re.compile(r"\b(?:order|buy|purchase|get me)\b.*\b(?:pizza|food|dinner|lunch|coffee|groceries|delivery|mouse|keyboard|"
                          r"headphones|charger|book|tickets|new)\b", re.I)),
    ("home", re.compile(r"\b(?:lights?|lamp|thermostat|heat|ac|air conditioning|front door|garage door|blinds|tv)\b", re.I)),
)
_PLACE_PAIR = [
    re.compile(r"^(?:jarvis[,\s]+)?how far(?: away)? (?:is|are) (?P<a>[^?]+?) (?:from|to) (?P<b>[^?]+?)[?.!]*$", re.I),
    re.compile(r"^(?:jarvis[,\s]+)?how far (?:apart )?(?:is it |are )?(?:between |from )(?P<a>[^?]+?) (?:and|to) (?P<b>[^?]+?)[?.!]*$", re.I),
    re.compile(r"^(?:jarvis[,\s]+)?how far apart are (?P<a>[^?]+?) and (?P<b>[^?]+?)[?.!]*$", re.I),
    re.compile(r"^(?:jarvis[,\s]+)?(?:what(?:'s| is) the )?(?:straight[- ]line )?distance (?:between|from) (?P<a>[^?]+?) (?:and|to) (?P<b>[^?]+?)[?.!]*$", re.I),
    re.compile(r"^(?:jarvis[,\s]+)?how many (?:miles|kilomet(?:er|re)s|km) (?:is it |are there )?(?:between |from )(?P<a>[^?]+?) (?:and|to) (?P<b>[^?]+?)[?.!]*$", re.I),
]
_NOT_A_PLACE = re.compile(r"^(?:me|here|home|my (?:house|place|home)|they|them|it|those|these|each other|there)$", re.I)


def slots_distance_between(t: str) -> dict | None:
    """'how far is boston from new york' -> two places. Pronouns ('they') and
    'from here' are left to the model and distance_to; digits mean a unit
    conversion, not geography."""
    s = (t or "").strip()
    if re.search(r"\d", s):
        return None
    for rx in _PLACE_PAIR:
        m = rx.match(s)
        if not m:
            continue
        a, b = m.group("a").strip(" ,"), m.group("b").strip(" ,")
        if _NOT_A_PLACE.match(a) or _NOT_A_PLACE.match(b):
            return None
        if len(a) > 40 or len(b) > 40:
            return None
        return {"place_a": a, "place_b": b}
    return None


def say_distance_between(slots: dict, res: dict) -> str:
    if "error" in res:
        return res["error"]
    return (f"About {res['miles']:,} miles from {res['from']} to {res['to']}, "
            f"or {res['km']:,} kilometres, as the crow flies.")


_STOCKISH = re.compile(r"\b(?:stock|stocks|shares?|ticker|public(?:ly)?|ipo|listed|traded|trading|invest(?:ing)?|"
                       r"buy|price|quote|market|released|go(?:ing|ne)? public|float)\b", re.I)


def slots_private_stock(t: str) -> dict | None:
    """'has openai stock been released' -> {'name': 'OpenAI'}; anything about a
    LISTED company (or no company) falls through to the quote skill / model."""
    from tools.market_tools import PRIVATE
    s = (t or "").lower()
    if not _STOCKISH.search(s):
        return None
    for key in sorted(PRIVATE, key=len, reverse=True):
        if re.search(r"(?<![a-z])" + re.escape(key) + r"(?:'s)?(?![a-z])", s):
            return {"name": PRIVATE[key]}
    return None


def say_private_stock(slots: dict, _res: dict) -> str:
    from tools.market_tools import not_listed_line
    return not_listed_line(slots.get("name", "That company"))


def say_diagnostics(_slots: dict, res: dict) -> str:
    if res.get("error"):
        return str(res["error"])
    return str(res.get("said") or "I couldn't run the checks, sir.")


def say_self_assess(_slots: dict, _res: dict) -> str:
    """His own numbers (self_report), then what is waiting on Nicholas."""
    try:
        import self_report
        r = self_report.numbers(24 * 7)
    except Exception:
        r = {}
    bits = []
    if r.get("turns"):
        bits.append("This week we've spoken " + ("once" if r['turns'] == 1 else f"{r['turns']} times"))
        if r.get("reflex_first_ms") is not None:
            bits.append(f"my first word came in {self_report._tenths(r['reflex_first_ms'])} on reflexes")
        if r.get("model_first_ms") is not None:
            bits.append(f"and {self_report._tenths(r['model_first_ms'])} when I had to think")
    else:
        bits.append("We haven't spoken much this week, so my numbers are thin")
    lead = ", ".join(bits) + "."
    if r.get("corrections"):
        lead += f" You corrected me {r['corrections']} time{'s' if r['corrections'] != 1 else ''} and I kept the lessons."
    gaps = []
    try:
        import volatile
        if not volatile.get("phone:calendar"):
            gaps.append("your calendar, which needs the iCloud sign-in")
        if not volatile.get("phone:status"):
            gaps.append("your phone's battery and whereabouts, which need the status shortcut")
    except Exception:
        pass
    try:
        from tools import health as _health
        if hasattr(_health, "latest") and not _health.latest():
            gaps.append("your health data, which needs the Health shortcut")
    except Exception:
        pass
    tail = (" The biggest improvements are waiting on you: " + "; ".join(gaps) + ".") if gaps else ""
    tail += " Beyond that, a real graphics card would make every answer several times faster, sir."
    return lead + tail


def say_phone_status(_slots: dict, _res: dict) -> str:
    from tools import phone as _phone
    st = _phone.status()
    if not st or not isinstance(st.get("battery"), int):
        return "I haven't heard from your phone lately, sir. The status shortcut sends it."
    line = f"Your phone is at {st['battery']} percent"
    line += ", charging" if st.get("charging") else ", not charging"
    if st.get("place"):
        line += f"; last I heard, {st['place']}"
    age = st.get("age_minutes") or 0
    if age >= 10:
        line += f" - that was {int(age)} minutes ago"
    return line + "."


_CANNOT_SAID = {
    "call": "I can't place calls, sir. I can send a note to your own phone, or set a reminder to call.",
    "message": "I can only message you, sir - not anyone else. I can put it on your phone as a note to send on.",
    "email": "I can't send email, sir. Give me the address and I'll open a draft for you to send.",
    "order": "I can't buy or order anything, sir. I can find it and open the page.",
    "home": "I don't control anything in the house, sir - the lights, the heat and the doors aren't wired to me.",
}


def slots_cannot(t: str) -> dict | None:
    s = t or ""
    # "send that to my phone", "text me the summary": his own phone is not this
    if re.search(r"\b(?:to my phone|to me|me the|me that|me this|text me|message me|send me)\b", s, re.I):
        return None
    if re.search(r"\b(?:email|e-mail)\b.*@", s):
        return None                      # a real address: the model may open a draft
    for kind, rx in _CANNOT:
        if rx.search(s):
            return {"kind": kind}
    return None


def say_cannot(slots: dict, _res: dict) -> str:
    return _CANNOT_SAID.get(slots.get("kind"), "I can't do that, sir.")


def say_time(_: dict, __: dict) -> str:
    return "It's " + dt.datetime.now().strftime("%I:%M %p").lstrip("0") + "."


_MEDIA_NOUN = r"(?:video|clip|trailer|gameplay|playthrough|song|track|movie|film|episode)s?"
# "a you tube video of ..." — the service word may sit before the noun, and the
# transcript may hyphenate or split it; _light() already folds "you tube".
_VIDEO_OF = re.compile(
    r"\b(?:find|get|pull up|bring up|search|look for|play|put on|show|watch)\b"
    r"(?:\s+me)?(?:\s+(?:a|an|some|the))?\s*"
    r"(?:youtube|netflix|spotify)?\s*" + _MEDIA_NOUN +
    r"\b(?:\s+(?:of|for|about|by|from|with))?\s*(.*)$", re.I)
_SERVICE_FOR = re.compile(
    r"\b(?:youtube|netflix|spotify)\b(?:\s+(?:for|search))?\s+(.+)$", re.I)


# WHERE HE NAMED. Turned into that site's own search, because "on Amazon" is an
# instruction about where to look and was being answered with a web search
# ABOUT Amazon. The pattern is the site's real search URL, so the page that
# comes back is the one he would have got himself.
_SITE_SEARCH = {
    "amazon":     "https://www.amazon.com/s?k={q}",
    "bestbuy":    "https://www.bestbuy.com/site/searchpage.jsp?st={q}",
    "walmart":    "https://www.walmart.com/search?q={q}",
    "target":     "https://www.target.com/s?searchTerm={q}",
    "microcenter": "https://www.microcenter.com/search/search_results.aspx?Ntt={q}",
    "reddit":     "https://www.reddit.com/search/?q={q}",
    "youtube":    "https://www.youtube.com/results?search_query={q}",
    "ebay":       "https://www.ebay.com/sch/i.html?_nkw={q}",
    "wikipedia":  "https://en.wikipedia.org/w/index.php?search={q}",
    "github":     "https://github.com/search?q={q}",
    "stackoverflow": "https://stackoverflow.com/search?q={q}",
    "newegg":     "https://www.newegg.com/p/pl?d={q}",
    "etsy":       "https://www.etsy.com/search?q={q}",
    "thingiverse": "https://www.thingiverse.com/search?q={q}",
    "printables": "https://www.printables.com/search/models?q={q}",
}
# Sites whose front page IS the answer when he names no subject: "look at
# reddit and tell me what's trending" wants r/all, not a search for "trending".
_SITE_FRONT = {
    "reddit":    "https://www.reddit.com/r/all/",
    "youtube":   "https://www.youtube.com/feed/trending",
    "amazon":    "https://www.amazon.com/gp/bestsellers",
    "github":    "https://github.com/trending",
}
_ON_SITE = re.compile(
    r"\b(?:on|from|at|in|over on|check|look at|browse|go to|search)\s+"
    r"(?:the\s+)?(" + "|".join(_SITE_SEARCH) + r")\b", re.I)
# What he wants, with the site words and the asking words taken out.
_SITE_STRIP = re.compile(
    r"\b(?:please|sir|can you|could you|would you|for me|i want|i need|"
    r"find me|find|show me|show|get me|get|look up|look for|look at|search|"
    r"browse|go to|check|tell me|tell|what'?s|whats|what|the best|best|top|"
    r"some|any|me|us|and|for|is|are|about|right now|now|"
    r"on|from|at|in|over|the|a|an)\b", re.I)

# What is HAPPENING there, rather than a thing to look for. "Tell me what's
# trending on reddit" is r/all; searching reddit for the word "trending" is
# a real search for the wrong thing.
_SITE_HAPPENING = re.compile(
    r"^(?:trending|popular|hot|new|happening|going on|news|headlines|"
    r"bestsellers?|best sellers?|top posts?)$", re.I)


_TWO_WORD_SITES = ((re.compile(r"\bbest\s+buy\b", re.I), "bestbuy"),
                   (re.compile(r"\bmicro\s+center\b", re.I), "microcenter"),
                   (re.compile(r"\bstack\s+overflow\b", re.I), "stackoverflow"),
                   (re.compile(r"\be-?bay\b", re.I), "ebay"))


def slots_site_find(t: str) -> dict | None:
    """{'site', 'query'} for find_on_site. 'Can you please find me a tower fan
    and heater on Amazon' -> amazon, 'tower fan heater'. None when no site."""
    s = t or ""
    for rx, key in _TWO_WORD_SITES:
        s = rx.sub(key, s)
    m = _ON_SITE.search(s)
    if not m:
        return None
    site = m.group(1).lower()
    rest = s.lower().replace(site, " ")
    rest = _SITE_STRIP.sub(" ", rest)
    rest = re.sub(r"[^a-z0-9 .+-]", " ", rest)
    subject = " ".join(w for w in rest.split() if len(w) > 1).strip()
    if len(subject) < 3 or _SITE_HAPPENING.match(subject):
        return {"site": site, "query": ""}
    return {"site": site, "query": subject}


def say_site_find(slots: dict, res: dict) -> str:
    """Spoken twice per turn: FIRST with an empty result (the announcement, before
    the page is read) and again with the result (the top of the list). The page
    read takes seconds; he should hear that it is up straight away."""
    if res and "error" in res:
        return res["error"]
    if not res:
        from tools.site_tools import pretty as _pretty
        site, q = _pretty(str(slots.get("site") or "")), (slots.get("query") or "").strip()
        return (f"{site}'s results for {q} are up in your browser, sir." if q
                else f"{site} is up in your browser, sir.")
    rows = res.get("results") or []
    if not rows:
        return ""
    said = []
    for r in rows[:3]:
        title = r.get("title", "")
        title = title[:70].rsplit(" ", 1)[0] if len(title) > 70 else title
        said.append(f"{title} at {r['price']} dollars" if r.get("price") else title)
    return "Top of the list: " + "; ".join(said) + "."


def slots_site_browse(t: str) -> dict | None:
    """Which site, and what to look for on it. None when no site is named."""
    m = _ON_SITE.search(t or "")
    if not m:
        return None
    site = m.group(1).lower()
    # Everything except the site name and the asking words is the subject.
    rest = (t or "").lower().replace(site, " ")
    rest = _SITE_STRIP.sub(" ", rest)
    rest = re.sub(r"[^a-z0-9 .+-]", " ", rest)
    subject = " ".join(w for w in rest.split() if len(w) > 1).strip()
    if len(subject) < 3 or _SITE_HAPPENING.match(subject):
        # No subject, or he asked what is HAPPENING there rather than for a
        # thing. "Look at reddit and tell me what's trending" is r/all.
        front = _SITE_FRONT.get(site)
        return {"url": front} if front else None
    import urllib.parse
    return {"url": _SITE_SEARCH[site].format(q=urllib.parse.quote(subject))}


def slots_video(t: str) -> dict | None:
    """What he wants to watch, and where.

    Steps aside (None) when there is no SUBJECT after the media noun: "play the
    video" and "pause the video" are media CONTROL, and stealing them would
    replace a pause button with a browser window.
    """
    service = "youtube"
    if re.search(r"\bspotify\b", t, re.I):
        service = "spotify"
    elif re.search(r"\bnetflix\b", t, re.I):
        service = "netflix"

    subject = ""
    m = _VIDEO_OF.search(t)
    if m:
        subject = (m.group(1) or "").strip(" .?!,")
    if not subject:                       # "search youtube for guitar lessons"
        m2 = _SERVICE_FOR.search(t)
        if m2:
            subject = (m2.group(1) or "").strip(" .?!,")
    if not subject:
        return None
    if re.fullmatch(_MEDIA_NOUN, subject.strip(), re.I):
        return None                       # "play the video" — a control, not a search
    # The SUBJECT, not his sentence. YouTube was searched for "someone playing
    # iron man ps3" because the words describing the kind of video were left in.
    from tools.query_clean import clean_video_query
    subject = clean_video_query(t)
    if len(subject) < 3 or re.fullmatch(_MEDIA_NOUN, subject, re.I):
        return None
    # PLAY MEANS PLAY, FIND MEANS SHOW ME THE SHELF. This is the only word that
    # separates the two and it was being dropped, so both arrived at play_media
    # identically and it could only ever open a search page. His words: "if I
    # say play something I expect him to actually play it for me too."
    play = bool(re.search(r"\b(?:play|put on|start|listen to|watch)\b", t, re.I))
    return {"query": subject, "service": service, "play": play}


def say_video(slots: dict, res: dict) -> str:
    if not res.get("error") and res.get("playing"):
        return f"Playing {res['playing']}, sir."
    if res.get("error"):
        return f"I couldn't open that, sir — {res['error']}."
    return f"Opening {res.get('searched', 'it')} in your browser, sir."


def say_who_am_i(_: dict, __: dict) -> str:
    """He asked JARVIS who he was and was told "user".

    Naming him in the system prompt fixed "who do you work for" but not this,
    because "who am i" never reaches the model at all: it matched the memory
    RECALL skill at cosine 1.000 and came back as a list of stored notes. The
    prompt cannot answer a question the router already answered.

    So this is a reflex, like the time. It is also instant, which is right —
    a man's own name should not cost a language-model round trip. The honorific
    is added centrally at his measured rate; it is not written in here.
    """
    return "You're Nicholas."


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september",
           "october", "november", "december")


def _holiday(name: str, today: "dt.date") -> "dt.date | None":
    y = today.year
    fixed = {"christmas": (12, 25), "christmas eve": (12, 24), "halloween": (10, 31), "new year": (1, 1),
             "new years": (1, 1), "new year's": (1, 1), "valentine's day": (2, 14), "valentines day": (2, 14),
             "the fourth of july": (7, 4), "july 4th": (7, 4), "independence day": (7, 4), "st patrick's day": (3, 17)}
    if name in fixed:
        m, d = fixed[name]
        when = dt.date(y, m, d)
        return when if when >= today else dt.date(y + 1, m, d)
    if name == "thanksgiving":
        def tg(year):
            first = dt.date(year, 11, 1)
            return first + dt.timedelta(days=(3 - first.weekday()) % 7 + 21)
        when = tg(y)
        return when if when >= today else tg(y + 1)
    return None


def slots_date(t: str) -> dict | None:
    """Today's date, or a date he can work out from it: next Friday, ten days
    from now, how long until Christmas. 'What's the date next Friday' came
    back a TUESDAY from the model (2026-09-17). Calendars are arithmetic."""
    low = (t or "").lower()
    today = dt.date.today()
    m = re.search(r"\b(next|this|coming)\s+(" + "|".join(_WEEKDAYS) + r")\b", low)
    if m:
        wd = _WEEKDAYS.index(m.group(2))
        ahead = (wd - today.weekday()) % 7 or 7
        if m.group(1) == "next" and ahead < 7:
            ahead += 7                     # "next Friday" on a Thursday is not tomorrow
        return {"kind": "date", "date": (today + dt.timedelta(days=ahead)).isoformat(), "label": f"{m.group(1)} {m.group(2)}"}
    if re.search(r"\btomorrow\b", low):
        return {"kind": "date", "date": (today + dt.timedelta(days=1)).isoformat(), "label": "tomorrow"}
    m = re.search(r"\b(?:in|from now|from today)\b.*?\b(\d{1,3}|[a-z]+)\s+(day|week)s?\b|\b(a|one)\s+(week|day)\s+from\s+(?:today|now)", low)
    if m:
        n = _number(m.group(1)) if m.group(1) else 1
        unit = m.group(2) or m.group(4)
        if n is not None:
            days = n * (7 if unit.startswith("week") else 1)
            return {"kind": "date", "date": (today + dt.timedelta(days=days)).isoformat(), "label": f"in {n} {unit}{'s' if n != 1 else ''}"}
    m = re.search(r"\b(?:how many days|how long|days)\b.*?\b(?:until|till|to|before|left until)\s+(.+?)\s*[?.!]*$", low)
    if m:
        target = m.group(1).strip()
        when = _holiday(target, today)
        if when is None:
            md = re.search(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2})(?:st|nd|rd|th)?\b|\b(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + "|".join(_MONTHS) + r")\b", target)
            if md:
                mon = _MONTHS.index(md.group(1) or md.group(4)) + 1
                day = int(md.group(2) or md.group(3))
                try:
                    when = dt.date(today.year, mon, day)
                    if when < today:
                        when = dt.date(today.year + 1, mon, day)
                except ValueError:
                    when = None
        if when is None:
            return None                    # a date he means and I cannot work out: the model's
        return {"kind": "until", "date": when.isoformat(), "label": target}
    return slots_clock(t)


def _spoken_date(d: "dt.date") -> str:
    suf = "th" if 11 <= d.day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(d.day % 10, "th")
    return f"{d.strftime('%A, %B')} {d.day}{suf}"


def say_date(slots: dict, __: dict) -> str:
    kind = (slots or {}).get("kind")
    if kind == "date":
        d = dt.date.fromisoformat(slots["date"])
        return f"{slots['label'].capitalize()} is {_spoken_date(d)}."
    if kind == "until":
        d = dt.date.fromisoformat(slots["date"])
        n = (d - dt.date.today()).days
        if n == 0:
            return "That's today, sir."
        return f"{n} day{'s' if n != 1 else ''} until {slots['label']} - {_spoken_date(d)}."
    d = dt.datetime.now()
    return f"It's {_spoken_date(d.date())}."


def say_volume(slots: dict, res: dict) -> str:
    if "error" in res:
        return "I couldn't change the volume."
    return f"Volume set to {slots['percent']} percent."


# ---- the hologram -------------------------------------------------------
def slots_holo_move(t: str) -> dict | None:
    """Hand the whole sentence down, plus whatever could be read out of it.

    The parsing lives in holo_angles, not here, so the tool and the skill can
    never disagree about what "a quarter turn" means — and so it can be tested
    without a stage, a model or a renderer.
    """
    import holo_angles
    act = holo_angles.parse_action(t)
    if not act:
        return None            # not a control after all; let something else have it
    out: dict = {"action": act, "phrase": t}
    if act in ("rotate", "flip"):
        out["axis"] = holo_angles.parse_axis(t)
        out["degrees"] = holo_angles.parse_degrees(t)
    elif act == "scale":
        out["factor"] = holo_angles.parse_scale(t) or 1.5
    elif act == "section":
        sec = holo_angles.parse_section(t) or {"axis": "z", "at": 0.5}
        out.update(sec)
    elif act == "layer":
        out.update(holo_angles.parse_layer(t) or {"layer": -1})
    elif act == "view":
        out["view"] = holo_angles.parse_view(t) or "front"
    return out


def say_holo_move(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    # The tool composes the sentence, because it is the one that knows what it
    # actually did — including when it clamped or ignored something.
    return res.get("spoken") or "Done, sir."


def _holo_name(t: str) -> str:
    """A part named in the sentence — only if a part by that name actually exists.

    The obvious version, "the noun after 'the'", read "does it fit on the bed"
    as a request about a part called `bed` and sent inspect_part hunting for
    bed.stl. No list of stop words fixes that honestly: `bed`, `printer`,
    `screen` and `supports` are all perfectly good names for a part he might one
    day make.

    So the work folder decides. If a matching STL is there, he named a part; if
    not, he did not, and the tool's own fallback — the most recent thing he made
    — is the right answer. Two `os.path` calls on the routing path, which is
    cheaper than the embedding that got us here.
    """
    import re
    m = re.search(r"\b(?:of|the|my)\s+([a-z0-9][a-z0-9 _-]{1,40}?)\s*"
                  r"(?:as a hologram|in 3d|hologram)?$", (t or "").lower().strip())
    if not m:
        return ""
    cand = m.group(1).strip()
    if cand in {"it", "that", "this", "one", "model", "part", "thing", "hologram"}:
        return ""
    try:
        from tools.fabrication import safe_name, work_dir
        return cand if (work_dir() / f"{safe_name(cand)}.stl").exists() else ""
    except Exception:
        return ""


_SHOW_AS = re.compile(
    r"\b(?:show|project|put|bring)\s+(?:me\s+|up\s+)?(.+?)\s+(?:up\s+)?"
    r"(?:as an? (?:3\s*d |three\s*d )?(?:hologram|model)|in (?:3\s*d|three\s*d))\b", re.I)
_POINTER_WORDS = re.compile(
    r"(?:it|that|this|that one|this one|the (?:hologram|model|part|render|thing|design|file))")


def slots_holo_show(t: str) -> dict | None:
    """Show an EXISTING model. "Show me spider-man as a hologram" names a
    thing that does not exist yet - that is a make, and the seeds for "show me
    THAT as a hologram" sit close enough to steal it (0.877 to holo_make's
    0.860, 2026-09-06). A named subject that is not a part on disk is refused
    here, and the router hands the sentence to the next skill."""
    n = _holo_name(t)
    if n:
        return {"name": n}
    m = _SHOW_AS.search(t or "")
    if m:
        subject = re.sub(r"\s+", " ", m.group(1)).strip(" .,").lower()
        # "the bracket" is a thing he has; "spider-man" / "a dragon" is a thing
        # he wants made. The definite article is the difference.
        if subject and not _POINTER_WORDS.fullmatch(subject) and not subject.startswith("the "):
            return None
    return {}


def say_holo_show(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    size = res.get("spoken_size")
    return f"There it is, sir — {size}." if size else "There it is, sir."


def slots_holo_check(t: str) -> dict:
    n = _holo_name(t)
    return {"name": n} if n else {}


def say_holo_check(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    return res.get("spoken") or "I couldn't tell, sir."


_MAKE_STRIP = re.compile(
    r"^(?:please\s+)?(?:can you\s+|could you\s+)?"
    # SHOW and GIVE too: "Show me a three D render of Spider Man" reached the
    # scout as "show me a three d render of spider man" and that is what was
    # searched for (2026-09-05).
    r"(?:make|create|build|generate|design|model|print|render|show|give|project)\s+"
    r"(?:me\s+)?(?:a|an|the)?\s*"
    # "3d" comes out of dictation as "3 d" and "three d" at least as often as
    # "3d" — he said "create me a three D image of Spider-Man's spider emblem"
    # and the description reached the tier chooser as "three d image of the
    # spider emblem", which is then what gets SEARCHED FOR as a reference
    # picture. IMAGE belongs in the noun list for the same reason: "a 3d image
    # of X" is the commonest way he asks, and "image of" was surviving into the
    # description.
    r"(?:3d|3\s*d|three\s*d)?\s*"
    r"(?:hologram|holographic|model|version|mesh|part|object|image|picture|"
    r"rendering|render|printout|print\s*out|print)?\s*"
    r"(?:of\s+)?", re.I)


def say_hands(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    return res.get("spoken") or "Done, sir."


# "A DETAILED one" is a different render: Hunyuan3D-2mini instead of TripoSR,
# minutes instead of a minute, a volumetric object instead of a relief. The
# adjective is the whole signal, and it must not reach the tier chooser as
# part of the object's name.
_DETAILED = re.compile(
    r"\b(?:detailed|high[- ]quality|high[- ]res(?:olution)?|proper|in (?:full )?detail|"
    r"full[- ]detail|best quality|top quality|fine|take your time (?:and|with|on)|"
    r"as good as you can)\b", re.I)


def slots_holo_make(t: str) -> dict:
    """What he wants made, with the asking-verb stripped off the front.

    "make me a 3d model of a dragon" must reach the tier chooser as "a dragon",
    not as the whole sentence — `choose_tier` looks for words like `bracket` and
    `mm`, and "model" appearing in every request would tell it nothing.
    """
    said = (t or "").strip()
    detailed = bool(_DETAILED.search(said))
    bare = re.sub(r"\s{2,}", " ", _DETAILED.sub(" ", said)).strip(" .,")
    desc = _MAKE_STRIP.sub("", bare).strip(" .,")
    # "Render a duck, please." is a duck, not a "duck, please"; "spider-man as
    # a hologram" is spider-man, the format is not part of the object's name
    desc = re.sub(r"[,\s]*\b(?:please|thanks|thank you|sir)\b[.!]*$", "", desc, flags=re.I).strip(" .,")
    desc = re.sub(r"\s+(?:as|in)\s+(?:a\s+|an\s+)?(?:3\s*d|three\s*d)?\s*(?:hologram|holographic|model|"
                  r"version|render(?:ing)?|3\s*d|three\s*d)\s*$", "", desc, flags=re.I).strip(" .,")
    # "make that one 3d" -> "that one", which is a pointer the tool resolves
    desc = re.sub(r"\s+(?:3\s*d|three\s*d)\s*$", "", desc, flags=re.I).strip(" .,")
    # "Render it" / "make that one 3D" pass the pointer through: make_hologram
    # resolves it to the pictures on screen (render_tools._POINTER).
    out = {"description": desc or said}
    if detailed:
        out["detailed"] = True
    return out


_MODEL_FIND_STRIP = re.compile(
    r"^(?:please\s+)?(?:can you\s+|could you\s+)?"
    r"(?:find|download|get|search for|look for|is there)\s+"
    r"(?:me\s+)?(?:an?\s+|the\s+)?"
    r"(?:printable\s+|free\s+)?(?:3d\s+)?(?:stl|model|file)?\s*"
    r"(?:of\s+)?", re.I)


def slots_model_find(t: str) -> dict | None:
    desc = _MODEL_FIND_STRIP.sub("", (t or "").strip()).strip(" .,?")
    desc = re.sub(r"\bi can print\b|\bto print\b", "",
                  desc, flags=re.I).strip(" .,?")
    return {"description": desc} if len(desc) >= 3 else None


def say_model_find(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    return res.get("spoken") or "Found one, sir."


def say_holo_again(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    return res.get("spoken") or "Trying another one, sir."


def say_holo_make(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    note = res.get("note")
    line = res.get("spoken") or "Starting now, sir."
    # A finished result rather than a submission — the queue announces those,
    # but a caller that awaits the build gets it here. Same sentence-builder the
    # queue uses, so the two can never say different things about one part.
    try:
        import create3d
        extra = create3d.spoken_caveats(res)
    except Exception:
        # The same fallback the queue uses. A broken sentence-builder must not
        # swallow a mesh warning — that is the one line standing between him and
        # handing a slicer a file with holes in it.
        extra = f"Though {res['mesh_warning']}." if res.get("mesh_warning") else ""
    if extra:
        return f"{line} {extra}"
    # Which tier made it decides what he can do NEXT — a tier-1 part can be
    # edited by voice, a tier-3 mesh has no parameters at all — so it is said
    # once, when the work starts, rather than left for him to discover.
    return f"{line} It'll be {note}." if note else line


def say_render_stop(slots: dict, res: dict) -> str:
    return res.get("spoken") or "Stopped, sir."


def say_render_how(slots: dict, res: dict) -> str:
    return res.get("spoken") or "Nothing's rendering, sir."


# WHAT AN EDIT HAS TO NAME. A part, a feature, or a measurement - anything
# that says which bit of the object is meant.
_EDIT_TARGET = re.compile(
    r"\b(?:hole|holes|wall|walls|base|corner|corners|edge|edges|rim|lip|slot|"
    r"eye|eyes|lens|lenses|line|lines|mask|helmet|gauntlet|boot|plate|"
    r"thickness|diameter|radius|width|height|depth|"
    r"fillet|chamfer|part|model|"
    # ADDITIVE and SUBTRACTIVE changes (2026-09-06). "Add a lid" named
    # nothing in this list and fell through to the general model; the
    # film's own vocabulary is "lose the footpaths", "get rid of them".
    r"lid|handle|hook|mount|bracket|notch|groove|cutout|cut-out|"
    r"pocket|boss|rib|ribs|logo|lettering|text|hollow|shell)\b", re.I)
# A verb of change on its own is NOT in the list: "remove the render" matched
# `remove` here and ran a nine-second edit that changed nothing (2026-09-06
# 18:40). An edit has to name a FEATURE; "add a lid" is the lid, "get rid of
# the handle" is the handle, and "remove the render" names nothing to edit.
_EDIT_MEASURE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:mm|millimet\w*|cm|centimet\w*|inch|inches|\")", re.I)
# Shape words cannot describe a view: a view has no height or thickness of its
# own, so these are edits even when he says "it".
_EDIT_SHAPE = re.compile(
    r"\b(?:taller|shorter|thicker|thinner|wider|narrower|deeper|shallower|"
    r"rounder|flatter|chamfer\w*|fillet\w*)\b", re.I)


_NAME_TAIL = r"\s+(?P<name>[a-z0-9][a-z0-9 .'-]{1,60}?)\s*(?:project|file)?\s*[.!?]*$"
# IN ORDER OF SPECIFICITY, tried one at a time: a single alternation picks
# the LEFTMOST match, and "open a new project file, index as test bench"
# gave "index as test bench" as the name (2026-09-06).
_PROJECT_NAME = [re.compile(p + _NAME_TAIL, re.I) for p in (
    r"\bindex(?:ed)?(?: it| this)? as",
    r"\bcalled",
    r"\bnamed",
    r"\bcall it",
    r"\bfor the",
    r"\bfor",
    r"\bproject file[:,]?",
)]


def slots_project_start(t: str) -> dict:
    """The project's name, when the sentence carries one.

    "Open a new project file, index as Mark II" -> Mark II; "create a new
    project folder for the arc reactor" -> arc reactor. A sentence with no
    name gives the tool nothing, and the tool asks - which is right."""
    s = (t or "").strip()
    m = None
    for rx in _PROJECT_NAME:
        m = rx.search(s)
        if m:
            break
    if not m:
        return {}
    name = m.group("name").strip(" .,'\"")
    # "for this" / "for it" name nothing
    if not name or re.fullmatch(r"(?:this|that|it|one|the|a|an|new project)", name, re.I):
        return {}
    return {"name": name}


# DRAWING one, not FINDING one. "Show me a picture of Spider-Man" is the web
# (the `images` skill); "draw me a picture of Spider-Man" is the generator.
# The verb is the whole difference, so it is the whole guard.
_DRAW_VERB = re.compile(
    r"\b(?:draw|paint|illustrate|sketch|generate|create|make|design|imagine)\b", re.I)
_DRAW_NOUN = re.compile(
    r"\b(?:picture|image|drawing|painting|illustration|artwork|art|poster|"
    r"logo|icon|wallpaper|sketch|diagram|portrait|scene|comic|cartoon|"
    r"banner|background|render(?:ing)?)\b", re.I)
# These verbs can only mean drawing, so they need no noun: "paint me the sea".
# "make" and "generate" cannot - they are how he asks for a 3D model, a
# document, a reminder and half of everything else.
_DRAW_ONLY = re.compile(r"\b(?:draw|paint|illustrate|sketch)\b", re.I)
_FIND_VERB = re.compile(r"\b(?:show|find|search|look up|pull up|get me|bring up|display)\b", re.I)
_THREE_D = re.compile(r"\b(?:3d|three d|three-d|model|stl|print|hologram)\b", re.I)


def slots_image_make(t: str) -> dict | None:
    """What to draw, in his own words.

    Steps aside rather than guessing: a sentence that asks to FIND a picture
    belongs to the `images` skill and one that says 3D belongs to holo_make.
    Drawing something takes twenty seconds of his machine, so it has to be
    what he actually asked for."""
    s = (t or "").strip()
    if not s or _THREE_D.search(s):
        return None
    if not (_DRAW_ONLY.search(s) or (_DRAW_VERB.search(s) and _DRAW_NOUN.search(s))):
        return None
    # "show me a picture of X" is a search even though it has the noun
    if _FIND_VERB.search(s) and not _DRAW_ONLY.search(s):
        return None
    return {"description": s}


def slots_holo_edit(t: str) -> dict | None:
    """The change, in his own words — the model doing the edit reads English.

    None when the sentence names nothing to edit, which makes this skill STEP
    ASIDE rather than act. "Make it bigger" said at a screen means the screen:
    it is a view change, it costs nothing and looking away undoes it. An edit
    rewrites the source and re-renders a part he may be about to print, so when
    the two readings are this close the harmless one has to win.
    """
    s = (t or "").strip()
    if not s:
        return None
    if (_EDIT_TARGET.search(s) or _EDIT_MEASURE.search(s)
            or _EDIT_SHAPE.search(s)):
        return {"change": s}
    return None


def say_holo_edit(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    size, was = res.get("spoken_size"), res.get("was_size_mm")
    # Says the part CHANGED, explicitly, because everything else on the stage
    # only moves the view and he needs to be able to tell the two apart.
    #
    # And names the DIMENSION that moved, not all three: "it was six millimetres,
    # it's twelve now" is the useful half of an A/B, and it is the half that
    # still works when he is not looking at the screen.
    if size and was and res.get("size_mm"):
        moved = [(round(a, 1), round(b, 1))
                 for a, b in zip(was, res["size_mm"]) if abs(a - b) > 0.05]
        if len(moved) == 1:
            return f"Done, sir — that was {moved[0][0]} millimetres, it's {moved[0][1]} now."
        if not moved:
            # A hole resized inside the same outline: "it's 30 by 20 by 5
            # now" read as though nothing happened (2026-09-06 18:39).
            return f"Done, sir — the change is in; the outside is still {size}."
    return (f"Done, sir — it's {size} now." if size
            else "Done, sir — that's the part changed.")


def say_holo_revert(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"{res['error'].rstrip('.')}."
    return "Back to the previous version, sir."


def say_look(slots: dict, res: dict) -> str:
    """What he hears after asking JARVIS to look.

    It reports what the model actually returned, including nothing. Eighty
    nouns is a narrow window on a room, and pretending otherwise is how he
    stops trusting the answer.
    """
    if res.get("error"):
        return f"I couldn't look, sir — {res['error']}."
    said = res.get("said") or "nothing I recognise"
    if said == "nothing I recognise":
        return "Nothing I recognise, sir."
    return f"I can see {said}, sir."


_COUNT_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven",
                "eight", "nine", "ten")


def say_fingers(slots: dict, res: dict) -> str:
    """The count, plainly — and NEVER a left/right claim. The webcam is a
    mirror, so the model's "left hand" is HIS right; naming sides would be
    confidently wrong half the time, which is the exact failure he keeps
    catching. Counts only."""
    if res.get("error"):
        return f"I couldn't read your hands, sir — {res['error']}."
    if res.get("no_hands") or not res.get("hands"):
        return "I don't see your hands, sir."
    n = res.get("fingers", 0)
    word = _COUNT_WORDS[n].capitalize() if 0 <= n <= 10 else str(n)
    per = res.get("hands") or []
    if len(per) == 2 and n > 0:
        a, b = per[0]["fingers"], per[1]["fingers"]
        if a == b:
            return f"{word}, sir — {_COUNT_WORDS[a]} on each hand."
        return f"{word}, sir — {_COUNT_WORDS[max(a, b)]} on one hand and {_COUNT_WORDS[min(a, b)]} on the other."
    if n == 0:
        return "None, sir — your hands are closed."
    return f"{word}, sir."


def say_learn_face(slots: dict, res: dict) -> str:
    if res.get("error"):
        return f"I couldn't learn your face, sir — {res['error']}. Face the camera and try again."
    # SAY WHICH HAPPENED. Told "I'll know you from now on" for the second time,
    # he could not tell the difference between it working and it doing nothing,
    # and asked whether the feature worked at all. The sample count is the
    # evidence: it is a number that could only come from actually looking.
    n = res.get("samples") or 0
    if res.get("replaced"):
        return (f"Done, sir — I've replaced what I had with {n} fresh "
                f"readings of your face.")
    return f"Done, sir. {n} readings taken; I'll know you from now on."


def say_forget_face(slots: dict, res: dict) -> str:
    if res.get("error"):
        return "I couldn't forget it, sir."
    return "Forgotten, sir."


def say_camera_sees(slots: dict, res: dict) -> str:
    """Answer "can you see me" honestly — and by NAME when it knows him.

    His ask, verbatim: recognise "me as me and people who it doesn't recognize
    as persons". So: him -> "you, sir"; a stranger, once he is enrolled -> said
    plainly; nobody enrolled yet -> an invitation to teach it, because the
    feature is invisible until he knows it exists.
    """
    if res.get("error"):
        return "I can't tell, sir."
    if not res.get("on"):
        return "The camera is off, sir, so I can't see anything."
    pres = res.get("presence") or {}
    if pres.get("error"):
        return "The camera is on, sir, but I can't make out faces."
    # "Can you see me" is a question about RIGHT NOW, so it is answered from the
    # current frame — NOT from `present`, which deliberately holds him in place
    # for twelve seconds after he leaves. That hysteresis is right where it
    # belongs (a blink must never reroute his answer to his phone), but borrowing
    # it here made JARVIS say "I can see someone, sir" about a frame containing
    # nobody at all, and then `faces or 1` invented the someone to see. A claim
    # about the present tense gets present-tense evidence.
    n = pres.get("faces")
    if n is None:                       # a status payload without the count
        n = 1 if pres.get("present") else 0
    if not n:
        return "The camera is on, sir, but I don't see anyone."
    who = pres.get("who")
    if who == "him":
        if n == 1:
            return "I can see you, sir."
        others = n - 1
        return ("I can see you and one other person, sir." if others == 1
                else f"I can see you and {others} other people, sir.")
    if not pres.get("enrolled"):
        return ("I can see someone, sir — say 'remember my face' and I'll know "
                "whether it's you.")
    if n == 1:
        return "I can see someone, sir, but I don't recognise them."
    return f"I can see {n} people, sir, but I don't recognise them."


def say_camera(slots: dict, res: dict) -> str:
    """What he hears after asking for the camera.

    It reports what the device ACTUALLY did rather than what was asked for. A
    camera that says "camera on" while the handle never opened is the worst
    possible answer — he would believe it was watching when it was not, and the
    reverse when it was.
    """
    if res.get("error"):
        return f"I couldn't open the camera, sir — {res['error']}."
    return "Camera on, sir." if res.get("camera") == "on" else "Camera off, sir."


def say_mute(slots: dict, res: dict) -> str:
    return "Muted." if slots.get("muted") else "Unmuted."


def say_open(slots: dict, res: dict) -> str:
    if "error" in res:
        return f"I couldn't open {slots['name']}."
    return f"Opening {slots['name']}."


def say_close(slots: dict, res: dict) -> str:
    name = slots["name"]
    if res.get("declined"):
        return "Alright, leaving it open."
    if res.get("unconfirmed"):
        return f"I needed a yes before closing {name}, so I left it alone."
    if "asked_to_close" in res:
        return f"I asked {name} to close, but it's still up - it may be waiting on you to save."
    if "error" in res:
        return f"{name.capitalize()} doesn't seem to be running."
    return f"Closing {name}."


def say_screenshot(slots: dict, res: dict) -> str:
    if "error" in res:
        err = str(res.get("error") or "")
        # The tool's own reason, when it has one worth hearing: a blank frame
        # means the screen was locked or off, and "I couldn't" hid that.
        if err.startswith("blank capture"):
            return "That came out blank; the screen is locked or off, so there's nothing to capture."
        if "not written" in err or "cannot use folder" in err:
            return f"I couldn't save the screenshot: {err}"
        return "I couldn't take the screenshot."
    where = slots.get("destination")
    if where:
        # WHERE it went is information the picture does not carry, so this stays.
        return f"Screenshot saved to your {where}."
    # ...but "Screenshot saved." is not. His words: "he doesn't need to say
    # screenshot saved every time he does it — I'll know he took a screenshot by
    # him actually showing me." The image goes to the HUD panel and to Telegram;
    # announcing it is one more thing to read or listen to that says nothing the
    # picture has not already said.
    return ""


def say_images(slots: dict, res: dict) -> str:
    # THE TOOL'S QUERY, not the slot's. They differ exactly when it matters: for
    # "show me three more images" the slot says "three more" and the tool has
    # resolved it to what he was actually looking at. Reading the slot back gave
    # "Here are some pictures of three more."
    subject = (res.get("query") or slots.get("query") or "").strip()
    if "error" in res:
        return (f"I couldn't find pictures of {subject}." if subject
                else "I couldn't find any pictures.")
    return f"Here are some pictures of {subject}." if subject \
        else "Here are some pictures."


def say_screen(_: dict, res: dict) -> str:
    return res.get("analysis") or "I couldn't get a look at the screen."


def screen_direct(text: str) -> bool:
    """Vision answers are final text (speak as-is); OCR results need the LLM to compose."""
    return False


def say_reminder(slots: dict, res: dict) -> str:
    if "error" in res:
        return "I couldn't set that reminder."
    # Say what was STORED, never what was asked for. He was once told "9:00 PM
    # daily" for a reminder actually sitting at 3:46 PM, which is worse than
    # setting it wrong: he had no reason to check.
    if slots.get("text") == "your timer is up" and slots.get("minutes_from_now"):
        n = int(slots["minutes_from_now"])
        return (f"Timer set for {n} minute{'s' if n != 1 else ''}." if n < 120 or n % 60
                else f"Timer set for {n // 60} hours.")
    if res.get("spoken"):
        return str(res["spoken"])
    due = str(res.get("due", ""))          # "Saturday 18:00" from set_reminder
    try:
        day, hm = due.split()
        t = dt.datetime.strptime(hm, "%H:%M")
        when = t.strftime("%I:%M %p").lstrip("0")
        if "minutes_from_now" in slots:
            return f"Reminder set for {when}."
        return f"Reminder set for {when} {day}."
    except ValueError:
        return "Reminder set."


def say_remember(slots: dict, res: dict) -> str:
    return "Noted." if "error" not in res else "I couldn't save that."


def say_greeting(slots: dict, _r: dict) -> str:
    """"Good morning" and "how are you" went to the model (3-4 s) on
    2026-09-06; a greeting is a reflex, the way a butler's is."""
    import time as _t
    from brain import persona
    t = (slots or {}).get("said", "")
    if re.search(r"\bhow(?:'s| is| are)\b.*\b(?:you|it going|things)\b", t):
        return "Very well, sir. And yourself?"
    return persona.greeting(_t.localtime().tm_hour)


# "JARVIS I'M SO BORED" -> "Maybe try a quick search for something interesting,
# sir." (2026-10-04). A remark about himself is not a request, and the model
# answers it like a help desk - or, tried again on 2026-11-12 with a prompt
# rule, with "Very good, Nicholas" to "I'm tired". So it is a reflex: one
# human line, and one thing he can SAY that really works (never an offer that
# nothing would follow up).
_COMPANY = (
    (r"\bbored\b|\bnothing to do\b",
     ("A dangerous condition in an engineer, sir. Say 'the news' and I'll read you the headlines.",
      "Then the day has room in it, sir. Say 'the news', or ask me anything you have been wondering about.")),
    (r"\b(?:can'?t|cannot|couldn'?t) sleep\b|\bwide awake\b|\binsomnia\b",
     ("I'm sorry to hear it, sir. I'll keep quiet - nothing from me makes a sound before morning unless it is urgent.",)),
    (r"\btired\b|\bexhausted\b|\bworn out\b|\bwiped\b|\bsleepy\b",
     ("It has been a long one, sir. Say 'my reminders' and I'll go through what is left - or leave it till morning.",
      "Then I'll keep it short, sir. Say 'my reminders' if you want what is left; otherwise it can wait.")),
    (r"\bstressed\b|\boverwhelmed\b|\banxious\b",
     ("One thing at a time, sir. Say 'my reminders' and I'll tell you what actually needs you.",)),
    (r"\b(?:rough|bad|long|hard|terrible|awful) (?:day|night|week|one)\b",
     ("I'm sorry to hear it, sir. I'm here if you want anything.",
      "That it has, sir. I'm here if you want anything.")),
    (r"\bhungry\b|\bstarving\b",
     ("I can't cook, sir, I'm afraid - but I can time whatever you make. Say 'set a timer for ten minutes'.",)),
)


def say_company(slots: dict, _r: dict) -> str:
    import time as _t
    t = (slots or {}).get("said", "")
    for pattern, lines in _COMPANY:
        if re.search(pattern, t):
            return lines[int(_t.time() // 3600) % len(lines)]
    return "I'm here, sir."


def slots_greeting(t: str) -> dict:
    return {"said": (t or "").lower()}


CAPABILITIES = (
    "I run your PC - apps, windows, volume, files and folders - and I read and "
    "search the web. I keep your reminders and remember what you tell me. I follow "
    "the markets and the news and brief you four times a day. I make 3D models you "
    "can turn in the air and print, and I can watch the room through the camera. "
    "Ask me for anything specific, sir.")


def say_capabilities(_s: dict, _r: dict) -> str:
    return CAPABILITIES


def slots_stats(t: str) -> dict:
    """What part of the machine he asked about, so the answer leads with it.
    "How much disk space is left" was answered "CPU is at 18 percent, memory
    at 81 percent, with about 1.7 terabytes free" (2026-09-06)."""
    s = (t or "").lower()
    out: dict = {}
    if re.search(r"\b(?:disk|drive|storage|space|room)\b", s):
        out["focus"] = "disk"
    elif re.search(r"\b(?:memory|ram)\b", s):
        out["focus"] = "memory"
    elif re.search(r"\b(?:cpu|processor|load)\b", s):
        out["focus"] = "cpu"
    elif re.search(r"\bbattery\b", s):
        out["focus"] = "battery"
    # A PERIOD makes it a trend, not a reading: "this week", "today", "has
    # memory been climbing". Answered from the readings history (store.py),
    # which also says honestly when there is nothing earlier to compare.
    period = _stats_period(s)
    if period:
        out["period"] = period
    return out


def _stats_period(s: str) -> float | None:
    if re.search(r"\b(?:this week|the week|past week|last week|over the week|all week|weekly|(?:last|past) (?:7|seven) days)\b", s):
        return 7.0
    if re.search(r"\b(?:today|this morning|this afternoon|all day|since this morning|the last (?:24|twenty.four) hours)\b", s):
        return 1.0
    if re.search(r"\b(?:climbing|rising|creeping|going up|trending|trend|lately|recently|been (?:high|low|busy|tight|getting)|getting worse|over time|these days|been like|compared)\b", s):
        return 7.0
    return None


def say_stats(slots: dict, res: dict) -> str:
    free = float(res.get("disk_c_free_gb", 0) or 0)
    space = f"{free / 1000:.1f} terabytes" if free >= 1000 else f"{round(free)} gigabytes"
    cpu = float(res.get("cpu_percent", 0) or 0)
    focus = (slots or {}).get("focus")
    period = (slots or {}).get("period")
    if period:
        try:
            from memory.store import memory as _mem
            field = {"disk": "disk_free_gb", "memory": "ram_pct", "cpu": "cpu",
                     "battery": "battery"}.get(focus or "memory", "ram_pct")
            return _mem.readings_trend(field, days=float(period))
        except Exception:
            pass        # fall through to the live reading
    if focus == "battery":
        b = res.get("battery") or {}
        if isinstance(b, dict) and b.get("percent") is not None:
            return (f"The battery is at {round(float(b['percent']))} percent"
                    + (", plugged in." if b.get("plugged") else ", on battery."))
        return "There's no battery on this machine, sir."
    if focus == "disk":
        return f"About {space} free on the C drive."
    if focus == "memory":
        return f"Memory is at {round(res.get('ram_percent', 0))} percent."
    if focus == "cpu":
        return "CPU is idle." if cpu < 1 else f"CPU is at {round(cpu)} percent."
    # "CPU is at 0 percent" is true of an idle machine and sounds like a
    # broken sensor. Say what it means.
    load = "CPU is idle" if cpu < 1 else f"CPU is at {round(cpu)} percent"
    return (f"{load}, memory at "
            f"{round(res.get('ram_percent', 0))} percent, with about {space} free.")


def slots_been_doing(t: str) -> dict | None:
    """'What have I been doing today', 'where has my day gone': the apps in
    front, by the minute, from the readings history. Never 'what did I SAY'
    or 'what did YOU do' — those are the transcript's and the ledger's."""
    if re.search(r"\b(?:you|jarvis)\s+(?:been doing|done|do)\b|\bwhat did you\b|\bwhat have you\b", t):
        return None
    if not re.search(r"\b(?:i|i've|ive|my)\b", t):
        return None
    if re.search(r"\b(?:say|said|tell|told|ask|asked|miss|missed)\b", t):
        return None
    if not re.search(r"\b(?:doing|done|working on|up to|my day|day gone|day go|spent|been in|been on)\b", t):
        return None                 # "how much ram am i using" has an i in it too
    hours = 8.0
    if re.search(r"\b(?:this morning)\b", t):
        hours = 5.0
    elif re.search(r"\b(?:this afternoon|last few hours|past few hours)\b", t):
        hours = 4.0
    elif re.search(r"\b(?:last hour|past hour|this hour)\b", t):
        hours = 1.0
    elif re.search(r"\b(?:today|all day|my day|the day|so far)\b", t):
        hours = 16.0
    return {"hours": hours}


def say_been_doing(slots: dict, _r: dict) -> str:
    try:
        from memory.store import memory as _mem
        return _mem.app_minutes(hours=float((slots or {}).get("hours") or 8.0))
    except Exception:
        return "I haven't been keeping track, sir."


def say_windows(_: dict, res: dict) -> str:
    w = [x for x in res.get("windows", []) if x != "JARVIS"][:6]
    return ("You have " + ", ".join(w) + " open.") if w else "Nothing else is open."


# ---------- skill table ----------

def _tool_words(_s: dict, r: dict) -> str:
    """The tool already wrote the sentence; say it."""
    return str((r or {}).get("spoken") or (r or {}).get("error") or "Done, sir.")


def _announce(first: str):
    """For speak_first skills: the announcement now, the tool's own words after."""
    def speak(_s: dict, r: dict) -> str:
        if not r:
            return first
        return str(r.get("spoken") or r.get("error") or "")
    return speak


_FOCUS_NUM = {"five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "twenty five": 25, "thirty": 30,
              "forty": 40, "forty five": 45, "fifty": 50, "sixty": 60, "ninety": 90,
              "one": 1, "two": 2, "three": 3, "four": 4}


def focus_minutes(text: str) -> int:
    """Minutes from "focus for 45 minutes" / "an hour" / "two hours"; 0 if none."""
    t = (text or "").lower().replace("-", " ")
    if re.search(r"\bhalf (?:an|a) hour\b", t):
        return 30
    if re.search(r"\b(?:an|one) hour and a half\b|\ban hour and thirty\b", t):
        return 90
    if re.search(r"\b(?:an|one) hour\b", t):
        return 60
    m = re.search(r"\b(\d{1,3})\s*(minutes?|mins?|hours?|hrs?)\b", t)
    if m:
        n = int(m.group(1))
        return n * 60 if m.group(2).startswith("h") else n
    for word in sorted(_FOCUS_NUM, key=len, reverse=True):
        m = re.search(r"\b" + word + r"\s+(minutes?|hours?)\b", t)
        if m:
            n = _FOCUS_NUM[word]
            return n * 60 if m.group(1).startswith("h") else n
    return 0


@dataclass
class Skill:
    name: str
    tool: str | None                 # registry tool to run (None = no tool, e.g. time)
    seeds: list[str]
    slots: Callable[[str], dict | None] = lambda t: {}
    speak: Callable[[dict, dict], str] = lambda s, r: "Done."
    fixed_args: dict = field(default_factory=dict)
    llm_after: bool = False          # run the tool, then let the LLM compose the answer
    direct_if: Callable[[str], bool] | None = None   # llm_after skill may still go direct
    speak_first: bool = False        # announce ("Opening X.") before running the tool

    @property
    def label(self) -> str:
        """Human phrase for 'I'll <label>' (teach confirmations)."""
        return _LABELS.get(self.name, self.name.replace("_", " "))


_LABELS = {"ui": "change the view", "read_site": "read the site", "weather": "check the weather", "watch": "watch the system", "unwatch": "stop watching", "switch": "switch windows", "folder": "open the folder", "find_file": "find the file", "volume_set": "set the volume", "screenshot": "take a screenshot", "open_app": "open the app",
           "watch_process": "tell you when it finishes", "watch_download": "watch the download", "watch_file": "watch for the file",
           "watch_battery": "watch the battery", "watch_list": "list the watches", "been_doing": "say what you've been doing",
           "close_app": "close the app", "open_site": "open the site", "images": "find pictures",
           "search": "search the web", "screen": "look at the screen", "reminder": "set a reminder",
           "remember": "remember it", "stats": "check the system", "windows": "list your windows",
           "media_pause": "play or pause", "media_next": "skip the track", "media_previous": "go back a track",
           "clipboard": "read the clipboard", "lock": "lock the computer", "time": "tell the time",
           "date": "tell the date"}


_ELSEWHERE = re.compile(r"\bin\s+(?!the\s+(?:morning|afternoon|evening)\b)[a-z][a-z .'-]{2,}$|"
                       r"\b(?:time\s?zone|utc|gmt|est|pst|cst)\b")


def slots_clock(t: str) -> dict | None:
    """Local time only. 'what time is it in london' is a different question - let the
    model answer that one rather than confidently speaking the wrong clock."""
    return None if _ELSEWHERE.search(t) else {}


_STOP_REMIND = re.compile(
    r"\b(?:stop|quit|cancel|don'?t|do not|no more)\b[^.]*?\b(?:remind(?:ing|er|ers)?|alerts?|nag(?:ging)?)\b"
    r"(?:\s*(?:me|us))?(?:\s*(?:to|about|for|on)\s+(?P<what>.+?))?(?:\s+anymore|\s+any more|\s+again)?[.!?]*$")
_CANCEL_ALL = re.compile(r"\b(?:cancel|clear|delete|remove)\b.*\b(?:all\s+)?(?:my\s+)?"
                         r"(?:remind(?:ers?|ing)|alarms?)\b")


_CANCEL_NAMED = re.compile(
    r"\b(?:cancel|delete|remove|clear|drop|kill|get rid of)\s+(?:my|the|that|this)\s+"
    r"(?:(?P<a>[a-z][a-z' -]{1,40}?)\s+reminder\b|reminder\s+(?:about|for|to)\s+(?P<b>.+?)[.!?]*$)", re.I)


def slots_unremind(t: str) -> dict | None:
    """'don't remind me to stretch anymore' -> {'query': 'stretch'};
    'cancel my reminders' -> {'query': ''} (all)."""
    # A NAMED reminder is never "all of them". "Cancel my stretch reminder"
    # parsed as query '' - which cancels EVERYTHING (battery, 2026-09-17).
    named = _CANCEL_NAMED.search(t or "")
    if named:
        what = (named.group("a") or named.group("b") or "").strip(" .!?'\"")
        if what and what.lower() not in ("last", "next", "first", "other", "whole"):
            return {"query": what}
    m = _STOP_REMIND.search(t)
    if m:
        what = (m.group("what") or "").strip(" .!?'\"")
        what = re.sub(r"\s+(?:anymore|any more|again|please|ever)$", "", what).strip()
        return {"query": what}
    if _CANCEL_ALL.search(t):
        return {"query": ""}
    return None


def say_unremind(slots: dict, res: dict) -> str:
    if "error" in res:
        return "I couldn't change your reminders."
    if res.get("none_pending"):
        return "You have no reminders set."
    n = res.get("cancelled", 0)
    if n == 0:
        q = slots.get("query")
        return f"I don't have a reminder about {q}." if q else "You have no reminders set."
    if n == 1:
        gone = str(res['texts'][0])
        if "timer" in gone.lower():
            return "Timer cancelled, sir."
        return f"Done. I won't remind you to {gone} again." if not gone.lower().startswith(("your ", "the ")) \
            else "Done - that reminder is cancelled."
    return f"Done. I've cancelled {n} reminders."


def _reminder_said(r: dict) -> str:
    """"wear your retainers, every day at 9 PM" - not "wear my retainers, at
    21:00" (his phone, 2026-09-07 06:13). His words in the second person, the
    clock the way he says it, and the repeat if there is one."""
    text = _to_second_person(str(r.get("text") or ""))
    text = text[0].lower() + text[1:] if text else text
    when = str(r.get("due") or "")[11:16]
    try:
        clock = dt.datetime.strptime(when, "%H:%M").strftime("%I:%M %p").lstrip("0")
        clock = clock.replace(":00 ", " ")
    except ValueError:
        clock = when
    rec = str(r.get("recurrence") or "none")
    if rec == "daily":
        return f"{text}, every day at {clock}"
    if rec == "weekdays":
        return f"{text}, every weekday at {clock}"
    if rec == "weekly":
        try:
            day = dt.datetime.strptime(str(r.get("due"))[:10], "%Y-%m-%d").strftime("%A")
            return f"{text}, every {day} at {clock}"
        except ValueError:
            return f"{text}, weekly at {clock}"
    return f"{text} at {clock}"


_METRIC_WORDS = [
    (re.compile(r"\bresting\b"), "resting_heart_rate"),
    (re.compile(r"\bhrv\b|variability"), "hrv"),
    (re.compile(r"heart\s*rate|\bpulse\b|\bbpm\b"), "heart_rate"),
    (re.compile(r"\bsteps?\b|step count"), "steps"),
    (re.compile(r"\bsleep|slept"), "sleep_hours"),
    (re.compile(r"oxygen|\bspo2\b"), "blood_oxygen"),
    (re.compile(r"\bweigh"), "body_weight"),
    (re.compile(r"calories|energy|burned|\bactive\b"), "active_energy"),
    (re.compile(r"exercise|workout"), "exercise_minutes"),
    (re.compile(r"breath|respirat"), "respiratory_rate"),
]


_ONCE_A_DAY = ("resting_heart_rate", "sleep_hours", "hrv", "respiratory_rate", "blood_oxygen")
_READ_ORDER = ("heart_rate", "resting_heart_rate", "steps", "active_energy", "exercise_minutes", "stand_hours",
               "sleep_hours", "hrv", "respiratory_rate", "blood_oxygen", "body_weight", "vo2_max")


def slots_health(t: str) -> dict | None:
    low = (t or "").lower()
    for rx, name in _METRIC_WORDS:
        if rx.search(low):
            return {"metric": name}
    return {}


def _reading_said(m: dict) -> str:
    v = m.get("value")
    unit = str(m.get("unit") or "").strip()
    name = str(m.get("spoken") or m.get("metric") or "")
    if not isinstance(v, (int, float)):
        num = str(v)
    elif name in ("weight", "VO2 max"):
        num = f"{round(v, 1):g}"
    else:
        num = f"{v:,.0f}"
    if name == "sleep":
        if not isinstance(v, (int, float)):
            return f"you slept {num} hours"
        h, mins = divmod(int(round(v * 60)), 60)
        return (f"you slept {h} hour{'s' if h != 1 else ''}"
                + (f" and {mins} minute{'s' if mins != 1 else ''}" if mins else ""))
    if name == "steps":
        return f"{num} steps"
    if name == "active energy":
        return f"you've burned {num} active calories"
    if name == "respiratory rate":
        return f"your breathing rate is {num} a minute"
    return f"your {name} is {num}{(' ' + unit) if unit and unit != '%' else ('%' if unit == '%' else '')}"


def say_health(s: dict, res: dict) -> str:
    if res.get("error"):
        return str(res["error"])
    ms = res.get("metrics") or []
    if not ms:
        return "I don't have anything from your watch yet, sir."
    if s.get("metric"):
        m = ms[0]
        line = _reading_said(m)
        line = line[0].upper() + line[1:]
        if m.get("metric") in _ONCE_A_DAY and m.get("day"):
            # one value a day: whose day it is matters, not how long ago it came in
            if m["day"] != "today":
                return f"The last I have is from {m['day']}: {line[0].lower() + line[1:]}."
            return f"{line}{' last night' if m['metric'] == 'sleep_hours' else ' today'}."
        tail = f", as of {m.get('as_of')}" if m.get("as_of") else ""
        if m.get("stale"):
            tail += " - that reading is old"
        return f"{line}{tail}."
    # everything his watch sent, the moment first, then today, then last night
    ms = sorted(ms, key=lambda m: _READ_ORDER.index(m.get("metric")) if m.get("metric") in _READ_ORDER else 99)
    parts = []
    for m in ms:
        said, when = _reading_said(m), m.get("as_of")
        if m.get("metric") in _ONCE_A_DAY and m.get("day"):
            if m["day"] != "today":
                said += f", from {m['day']}"
            elif m["metric"] == "sleep_hours":
                said += " last night"
        elif when and (m.get("metric") == "heart_rate" or m.get("stale")
                       or float(m.get("age_minutes") or 0) >= 60 or len(ms) == 1):
            said += f", as of {when}"
        parts.append(said)
    line = "; ".join(parts)
    return line[0].upper() + line[1:] + "."


def slots_agenda(t: str) -> dict | None:
    low = (t or "").lower()
    if "tomorrow" in low:
        return {"day": "tomorrow"}
    if re.search(r"\bnext (?:meeting|appointment|event|thing|class|lecture|lesson|lab)\b|\bhow long until\b"
                 r"|\bwhat'?s next\b", low):
        return {"day": "next"}
    if re.search(r"this week|coming up|the week\b", low):
        return {"day": "week"}
    return {"day": "today"}


def say_agenda(s: dict, res: dict) -> str:
    if res.get("error"):
        return str(res["error"])
    evs = res.get("events") or []
    day = str(res.get("day") or "today")
    old = " - and that copy is old" if res.get("stale") else ""
    if day == "next":
        if not evs:
            return f"Nothing coming up on your calendar, sir{old}."
        e = evs[0]
        where = f" at {e['location']}" if e.get("location") else ""
        return f"Your next appointment is {e['title']}, {e['when']}{where}{old}."
    if not evs:
        return f"Nothing on your calendar {day}, sir{old}."
    def one(e):
        return f"{e['title']} {e['when']}" if e.get("all_day") else f"{e['title']} at {e['when']}"
    if len(evs) == 1:
        return f"One thing {day}: {one(evs[0])}{old}."
    head = ", ".join(one(e) for e in evs[:3]) + (f", and {len(evs) - 3} more" if len(evs) > 3 else "")
    return f"{len(evs)} things {day}: {head}{old}."


def slots_phone_reminders(t: str) -> dict | None:
    m = re.search(r"\bmy (\w+) list\b", (t or "").lower())
    if m and m.group(1) not in ("to", "todo", "reminders", "reminder", "whole", "entire"):
        return {"list_name": m.group(1)}
    return {}


def say_phone_reminders(s: dict, res: dict) -> str:
    if res.get("error"):
        return str(res["error"])
    items = res.get("reminders") or []
    which = f" on your {res['list']} list" if res.get("list") else " on your list"
    if not items:
        return f"Nothing{which}, sir."
    def one(r):
        return f"{r['title']}" + (f" ({r['when']})" if r.get("when") else "")
    if len(items) == 1:
        return f"One thing{which}: {one(items[0])}."
    head = "; ".join(one(r) for r in items[:4]) + (f"; and {len(items) - 4} more" if len(items) > 4 else "")
    return f"{len(items)} things{which}: {head}."


def say_sync_phone(_s: dict, res: dict) -> str:
    if res.get("error"):
        return str(res["error"])
    ev, rm = int(res.get("events") or 0), int(res.get("reminders") or 0)
    return (f"Synced, sir: {ev} event{'s' if ev != 1 else ''} this week and "
            f"{rm} open reminder{'s' if rm != 1 else ''}.")


def say_reminders(_s: dict, res: dict) -> str:
    rem = res.get("reminders") or []
    if not rem:
        return "You have no reminders set."
    if len(rem) == 1:
        return f"One reminder: {_reminder_said(rem[0])}."
    head = "; ".join(_reminder_said(r) for r in rem[:3])
    return f"You have {len(rem)} reminders: {head}."


# --- WHAT HE DID ABOUT HIS REMINDERS (2026-11-07) ---------------------------
# Every reminder that goes off is recorded (tasks.scheduler reminder_log), and
# marked done by the Telegram "Done", a typed "done", or saying so here. These
# two answer from that record, never from the model.
_DID_I = re.compile(r"\b(?:have|did|had)\s+i\b|\bhow (?:many times|often)\b|\bam i\b")
_DID_VERB = re.compile(r"\b(?:take|taken|took|taking|wear|wore|worn|wearing|put|done|do|did|"
                       r"skip(?:ped)?|miss(?:ed)?|forg[eo]t(?:ten)?|remember(?:ed)?)\b")


def _record_since(t: str) -> tuple[float, str]:
    now = dt.datetime.now()
    midnight = dt.datetime(now.year, now.month, now.day)
    if re.search(r"\b(?:last night|yesterday)\b", t):
        return (midnight - dt.timedelta(days=1)).timestamp(), "since yesterday"
    if re.search(r"\b(?:today|tonight|this morning|this evening)\b", t):
        return midnight.timestamp(), "today"
    if re.search(r"\b(?:this month|past month|last month|last 30 days)\b", t):
        return (now - dt.timedelta(days=30)).timestamp(), "over the last thirty days"
    return (now - dt.timedelta(days=7)).timestamp(), "over the last seven days"


def slots_reminder_record(t: str) -> dict | None:
    """'Have I taken my supplements this week', 'did I wear my retainers last
    night' - only when the words name a reminder he actually has."""
    t = t or ""
    if not (_DID_I.search(t) and _DID_VERB.search(t)) or _SET_REQUEST.search(t):
        return None
    try:
        from tasks.scheduler import _content_words, scheduler
        want = _content_words(t)
        if not want:
            return None
        known = any(want & _content_words(r["text"]) for r in scheduler.list_pending())
        since, period = _record_since(t)
        if not known and not scheduler.history(t, since):
            return None                       # not one of his reminders: the model's
    except Exception:
        return None
    return {"q": t, "since": since, "period": period}


def say_reminder_record(slots: dict, _r: dict) -> str:
    try:
        from reminder_voice import _as_errand
        from tasks.scheduler import scheduler
        h = scheduler.history(slots.get("q", ""), float(slots.get("since") or 0))
    except Exception:
        return "I couldn't read the reminder record just now, sir."
    period = slots.get("period") or "over the last seven days"
    if not h:
        return (f"Nothing on record {period}, sir - I go by the Done on the reminder, "
                "or you telling me.")
    what = _as_errand(h["text"]) or "that reminder"
    what = what[0].upper() + what[1:]
    done, fired = int(h["done"]), int(h["fired"])
    if done == fired:
        return f"{what}: yes, sir - {done} of {fired} {period}, every one marked done."
    if done == 0:
        return f"{what}: none of the {fired} {period} were marked done, sir."
    missed = list(dict.fromkeys(h.get("missed_days") or []))
    if len(missed) > 1:
        tail = " - not on " + ", ".join(missed[:-1]) + " or " + missed[-1]
    elif missed:
        tail = " - not on " + missed[0]
    else:
        tail = ""
    return f"{what}: {done} of {fired} {period}, sir{tail}."


_SAID_DONE = re.compile(
    r"\b(?:i(?:'ve| have)?\s+(?:just\s+|already\s+|now\s+)?(?:took|taken|put|wore|worn|done|did|had)|"
    r"(?:are|is|they'?re|it'?s)\s+(?:in|on|done|taken)|done with|finished (?:with )?my|took (?:them|it|my))\b")


def slots_reminder_done(t: str) -> dict | None:
    """'I took my supplements', 'my retainers are in', 'done with my
    supplements' - while one of his reminders is open. A question, an order
    to set or cancel one, or nothing open: not this skill."""
    t = t or ""
    if "?" in t or _DID_I.search(t) or _SET_REQUEST.search(t) or not _SAID_DONE.search(t):
        return None
    if re.search(r"\b(?:remind|reminder|cancel|stop|remember that|note that)\b", t):
        return None
    try:
        from tasks.scheduler import _content_words, scheduler
        words = " ".join(sorted(_content_words(t)))
        if not scheduler.open_occurrences(words=words):
            return None
    except Exception:
        return None
    return {"words": words}


def say_reminder_done(slots: dict, _r: dict) -> str:
    try:
        from tasks.scheduler import scheduler
        occ = scheduler.mark_latest_done(within_s=3 * 3600, via="voice",
                                         words=str(slots.get("words") or ""))
    except Exception:
        occ = None
    return "Noted, sir." if occ else "Nothing was waiting on that, sir."


_VOL_UP = re.compile(r"\b(?:turn|crank|bump|pump)\s*(?:it|the volume|the sound)?\s*up\b|"
                     r"\b(?:louder|loud er|more volume|volume up|speak up)\b")
_VOL_DOWN = re.compile(r"\b(?:turn|bring|knock)\s*(?:it|the volume|the sound)?\s*down\b|"
                       r"\b(?:quieter|quiet down|softer|lower the volume|volume down|"
                       r"not so loud|too loud|keep it down)\b")
_VOL_STEP = re.compile(r"\b(?:a lot|a bit|a little|slightly|way)\b")


def slots_volume_rel(t: str) -> dict | None:
    up, down = bool(_VOL_UP.search(t)), bool(_VOL_DOWN.search(t))
    if up == down:
        return None                      # neither, or a contradictory both
    m = _VOL_STEP.search(t)
    step = 25 if m and m.group(0) in ("a lot", "way") else 8 if m else 15
    return {"direction": "up" if up else "down", "step": step}


def say_volume_rel(slots: dict, res: dict) -> str:
    if "error" in res:
        return "I couldn't change the volume."
    return f"{'Louder' if slots.get('direction') == 'up' else 'Quieter'}, now {res.get('volume_percent')} percent."


def say_desktop(_s: dict, res: dict) -> str:
    return "I couldn't do that." if "error" in res else "Desktop cleared."


def say_restore_win(_s: dict, res: dict) -> str:
    return "I couldn't do that." if "error" in res else "Windows are back."


_FIRST_TO_SECOND = [
    (r"\bmy\b", "your"), (r"\bmine\b", "yours"), (r"\bi am\b", "you are"),
    (r"\bi'm\b", "you're"), (r"\bi\b", "you"), (r"\bme\b", "you"),
    (r"\bmyself\b", "yourself"), (r"\bwe\b", "we"),
]


def _to_second_person(s: str) -> str:
    """Memories are stored in the user's own words ("my desk lamp is on the left");
    speaking that back verbatim sounds like JARVIS owns the lamp."""
    out = s.strip()
    for pat, rep in _FIRST_TO_SECOND:
        out = re.sub(pat, rep, out, flags=re.I)
    return out[0].upper() + out[1:] if out else out


from brain import mathskill as _mathskill
from tools import compare as _compare     # E.V. compare these two (2026-12-07)   # noqa: E402  (pure text, no cycle)
from brain import protocols as _protocols   # noqa: E402  (pure text, no cycle)


def _say_briefing() -> str:
    """Since he last spoke to JARVIS after a long gap — or the last twelve
    hours — from the delivery ledger. Told ONCE: what this reads out is marked
    consumed, so asking again a minute later gets "nothing new" rather than
    the same list, and what the greeting or the presence watcher already read
    back is not read a second time here."""
    from brain import persona
    try:
        from delivery import delivery
        fresh, told = delivery.catch_up()
    except Exception:
        fresh, told = [], []
    line = persona.briefing(fresh)
    if line:
        try:
            delivery.consume(fresh)
        except Exception:
            pass
        return line
    if persona.briefing(told):
        return "Nothing new since then, sir."
    return "Nothing while you were away, sir. All quiet."


def _say_protocols() -> str:
    from brain.router import brain           # lazy: router imports this module
    return _protocols.list_line(_protocols.taught(brain))


def say_recall(slots: dict, res: dict) -> str:
    """Answers from memory WITHOUT the LLM when one memory clearly matches —
    recall was the slowest thing he did (11 s to speak a sentence already on disk)."""
    if "error" in res:
        return "I couldn't search my memory."
    mems = res.get("memories") or []
    if not mems:
        return "I don't have anything about that."
    one = res.get("direct") or (mems[0]["content"] if len(mems) == 1 else None)
    if one:
        said = _to_second_person(one)
        said = said[0].lower() + said[1:]
        return f"You told me {said.rstrip('.')}."
    head = "; ".join(_to_second_person(m["content"]).rstrip(".") for m in mems[:3])
    return f"A few things: {head}."


_THANKS_BUT_DISMISSAL = re.compile(
    r"\bthat'?s (?:all|it|everything)\b|\bfor now\b|\bwe'?re (?:done|finished)\b|"
    r"\bgood ?night\b|\bnothing (?:else|more)\b|\bi'?m (?:done|good|set)\b|"
    r"\bsee you\b|\btalk (?:to you )?later\b|\bstand down\b|\bthat is all\b")


def slots_thanks(t: str) -> dict | None:
    """A courtesy is only a courtesy. "Thanks, that's all for now" is a DISMISSAL
    with a thank-you attached — adding this skill made it answer "Of course."
    and stay awake, which is a worse answer than the one it replaced."""
    return None if _THANKS_BUT_DISMISSAL.search(t) else {}


def say_thanks(_s: dict, _r: dict) -> str:
    """He used to hand a bare 'thank you' to the model, which once answered by
    repeating the user's own words back ('Thank you Jarvis, sir.')."""
    import random as _r2
    return _r2.choice(["Of course.", "My pleasure.", "Anytime.", "Of course, sir."])


def say_go_ahead(_s: dict, _r: dict) -> str:
    """He has announced a question, not asked one.

    "I have a question for you!" came back "Spiders have eight legs." - an answer
    to a question he had not asked yet, pulled out of nowhere. A person hearing
    someone wind up to ask something says "go ahead", and waits.
    """
    import random as _r3
    return _r3.choice(["Of course, sir.", "Go ahead, sir.", "Ask away, sir.",
                       "I'm listening, sir."])


def slots_story_time(t: str) -> dict | None:
    """'When was that reported' is this skill; 'and what year was it released'
    is a knowledge question about the thing just discussed (2026-09-06: a
    film's release year was answered "I don't have a time on that one").
    A dated FACT is refused here and goes to the model with the history."""
    if re.search(r"\b(?:year|released?|release|born|died|founded|invented|built|written|"
                 r"published|premiered|made|opened|discovered|launched)\b", t or "", re.I):
        return None
    return {}


def say_story_time(_s: dict, _r: dict) -> str:
    """"When was that?" about the thing he was just told.

    He asked it straight after an alert and got "That question came up earlier
    today." - the router had matched it to PROVENANCE, which answers "when did
    YOU learn this", so "that" resolved to his own question instead of the news.

    Two honesty rules here:
      * this reports when the story was PUBLISHED, not when the event happened.
        Those are different, often by hours, and claiming the second when only
        the first is known is exactly the kind of confident wrong answer that
        makes an assistant untrustworthy about news.
      * if the subject has gone stale, or was never a story, say so plainly and
        let provenance answer instead of guessing.
    """
    from lastseen import last_seen
    if last_seen.stale or not last_seen.links:
        return say_provenance(_s, _r)
    link = last_seen.links[0]
    title = str(link.get("title") or "").strip()
    src = str(link.get("source") or "").strip()
    age = link.get("age_minutes")
    when = str(link.get("when") or "").strip()

    if isinstance(age, (int, float)) and age >= 0:
        mins = int(age)
        if mins < 90:
            ago = f"about {max(1, mins)} minutes ago"
        elif mins < 48 * 60:
            hours = round(mins / 60)
            ago = "about an hour ago" if hours == 1 else f"about {hours} hours ago"
        else:
            ago = f"about {round(mins / 1440)} days ago"
    elif when:
        ago = when
    else:
        return (f"I don't have a time on that one, sir - only that {src} carried it."
                if src else "I don't have a time on that one, sir.")

    lead = f"That was published {ago}"
    if title:
        lead += f": {title.rstrip('.')}"
    return f"{lead}." + (f" That's {src}." if src else "")


def say_provenance(_s: dict, _r: dict) -> str:
    """He never volunteers sources (user's rule) — but must answer for them."""
    from brain.facts import facts as _facts
    f = _facts.last_served
    if not f:
        return "That came from my own reasoning this turn, not a stored fact."
    try:
        host = re.sub(r"^www\.", "", (f["sources"][0]["url"].split("/")[2]))
    except Exception:
        host = "the web"
    when = dt.date.fromtimestamp(f["verified_ts"]).strftime("%B %d")
    return f"From {host}, last verified {when}."


SKILLS: list[Skill] = [
    Skill("go_ahead", None, [
        "i have a question for you", "i have a question", "can i ask you something",
        "question for you", "quick question", "i want to ask you something",
        "got a question for you", "let me ask you something", "can i ask you a question",
        "i need to ask you something", "i wanted to ask you something"],
        # NOT "are you there" / "you awake" / "you around" - those are asking
        # whether he is PRESENT, which is wakeack's job, and adding them here
        # stole the phrase from it. Caught by tests/test_brain.py, which is
        # exactly the seed-collision risk a new skill carries.
        speak=say_go_ahead),
    Skill("story_time", None, [
        "when was that", "when did that happen", "when did this happen",
        "how long ago was that", "when was this", "what time did that happen",
        "how recent is that", "when did that come out", "how old is that story",
        "when was that reported"],
        slots=slots_story_time, speak=say_story_time),
    Skill("provenance", None, [
        "how do you know that", "what's your source", "where did you get that",
        "says who", "where did that come from", "what is your source for that",
        "how do you know this", "who told you that", "can you cite that"],
        speak=say_provenance),
    # Who he is, answered instantly and identically every time. Kept clear of
    # the recall skill's territory: "what do you know about me" is a request to
    # read the memory back and stays with recall; these ask for his NAME.
    Skill("whoami", None, [
        "who am i", "what is my name", "what's my name", "do you know who i am",
        "do you know my name", "say my name", "who do you think i am",
        "tell me my name", "who are you talking to"],
        speak=say_who_am_i),
    # Arithmetic, instantly. "What's 17 times 23" was a 17-second model round;
    # the parse in brain/mathskill.py answers it in a millisecond and refuses
    # anything that is not clearly a sum, so "volume to 50 percent" stays put.
    Skill("math", None, [
        "what's 17 times 23", "what is 12 plus 5", "what's 100 divided by 7",
        "what's 20 percent of 150", "what's the square root of 81", "what's 2 to the power of 10",
        "what's 9 squared", "calculate 7 times 8", "how much is 14 times 12",
        "what's 100 minus 37", "seventeen times twenty three", "half of 30",
        "what does 6 times 7 make", "what's 3 point 5 times 2",
        # spoken numbers, as dictation writes them ("What's ten plus ten?" fell
        # to the model on 2026-09-04 at 0.62)
        "what's ten plus ten", "what is five times six", "twelve minus four",
        "what's twenty divided by four", "ten plus ten",
        # unit conversions are arithmetic with a table (brain/units.py)
        "how many milliliters in a cup", "how many ounces in a pound",
        "convert 5 miles to kilometers", "what's 30 celsius in fahrenheit",
        "how many feet in a mile", "how many grams in an ounce",
        "convert 2 liters to gallons", "how many cups in a quart",
        "what's 70 fahrenheit in celsius", "10 kilometers in miles"],
        slots=_mathskill.slots, speak=_mathskill.say),
    # THE WORLD CLOCK. "What time is it in Tokyo" went to the model: 27 seconds,
    # two searches, a URL it made up, and the wrong answer (2026-09-17). A
    # clock is arithmetic.
    # WHAT HE CANNOT DO, SAID BEFORE THE MODEL CAN IMPROVISE. "Text my mom that
    # I'll be late" was refused by send_to_phone's guard, so the model called
    # the tool itself and said "Message sent" (2026-09-17 21:00). A reflex gets
    # there first, and says what he CAN do instead.
    # ARITHMETIC, NOT RECALL (2026-09-18): the model put Lima 1,200 km from
    # Santiago; the geocoder and a haversine put it at 2,450.
    Skill("distance_between", "distance_between", [
        "how far is boston from new york", "distance between london and paris",
        "how far apart are lima and santiago", "how far is it from chicago to denver",
        "what's the distance from tokyo to seoul", "how many miles from miami to atlanta",
        "how far is los angeles from san francisco", "distance from framingham to boston",
        "how far away is paris from berlin", "how many kilometers between madrid and lisbon"],
        slots=slots_distance_between, speak=say_distance_between),
    # NO TICKER TO QUOTE (2026-09-18): 'has openai stock been released' cost
    # 38 seconds of quoting Apple and asking Finnhub for OPENAI.
    Skill("private_stock", None, [
        "has openai stock been released", "can i buy openai stock", "is spacex publicly traded",
        "is openai on the stock market", "when is the spacex ipo", "does anthropic have a stock",
        "can you buy shares of stripe", "is discord a public company", "has spacex gone public yet",
        "what's the ticker symbol for openai"],
        slots=slots_private_stock, speak=say_private_stock),
    # "HOW CAN YOU IMPROVE?" IS A QUESTION ABOUT HIM, answered from his own
    # numbers and the known gaps - not "add adaptive learning" from the model
    # (2026-10-26).
    # RUN DIAGNOSTICS (E.V. checks his calibration, 2026-12-03). Every check
    # here is something that has really failed: the wake word turned away for
    # six days, the model on the wrong driver all night, the scanner deaf for
    # 21 hours. One spoken report, worst first.
    Skill("diagnostics", "_diagnostics", [
        "run diagnostics", "run a diagnostic", "run a full diagnostic", "run a systems check",
        "systems check", "do a systems check", "diagnose yourself", "check all systems",
        "are all your systems working", "full system check", "run a self test", "status of all systems",
        "check your calibration", "are you calibrated"],
        speak=say_diagnostics),
    Skill("self_assess", None, [
        "how can you improve", "how can i improve you", "what could you do better",
        "what are your weaknesses", "how are you doing lately", "what's not working for you",
        "what do you need from me", "how can we make you better", "what should we work on next",
        "how have you been performing", "give me a status report on yourself"],
        slots=lambda t: {}, speak=say_self_assess),
    # HIS PHONE, from the status its Shortcuts send (awareness, 2026-09-18)
    Skill("phone_status", None, [
        "how's my phone", "how is my phone doing", "what's my phone battery at",
        "how much battery does my phone have", "is my phone charging", "what's my phone at",
        "phone battery", "how's my phone battery"],
        slots=lambda t: {}, speak=say_phone_status),
    Skill("cannot", None, [
        "call mom", "call my mom", "call my dentist", "phone my sister", "ring my dad",
        "facetime my brother", "text my mom that i'll be late", "message my friend that i'm on my way",
        "send my professor an email", "email my teacher that i'm sick", "text dad",
        "order me a pizza", "order some food", "buy me a new mouse", "turn off the lights",
        "turn on the lights", "dim the lights", "set the thermostat to 70", "lock the front door"],
        slots=slots_cannot, speak=say_cannot),
    Skill("time_in", None, [
        "what time is it in tokyo", "what's the time in london", "time in los angeles",
        "what time is it in new york right now", "what time is it in paris", "current time in sydney",
        "what time is it in california", "what's the time in india"],
        slots=slots_time_in, speak=say_time_in),
    Skill("emergencies", "local_emergencies", [
        "any emergencies near me", "is anything happening nearby", "any emergencies i should know about",
        "anything dangerous going on around here", "is there an emergency nearby",
        "any alerts for my area"],
        speak=say_emergencies),
    # HIS POLICE SCANNER (scanner_desk.py, 2026-11-07). One internal tool,
    # `_scanner`, answers all six; every seed names the scanner, a town or a
    # radio call, so none of them can fold onto another skill's canon.
    Skill("scanner_now", "_scanner", [
        "what's on the scanner", "anything on the scanner", "what's the scanner saying",
        "anything going on on the scanner", "what's happening on the scanner", "any calls on the scanner",
        "check the scanner", "what's the scanner picking up", "anything on the police scanner",
        "is anything happening on the scanner", "what's the latest on the scanner"],
        fixed_args={"ask": "now"}, speak=say_scanner),
    Skill("scanner_town", "_scanner", [
        "what's happening in natick", "what's going on in sudbury", "anything happening in framingham",
        "any calls in wellesley", "what's going on over in marlborough", "anything going on in hudson right now",
        "what's happening in waltham tonight", "any police activity in acton", "is anything going on in maynard",
        "what's the scanner saying about newton", "anything happening in ashland",
        "what's going on in boston on the scanner"],
        slots=slots_scanner_town, fixed_args={"ask": "town"}, speak=say_scanner),
    Skill("scanner_last", "_scanner", [
        "what was that call", "what did they just say", "what was that on the scanner",
        "what did the scanner just say", "what was that radio call", "who was that on the radio",
        "what did dispatch just say", "what was that last call", "what did that call say",
        "who was that on the scanner"],
        fixed_args={"ask": "last"}, speak=say_scanner),
    Skill("scanner_summary", "_scanner", [
        "scanner summary", "what happened overnight on the scanner", "give me the scanner summary",
        "what did the scanner pick up overnight", "anything on the scanner last night",
        "summarize the scanner for me", "what happened on the scanner today", "what did i miss on the scanner"],
        fixed_args={"ask": "summary"}, speak=say_scanner),
    Skill("scanner_health", "_scanner", [
        "is the scanner working", "is the scanner on", "is the scanner connected",
        "check if the scanner is working", "is the police scanner running", "why isn't the scanner working",
        "how's the scanner doing", "is the scanner console running", "can you hear the scanner",
        "is the scanner audio okay"],
        fixed_args={"ask": "health"}, speak=say_scanner),
    Skill("scanner_doctor", "_scanner", [
        "what did the scan doctor change", "what did the scan doctor do", "scan doctor report",
        "what changes did the scan doctor make", "did the scan doctor change anything",
        "what did the scanner doctor recommend", "what did the scan optimizer change"],
        fixed_args={"ask": "doctor"}, speak=say_scanner),
    # 2026-11-08, 8:13 AM: "Okay when will you notify me about calls" went to
    # the model, which promised "right away when a new call comes in" - a rule
    # that does not exist, about alerts he treats as life and death. The
    # answer now comes from the desk's own settings (ScannerDesk._say_rules).
    Skill("scanner_rules", "_scanner", [
        "when will you notify me about calls", "when will you notify me about scanner calls",
        "what scanner calls do you send me", "how do scanner alerts work",
        "when do you alert me about calls on the scanner", "what calls will you notify me about",
        "what makes you send me a scanner alert", "how do you decide which scanner calls to send me",
        "which calls on the scanner will you tell me about", "when do scanner calls make a sound"],
        fixed_args={"ask": "rules"}, speak=say_scanner),
    # "tell me more" about the call he was just sent (2026-11-08); a bare
    # "tell me more" on his phone is routed by remote_telegram itself
    # EMERGENCY MODE (2026-11-13): local calls sound at once until he ends it
    Skill("scanner_loud", "_scanner", [
        "scanner emergency mode", "turn on scanner emergency mode", "scanner emergency mode on",
        "make the scanner alerts loud", "i want scanner alerts with sound", "make scanner notifications sound",
        "i want to hear every local scanner call", "don't keep scanner calls silent"],
        fixed_args={"ask": "loud"}, speak=say_scanner),
    Skill("scanner_quiet", "_scanner", [
        "scanner normal mode", "turn off scanner emergency mode", "scanner emergency mode off",
        "make the scanner alerts silent again", "stand down the scanner", "end scanner emergency mode",
        "scanner back to normal"],
        fixed_args={"ask": "quiet"}, speak=say_scanner),
    Skill("scanner_more", "_scanner", [
        "tell me more about that scanner call", "tell me more about that call", "what's going on with that call",
        "what's happening with that scanner call", "more about the scanner call", "give me more on that call",
        "what else do you know about that call", "any update on that scanner call", "any more on that call",
        "what's the latest on that scanner call"],
        fixed_args={"ask": "more"}, speak=say_scanner),
    Skill("note_take", "write_note", [
        "take a note", "take a note called groceries: milk and eggs", "take a note for me: the lab is due friday",
        "jot this down: call the registrar", "write this down: locker combination is on the card",
        "take a note: the midterm covers chapters one through five", "take a quick note: bring the charger"],
        slots=slots_note_take, speak=say_note_take),
    Skill("doc_read", "read_document", [
        "read me the document called outline", "read me my note called groceries",
        "what does the document called plan say", "read the spreadsheet called schedule",
        "read me the essay titled causes", "read me the doc called study plan"],
        slots=slots_doc_read, speak=say_doc_read),
    Skill("time", None, [
        "what time is it", "what's the time", "tell me the time", "do you have the time",
        "current time", "time check", "what time is it right now", "got the time",
        "what's the clock say", "time please", "whats the time now", "hey what time is it"],
        slots=slots_clock, speak=say_time),
    Skill("date", None, [
        "what's the date", "what day is it", "what is today's date", "what day is it today",
        "what's today", "date please", "which day is it", "what day of the week is it",
        "what is the date today", "tell me the date", "what's the day today",
        "what's the date next friday", "what date is this saturday", "what day is it tomorrow",
        "how many days until christmas", "how many days until halloween", "how many days till thanksgiving",
        "what's the date in ten days", "how many days until october 25th", "what's the date a week from today"],
        slots=slots_date, speak=say_date),
    # The camera. Three skills, not one, because "toggle" and "turn it off" mean
    # different things and he should not have to guess which word works. The
    # toggle seeds are his own phrasing: "toggle camera view mode".
    Skill("camera_toggle", "set_camera", [
        "toggle camera view mode", "toggle camera view", "toggle the camera",
        "camera view mode", "toggle camera mode", "switch camera view mode",
        "flip the camera view", "camera view"],
        speak=say_camera),
    # "open the camera" is HIS phrasing and it now lives here, but only because
    # _CANON was fixed first. Seeded while the rewrite was still active, these
    # became the literal string "open APP" and stole every "open spotify" at
    # cosine 1.000. The exclusion in _CANON (camera|webcam, alongside music) is
    # what makes them safe: they keep their own words instead of collapsing onto
    # the app-launching canon. Any new seed still goes through _norm() first —
    # if it comes back changed, it belongs to something else.
    # ---- the hologram (phase C) ------------------------------------------
    # ONE skill for every control rather than one per verb. The router picks a
    # skill by meaning, and "rotate it", "cut it in half" and "put it back" are
    # all the same meaning — do something to the thing on the stage. Splitting
    # them would have produced seed clusters so close together that
    # seed_collisions.py would rightly reject them; instead the sentence is
    # parsed by holo_angles, which is tested on its own.
    #
    # These seeds are safe only because _CANON was fixed first: "hide the
    # hologram" used to become "hide everything" and "open the hologram" became
    # "open APP". Seeding them before that would have handed every "open
    # spotify" to the hologram at cosine 1.000 — the camera's exact bug.
    Skill("holo_move", "holo_control", [
        "rotate it", "rotate the model", "turn it ninety degrees",
        "spin it round", "turn it upside down", "flip it over",
        "tip it forward", "tilt it back", "roll it over",
        "cut it in half", "give me a cross section", "show me the inside of it",
        # NOT a bare "make it bigger": the `ui` skill already owns that phrasing
        # and the collision gate rejected it. Taking it would have changed what
        # an existing sentence does depending on whether a model happened to be
        # up, which is worse than making him name the model.
        "zoom in on it", "zoom out a bit", "make the model bigger",
        "pull it apart", "explode the model", "show me it exploded",
        "put it back the way it was", "reset the model", "straighten it up",
        "show me the layers", "show me the toolpath", "show me how it prints",
        "back to the model", "hide the layers",
        # ONE PART OF IT - "zoom in on the helmet to see the helmet specs",
        # his own words; and the film's "lose the footpaths".
        # (NOT "focus on the helmet": the router folds every "focus on X"
        # onto the app switch, and `focus_window` hands a part name on to
        # the hologram itself. Nor "hide the helmet": that is the UI's
        # hide-all canon; `holo_control` reads it once it arrives.)
        "zoom in on the gauntlet", "highlight the helmet",
        "just the helmet", "show me the chest plate on its own",
        "isolate the left boot", "how big is the gauntlet",
        "lose the base plate", "take the gauntlet out of view",
        "put all the parts back", "show me the whole thing again",
        # carried across the stage
        "move it to the left a bit", "shift it to the right", "nudge it up a little",
        "move it down", "slide it over to the left",
        # before and after an edit: the previous mesh as a ghost
        "show me the before and after", "compare it with the old one",
        "what did it look like before", "show me the old one over it",
        "just the new one", "stop comparing",
        # Scrubbing the toolpath. Deliberately seeded separately from "show me
        # the layers": one turns the preview on, the other moves through it, and
        # the parser tells them apart by whether he named a layer.
        "show me layer fifty", "go to layer 20", "next layer", "the top layer",
        "back a layer", "show me the first layer",
        "fit it on the screen", "centre the model",
        # said and missed on 2026-09-04: the parser already knew "still" and
        # "spin" (holo_tools), the router had never heard the words
        "center it", "centre it", "put it in the middle", "stop spinning",
        "stop it from spinning", "hold it still", "spin it", "keep it turning",
        # named views: "show me the top" re-showed the model with its size
        # (2026-09-06); now it is a control like any other
        "show me the top", "show me the front", "let me see the back",
        "show me it from the side", "top view", "what does it look like from below"],
        slots=slots_holo_move, speak=say_holo_move),
    # MAKING one, as against showing one he already has. Every seed here names
    # the act of creation — "make", "create", "turn that into" — because
    # `holo_show` owns "show me the X" and the two must not blur: one is instant,
    # the other can be three minutes and asks first.
    Skill("holo_make", "make_hologram", [
        "make me a hologram of a dragon", "create a 3d model of that",
        "make a 3d model of this", "build me a model of a bracket",
        "turn that picture into a model", "make a model from this photo",
        "make me a keychain from this logo", "generate a 3d model of it",
        "print me a model of a gear", "design me a bracket",
        "make a 3d version of that",
        # the film's "vacuform a digital wireframe"
        "wireframe that", "give me a wireframe of that", "make a wireframe of this picture",
        # the possessive, and "now render me": "Render me Spiderman's mask"
        # fell to the model on 2026-09-06 and was answered with the arc reactor
        "render me spider man's mask", "render me iron man's helmet",
        "now render me a dragon", "render me the arc reactor",
        # Requests that name the OBJECT and not the format. He does not always
        # say "3d model"; "design me a stand" is the same ask, and without these
        # it sat at 0.69 and fell through to the model.
        "design me a stand", "make me a holder for it",
        "design a mount for my phone", "make me a case for it",
        # A PART WITH DIMENSIONS ON IT, which is what he actually says when the
        # point is printing something rather than looking at it. Every seed above
        # names an object abstractly ("a dragon", "a stand") or names the format
        # ("a 3d model of"), and none of them looks like "a plate 40 by 30 by 6
        # millimetres with a 5 millimetre hole".
        #
        # The consequence was not a near miss, it was the wrong skill: that
        # sentence contains "make", "hole" and a measurement, and holo_edit owns
        # "make the hole bigger" and "change the hole to 5 millimetres" — so
        # asking for a NEW plate was read as EDITING one. He asked for a plate,
        # waited thirty seconds, was told it was made, and never saw it.
        #
        # The signal that separates them is "a"/"me a" — a NEW thing — against
        # "the" — the thing already on the stage.
        # "CREATE ME A 3D IMAGE OF <thing>" — how he actually asks, and it had
        # NO reflex. It scored 0.84 for the IMAGES skill, because "image of X"
        # looks exactly like a picture search and "3d" is one small word; the
        # image extractor then declined the sentence, and the whole thing fell
        # to the model, which HAD make_hologram, thought for fourteen seconds
        # and answered "Sure." without calling it.
        "create me a 3d image of spider-man's spider emblem",
        "create me a three d image of the spider emblem on his suit",
        "make me a 3d image of the batman logo",
        "make me a 3d model of the spider-man emblem",
        "create a 3d model of a rubber duck",
        "create a 3d render of iron man's arc reactor",
        "make me a 3d render of the arc reactor",
        "make me a 3d print of the apple logo",
        "make me a plate 40 by 30 by 6 millimetres with a 5 millimetre hole",
        "make me a plate 50 by 50 by 4 mm",
        "make me a 20 millimetre cube",
        "make me a cube 30 mm on each side",
        "make me a spacer 12 millimetres tall",
        "make me a washer with a 5 mm hole",
        "make me a bracket 60 mm long with two holes",
        "make me a cylinder 20 millimetres across",
        "make me a tube 30 mm long",
        "print me a plate 40 by 40 by 3 millimetres",
        "i need a disc 25 mm across",
        "make me a block 20 by 20 by 10 millimetres",
        # "RENDER <NAME>" — the plainest way he asks, and it reached no skill.
        # "render a duck" scored 0.842 and worked; "render iron man mark 3"
        # scored 0.802 and fell through, because a proper noun with a number on
        # the end looks like neither a format request nor a generic object.
        # These are the shape of the sentence, across several kinds of subject,
        # so it is the PHRASING that carries rather than any one name.
        "render iron man mark 3",
        "render me iron man mark 3",
        "create iron man mark 3 in 3d",
        "render the arc reactor",
        "render me a mandalorian helmet",
        "render a chess knight",
        "render me a nintendo 2ds xl",
        "render a t rex skull",
        "render me a baseball in 3d"],
        slots=slots_holo_make, speak=say_holo_make),
    # ANOTHER DESIGN OF THE SAME THING. The design comes from the reference
    # PICTURE — a web image search — so "find another one" means the next usable
    # picture, not a new search. Without this it went to `search` at 1.00 and he
    # got a web search for the words "another design".
    # FINDING a model somebody already made, as against generating one. Nothing
    # here can sculpt armour — reconstruction gives a lump and OpenSCAD is a
    # solid modeller — so for a character, a helmet or a prop the honest answer
    # is the one a person would reach for: download the model someone spent
    # weeks on, and say whose it is.
    Skill("model_find", "find_3d_model", [
        # NOT the "find ..." phrasings as seeds: _CANON rewrites every "find X"
        # into "search the web for THING", so they canonicalise onto the search
        # skill's own form and the collision gate rightly refuses them.
        # slots_search declines an explicit model request instead.
        "download a model of the iron man mark 3",
        "is there a model of the batmobile i can print",
        "get me an stl of a stormtrooper helmet",
        "download a printable model of a mandalorian helmet",
        "get me a 3d model of the millennium falcon"],
        slots=slots_model_find, speak=say_model_find),
    Skill("holo_again", "another_design", [
        # NOT "find another design" / "find a similar design" as seeds: _CANON
        # rewrites "find X" into "search the web for THING", so they canonicalise
        # onto the search skill's own form and the collision gate rightly refuses
        # them. slots_search declines a subjectless "find another X" instead,
        # which is the more honest fix — there is nothing there to look up.
        "try a different design", "show me another version of that",
        "make it again from a different picture", "try another reference",
        "give me a different take on that", "another design please"],
        speak=say_holo_again),
    # THE WORKSPACE. His folder, his projects, and the notes that outlive the
    # conversation they were taken in.
    # NOT "open a new project": `_CANON` turns that into the same shape as
    # "open THING", and it took every "open X" in the suite at 1.00 — spotify,
    # notepad, the calculator. Every seed here names a PROJECT explicitly, so
    # canonicalisation has something distinctive left to hold on to.
    # NOT ONE OF THESE MAY BEGIN "start a" OR "open a". `_CANON` rewrites that
    # whole shape to `open APP`, which makes "start a new project" BYTE
    # IDENTICAL to "open spotify" — and it duly took every launch sentence in
    # the suite at 1.00 confidence: spotify, notepad, the calculator. Nine
    # regressions from one verb.
    #
    # Every seed below was checked through `_norm` and survives it unchanged.
    Skill("project_start", "start_project", [
        # added 2026-09-17 from the untested-phrasings battery
        "start a new project called robotics arm", "begin a new project named drone frame",
        "we're starting a new project",
        "this is a new project",
        "this should be its own project",
        "make a new project folder for this",
        "set this up as a new project",
        "create a new project folder for the arc reactor",
        "i want a new project for the spider-man suit",
        "start a new project for this",
        # the film's own line: "I'd like to open a new project file, index as
        # Mark II" (the open canon leaves "project" alone for this)
        "open a new project file, index as mark two",
        "new project file, index as arc reactor",
        "index this as a new project called the spider-man suit"],
        # THE NAME HE GAVE. Without this the reflex called the tool with no
        # name and "index as test bench" was answered "what should I call it,
        # sir?" (2026-09-06 18:38). No name in the sentence is still fine:
        # the tool asks.
        slots=slots_project_start,
        speak=None),
    # "PULL UP X" IS THE SENTENCE THAT HAS TO WORK, and it sits next to "show me
    # X", which must keep reaching the images panel. What separates them is that
    # a project is being NAMED, so these are all shaped around that.
    Skill("project_recall", "recall_project", [
        "pull up the spider-man suit",
        "pull up the arc reactor project",
        "where were we on the spider-man suit",
        "where were we on the arc reactor",
        "where did we get to on the suit",
        "what were we doing on the mark two",
        "bring back the arc reactor project",
        "what do we have on the spider-man suit",
        "remind me where we got to on that project"],
        speak=None),
    # ...and NOT "note that down" or "remember that for this build", which
    # canonicalise onto "remember that FACT" and took the `remember` skill's own
    # sentences. Both of these say "project" out loud.
    Skill("project_note", "project_note", [
        "write that down for the project",
        "add that to the project notes",
        "put that in the project log"],
        speak=None),
    # FILING the model on the stage into the open project. "File it under
    # the project" reached project_start (whose seed said "file this under a
    # NEW project") and asked for a name (2026-09-06 18:40).
    Skill("project_file", "file_in_project", [
        "file it under the project", "file that in the project",
        "put that in the project folder", "save it to the project",
        "keep that one in the project", "file the model in the project"],
        speak=None),
    Skill("project_list", "list_workspace", [
        "what projects do we have",
        "list my projects",
        "what's in the workspace"],
        speak=None),
    # "How's the suit going" is a PROJECT question, not a render-status one:
    # the render is a job of minutes, the project is a folder of weeks.
    Skill("project_status", "project_status", [
        # added 2026-09-17 from the untested-phrasings battery
        "what are we working on", "what's the current project", "what project is open",
        "how's the spider-man suit going",
        "how is the arc reactor project going",
        "where are we with the mark two project",
        "where are we with the arc reactor project",
        "what's the status of the suit project",
        "how far along is the arc reactor",
        "how far along is the suit project",
        "give me a status on the project",
        "how's the project coming along"],
        speak=None),
    # The film's "close the project file". Never deletes: archive moves it.
    Skill("project_close", "close_project", [
        "close the project",
        "close the project file",
        "we're done with this project for now",
        "put the arc reactor project away",
        "archive the spider-man suit project",
        "shelve the mark two project"],
        speak=None),
    Skill("render_stop", "cancel_render", [
        "stop the render", "cancel the model", "stop making that",
        "cancel that render", "don't bother making it",
        "stop building the model", "forget that model"],
        speak=say_render_stop),
    Skill("render_how", "render_status", [
        "how's the model coming along", "is that model done yet",
        "how much longer for the model", "how's that render going",
        "what's the render doing", "is it still rendering"],
        speak=say_render_how),
    # Hands. Armed by asking, never by a hologram appearing — this reads the
    # webcam continuously, and a camera that switches itself on is a surprise
    # nobody wants however good the reason.
    Skill("hands_on", "hand_control", [
        "let me move it with my hands", "turn on hand control",
        "i want to use my hands", "hand controls on",
        "let me grab it", "watch my hands", "enable gestures",
        "turn on hand view", "hand view on", "turn on hand controls", "toggle hand control"],
        fixed_args={"on": True}, speak=say_hands),
    Skill("hands_off", "hand_control", [
        "stop watching my hands", "turn off hand control",
        "hands off", "hand controls off", "stop the gestures",
        "i'm done with my hands"],
        fixed_args={"on": False}, speak=say_hands),
    Skill("holo_show", "show_hologram", [
        # added 2026-09-17 from the untested-phrasings battery
        "show me the bracket", "bring the bracket back up", "put the phone stand back on the stage",
        "show me that as a hologram", "project that as a hologram",
        "put it up as a hologram", "show me the hologram",
        "bring up the hologram", "open the hologram",
        "let me see it in 3d", "show me a 3d view of it",
        "project the bracket", "put the part up in 3d",
        # the film's "throw it up"
        "throw it up", "throw that up on the stage", "put it up on the stage"],
        slots=slots_holo_show, speak=say_holo_show),
    # "FABRICATE IT." The slicer had no voice path at all: bare "slice it"
    # is the clarify question (a cross-section or the printer?), and these
    # are the sentences that can only mean the printer. No path: the model
    # on the stage.
    Skill("holo_slice", "slice_part", [
        "fabricate it", "get it ready for the printer", "prepare it for printing",
        "slice it for the printer", "generate the g-code for it",
        "slice the model for printing", "get the print file ready"],
        fixed_args={"stl_path": ""}, speak=None),
    Skill("holo_hide", "hide_hologram", [
        "hide the hologram", "take the hologram down", "close the hologram",
        "put the hologram away", "get rid of the hologram",
        # his own words for it; without them "remove the render" was
        # render_stop at 0.90 - cancelling a job that had finished
        "remove the render", "remove the rendering", "take the render down",
        "clear the render off the stage",
        "turn the hologram off", "stop projecting that"],
        speak=lambda s, r: "Taking it down, sir."),
    # THE TEST AFTER THE BUILD (E.V., 2026-12-03). Every finished render ends
    # with "say test it for a print test"; this is that. No printer here, so it
    # is the printability check plus the slicer's time and filament, and it
    # says that is as far as the test goes.
    Skill("print_test", "_print_test", [
        "test it", "run a print test", "run the print test", "do a print test",
        "test the part", "test the model", "put it through a test", "run the test on it",
        "test that", "test print it", "give it a test", "run a test print"],
        slots=slots_holo_check, speak=say_holo_check),
    # The lab notebook: what failed, and why.
    Skill("lab_log", "_lab_log", [
        "what's failed so far", "what failed in the lab", "show me the failure log",
        "read the lab log", "what's in the lab notebook", "what failed recently",
        "any failed builds", "which renders failed", "read me the failure log",
        "what didn't work in the lab"],
        speak=lambda _s, r: str(r.get("spoken") or r.get("error") or "I couldn't read the notebook, sir.")),
    Skill("holo_check", "inspect_part", [
        "will it print", "will that print", "can you print that",
        "is it printable", "check if it will print",
        "does it fit on the bed", "will it fit the printer",
        "check that part", "check the model for problems",
        "are there any overhangs", "will it need supports",
        "how thick are the walls"],
        slots=slots_holo_check, speak=say_holo_check),
    # Editing the REAL part, as against moving the view. The seeds are all
    # phrased as changes to a dimension, because that is the only thing this can
    # actually do — it rewrites a parameter in the OpenSCAD source and
    # re-renders. "Make it bigger" is deliberately absent: it belongs to the
    # view (and to the `ui` skill), and silently resizing a part he is about to
    # print because he leaned at the screen would be the worst bug in the app.
    Skill("holo_edit", "edit_part", [
        "make the hole bigger", "make the holes smaller",
        "make it taller", "make it thicker", "make it thinner",
        "make the wall thicker", "round off the corners",
        "add a fillet to the edges", "move the hole over",
        "change the hole to 5 millimetres", "make the base wider",
        "give it a chamfer",
        # additive and subtractive, the way he actually talks to it
        "add a lid to it", "add a handle on the side", "put a hook on the back",
        # (not "mounting TABS": "tab" is the HUD's panel canon)
        "add mounting lugs", "cut a slot in the base", "hollow it out",
        "get rid of the handle", "lose the holes", "remove the lid",
        "take the rim off", "add a second hole next to the first"],
        slots=slots_holo_edit, speak=say_holo_edit),
    # "Return home" was reaching holo_revert@0.87 - undoing an EDIT rather than
    # resetting the VIEW. His own words, so they belong here.
    Skill("holo_home", "holo_control", [
        "return home", "go home", "back to the start",
        "back to how it was at the beginning", "original position",
        "default view", "straighten it back up"],
        fixed_args={"action": "reset"}, speak=None),
    Skill("holo_revert", "revert_part", [
        "put the old version back", "undo that change", "revert the part",
        "go back to the previous version", "undo the edit",
        "i liked the old one better"],
        speak=say_holo_revert),
    Skill("camera_on", "set_camera", [
        "turn the camera on", "show me the camera", "camera on",
        "turn on the webcam", "pull up the camera", "put the camera up",
        "let me see the camera", "show me the webcam",
        "i want to see the camera", "let me see myself",
        "open the camera", "open the webcam", "bring up the camera"],
        fixed_args={"on": True}, speak=say_camera),
    Skill("camera_off", "set_camera", [
        "turn the camera off", "camera off", "turn off the webcam",
        "shut the camera off", "stop the camera", "put the camera away",
        "i'm done with the camera", "switch the camera off",
        "close the camera", "close the webcam"],
        fixed_args={"on": False}, speak=say_camera),
    Skill("look_at", "look", [
        # "look at this" is deliberately ABSENT: the `screen` skill owns it, and
        # at a desk "look at this" means the monitor far more often than the
        # webcam. The seed-collision gate caught it; camera phrasings here all
        # name the camera or ask what is in FRONT of him.
        "what do you see", "what can you see", "look through the camera",
        "what's in front of you", "what am i holding", "what's on the camera",
        "tell me what you see through the camera", "describe what you see",
        "what do you see right now", "look and tell me what's there"],
        speak=say_look),
    # "remember my face" IS a seed on face_learn below, and the guard on
    # slots_remember stays as the second line of defence. The guard alone was not
    # enough and the live build proved it: the memory skill refused the phrasing
    # exactly as designed, but _CANON had already rewritten the words "my face"
    # out of existence, so the fallthrough re-classified a sentence that no longer
    # mentioned a face, found nothing above threshold, and returned None. He would
    # have said "remember my face" and been answered with silence. The rewrite is
    # excluded now; the words survive, and the seed can do its job.
    Skill("fingers", "count_fingers", [
        "how many fingers am i holding up", "how many fingers do you see",
        "count my fingers", "how many fingers is this",
        "how many fingers am i holding", "how many fingers am i showing you",
        "tell me how many fingers i have up"],
        speak=say_fingers),
    Skill("face_learn", "learn_face", [
        "learn my face", "learn what i look like", "memorize my face",
        "study my face", "learn my face so you know me",
        "remember my face", "remember what i look like",
        # NOT "teach yourself my face": _CANON folds "teach you..." onto the
        # teach-a-command skill and the collision gate rejected it.
        "learn to recognize me", "learn to recognize my face",
        "get to know my face"],
        speak=say_learn_face),
    Skill("face_forget", "forget_face", [
        "forget my face", "delete my face", "forget what i look like",
        "delete my face profile", "erase my face"],
        speak=say_forget_face),
    Skill("camera_sees", "camera_status", [
        "can you see me", "do you see me", "am i on camera",
        "can you see anything", "what do you see on the camera",
        "is anyone there", "do you see anyone", "can you see my face"],
        speak=say_camera_sees),
    Skill("volume_set", "set_volume", [
        "set the volume to 50 percent", "volume 30", "turn the volume to 40",
        "set volume at 70 percent", "make the volume 20", "change the volume to 80",
        "volume to sixty", "turn it up to 90", "turn it down to 25", "put the volume at 10",
        "set system volume to 45 percent", "lower the volume to 15",
        "set my volume to fifty percent", "set my volume to 50", "my volume to sixty"],
        slots=slots_volume, speak=say_volume),
    Skill("mute", "set_mute", [
        "mute", "mute the sound", "mute the audio", "silence the speakers", "mute everything",
        "shut the sound off", "turn the sound off", "kill the audio", "mute the pc"],
        slots=lambda t: {"muted": True}, speak=say_mute),
    Skill("unmute", "set_mute", [
        "unmute", "unmute the sound", "sound back on", "turn the sound back on",
        "unmute the speakers", "bring the audio back", "unmute the pc"],
        slots=lambda t: {"muted": False}, speak=say_mute),
    Skill("open_app", "open_application", [
        "open spotify", "launch chrome", "start notepad", "open the calculator",
        "fire up steam", "open vs code", "bring up task manager", "launch discord",
        "open file explorer", "start brave", "open settings", "put on spotify",
        "can you open notepad", "open up chrome for me", "run terminal"],
        slots=slots_app, speak=say_open, speak_first=True),
    Skill("close_app", "close_application", [
        "close notepad", "quit spotify", "close chrome", "exit steam", "kill discord",
        "shut down notepad", "close the calculator", "close brave", "quit vs code",
        "can you close notepad", "close task manager"],
        slots=slots_app, speak=say_close),
    Skill("grid_shot", "screenshot_grid", [
        # the remote-control capture: a labelled A1..F8 overlay to click by name
        "take a grid screenshot", "screenshot with the grid", "send me a grid screenshot",
        "take a screenshot with the click grid on it", "grid screenshot",
        "screenshot with the click grid", "show me the screen with the grid",
        "screenshot the screen with a grid so i can click"],
        slots=lambda t: {}, speak=lambda _s, r: (
            "I couldn't take that." if "error" in r else
            'There you are. Say a cell, like "click C4".')),
    Skill("screenshot", "take_screenshot", [
        "take a screenshot", "screenshot", "capture the screen", "grab a screenshot",
        "take a screenshot and save it to my desktop", "screenshot to my documents folder",
        "take a screen capture", "snap a screenshot", "take a screenshot of my screen",
        "save a screenshot to downloads", "take a screenshot called bug report"],
        slots=slots_screenshot, speak=say_screenshot),
    Skill("search", "web_search", [
        "search the web for the best mini pc", "look up the population of tokyo",
        "google the latest nvidia drivers", "search for cheap flights to denver",
        "find me reviews of the logitech c920", "search online for python tutorials",
        "look up who won the game last night", "web search for ryzen 8845hs benchmarks",
        "search the web for spider man release date", "research local llm benchmarks"],
        slots=slots_search, llm_after=True),
    # Something to WATCH goes to his own browser, not into the side panel. He
    # asked for a YouTube video and got a recited URL he then had to open
    # himself: "Any media searches should be done in my actual brave app."
    # Deliberately ahead of `search`, and slots_video refuses a bare "play the
    # video" so media CONTROL still reaches media_pause.
    # NOT "put on some jazz" or "play some music on spotify": the first
    # canonicalizes to "open APP" and clashes with open_app, the second is
    # media_pause's territory. Play/pause stays a control; this is a search.
    # MUSIC IS SPOTIFY, not the media key. "Play some music" pressed
    # play/pause, which goes to whatever app owns the media session — a paused
    # YouTube tab — so he asked for music and got a video. Ahead of the media
    # controls, which keep every sentence that names what is already playing.
    Skill("music_play", "play_music", [
        "play some music", "put some music on", "play music",
        "put music on", "i want some music", "play me some music",
        "let's have some music", "music please"],
        speak=None),
    Skill("video", "play_media", [
        # added 2026-09-17 from the untested-phrasings battery
        "search youtube for calculus derivatives", "find a youtube video explaining mitosis",
        "find me a youtube video of someone playing iron man",
        "find me a video of a rocket launch", "pull up a video about black holes",
        "play a video of northern lights", "search youtube for guitar lessons",
        "find the trailer for dune", "watch a clip of the moon landing",
        "find me gameplay of elden ring", "youtube lofi beats",
        "find me a video about how engines work"],
        slots=slots_video, speak=say_video, speak_first=True),
    # The escape hatch, and only that. Pictures and search results live in the
    # HUD because the thing being built is an operating system, not a launcher —
    # they leave it only when he names the browser.
    Skill("browser_search", "search_in_browser", [
        "show me iron man in my browser", "look that up in my browser",
        "show me pictures of a nebula in my browser",
        "open a search for the best mini pc in my browser",
        "look up elden ring in brave", "show me images of mars in brave",
        "find the best mini pc in my browser"],
        slots=slots_browser_search, speak=say_browser_search, speak_first=True),
    # DRAWING one. Twenty seconds of his own machine, so `generate_image` asks
    # first, exactly as a render does.
    Skill("image_make", "generate_image", [
        # added 2026-09-17 from the untested-phrasings battery
        "make me a logo for my robotics club", "design a poster for the bake sale", "create an icon of a rocket",
        "draw me a picture of a lighthouse",
        "draw a picture of an owl in a storm",
        "make me a picture of a red sports car",
        "generate an image of a mountain at sunrise",
        "create an illustration of a robot",
        "paint me a picture of the sea",
        "make me a poster for the science fair",
        "draw an icon of a paper aeroplane",
        "generate a wallpaper of a nebula",
        "sketch me a picture of a castle"],
        slots=slots_image_make, speak=None),
    Skill("images", "show_images", [
        "show me a picture of spider-man", "show me pictures of a nebula",
        "find me a photo of a golden retriever", "pull up images of the eiffel tower",
        "show me some pictures of worms", "show me an image of a black hole",
        "get me pictures of the northern lights", "display photos of mount everest",
        "show me a pic of iron man", "bring up pictures of a lamborghini",
        # bare forms — no media noun, or a spoken count ("show me iron man").
        # NOT "show me spiderman pictures": trailing "pictures" canonicalizes into
        # the Pictures-FOLDER pattern and clashes with the folder skill.
        "show me iron man", "show me the aurora borealis", "show me 5 images of spiderman",
        "show me three pictures of puppies"],
        slots=slots_images, speak=say_images),
    Skill("screen", "analyze_screen", [
        "look at my screen", "what's on my screen", "take a look at my screen",
        "what do you see on my screen", "describe my screen", "what am i looking at",
        "can you see my screen", "what's on the screen right now", "look at this",
        "tell me what you see on screen", "what's wrong with this screen"],
        speak=say_screen, llm_after=True),
    Skill("reminder", "set_reminder", [
        # added 2026-09-17 from the untested-phrasings battery
        "set an alarm for 7 am", "wake me up at six thirty tomorrow", "set a timer for ten minutes", "set an alarm for six in the morning",
        "remind me in 10 minutes to stretch", "set a reminder for 5 pm to call mom",
        "remind me in an hour to check the oven", "remind me at 9 to take my meds",
        "set a reminder in 20 minutes to drink water", "remind me in two hours to leave",
        "reminder at 3 pm to join the meeting", "remind me in 15 minutes that the laundry is done",
        "remind me at 7:30 pm to feed the cat",
        # repeating ones, the way they arrive from a phone voice note
        "set a reminder every day for seven pm to make sure i take my supplements",
        "remind me every day at 7 pm to take my supplements",
        "set a daily reminder at 8 am to take my vitamins",
        "every night at 10 remind me to wear my retainers",
        "remind me every weekday at 9 to check the calendar"],
        slots=slots_reminder_any, speak=say_reminder),
    Skill("remember", "remember_fact", [
        "remember that i drink my coffee black", "remember my favorite color is blue",
        "remember that my wifi password is on the fridge", "remember i park in spot 12",
        "remember that my dentist is doctor lee", "note that i prefer short answers",
        "remember my sister's birthday is in june", "keep in mind that i work from home on fridays"],
        slots=slots_remember, speak=say_remember),
    Skill("stats", "get_system_stats", [
        "how's the system doing", "how much ram am i using", "what's my cpu usage",
        "system status", "how is the pc doing", "check system resources",
        "how much memory is free", "what's the cpu at", "give me a system report",
        "how much disk space do i have",
        # the film's phrasing, his on 2026-09-04
        # ("systems check" moved to diagnostics 2026-12-03: the full E.V. check
        # includes these readings and the things that have actually failed)
        "what are the systems", "how are the systems",
        "systems status",
        # a PERIOD: the readings history answers, with a baseline or an honest
        # "nothing earlier to compare against yet"
        "has memory been climbing", "how has memory been this week", "how has the cpu been today",
        "is memory getting worse", "has ram been high lately", "how has disk space been this week",
        "what has memory been like today", "is the cpu trending up", "how's memory been over the week",
        "has the battery been draining faster lately"],
        slots=slots_stats, speak=say_stats),
    Skill("been_doing", None, [
        "what have i been doing today", "what have i been working on today", "where has my day gone",
        "what have i been doing", "what have i been up to", "what did i do today",
        "what have i spent my day on", "what have i been doing this afternoon",
        "what was i doing this morning", "what have i been working on", "where did my day go",
        "what have i been in all day", "what have i been doing for the last hour"],
        slots=slots_been_doing, speak=say_been_doing),
    Skill("windows", "list_windows", [
        "what windows are open", "what do i have open", "list my open windows",
        "what apps are running", "which windows are open right now", "what's open",
        "show me what's open", "what programs are open"],
        speak=say_windows),
    Skill("media_pause", "media_control", [
        "pause", "pause the music", "pause playback", "play", "resume the music", "play the music",
        # NOT "put on some music": "put on" canonicalizes to the open-APP form and
        # clashes with open_app; slots_app rejects music-words so it falls to the LLM.
        "pause spotify", "resume playback", "unpause", "pause that", "play pause",
        # "PLAY SOME MUSIC" IS NOT HERE ANY MORE. It was, and it pressed the
        # Windows play/pause key — which goes to whatever app holds the media
        # session, so he asked for music and a paused YouTube tab started
        # playing. This skill keeps the sentences about what is ALREADY
        # playing; starting music from nothing is music_play, which opens
        # Spotify first so the key lands somewhere sensible.
        # "play/pause the video" is a CONTROL, and was scoring 0.78 — under the
        # threshold, so it fell to the model and cost a round trip for a button
        # press. Seeded here it is also the guard that stops the video-search
        # skill taking it: slots_video refuses a bare noun, this owns it outright.
        "play the video", "pause the video"],
        fixed_args={"action": "play_pause"}, speak=say_media),
    # TURN THAT OFF (E.V., 2026-12-03). The play/pause key is a TOGGLE: said
    # to a video he had already paused, "stop the video" started it again.
    # This one listens first and only presses the key when something is
    # actually making sound.
    Skill("media_stop", "media_stop", [
        "turn that off", "turn off the video", "turn the video off", "stop the video",
        "shut that video off", "kill the video", "turn that video off", "stop that video",
        "switch off the video", "turn off whatever's playing", "stop whatever's playing",
        "shut that off"],
        slots=slots_media_stop, speak=say_media_stop),
    Skill("media_next", "media_control", [
        "next song", "skip this song", "next track", "skip", "play the next one", "skip this track"],
        fixed_args={"action": "next"}, speak=say_media),
    Skill("media_previous", "media_control", [
        "previous song", "go back a song", "previous track", "play the last song again", "back one track"],
        fixed_args={"action": "previous"}, speak=say_media),
    Skill("clipboard", "get_clipboard", [
        "what's on my clipboard", "read my clipboard", "what did i copy", "what's in the clipboard",
        "read me what i just copied", "show me my clipboard"],
        speak=say_clipboard),
    # WORKING ON "THIS": the clipboard, or the Word selection when there is
    # one (tools/text_tools.py). The tool still calls the model to do the
    # work, so the reflex saves only the tool-selection round trip - about a
    # second, on phrases he will use often. `speak=None`: the tool's own short
    # confirmation is the line; the text itself is never read back.
    # Deliberately "this"/"that"/"it": a bare "proofread my essay" is the open
    # document, and "translate hello to spanish" (a general seed) has no
    # "this" in it. "what does this say" stays the SCREEN'S.
    Skill("proofread", "proofread_clipboard", [
        "proofread this", "fix this", "tidy this up", "proofread that",
        "fix the spelling in this", "check this for typos", "correct this",
        "proofread what i copied", "fix the grammar in that", "spell check this",
        "clean this up for me", "fix this up"],
        slots=slots_this, speak=None),
    Skill("rewrite", "rewrite_clipboard", [
        "rewrite this to be more formal", "rewrite this to be friendlier",
        "make this sound more professional", "make this shorter", "rewrite this",
        "make this clearer", "simplify this", "rewrite that so it's more polite",
        "make this more casual", "rephrase this", "reword this",
        "make this sound less angry"],
        slots=slots_rewrite, speak=None),
    Skill("summarise", "summarise_clipboard", [
        "summarise this", "summarize this", "give me the gist of this",
        "sum this up", "summarise what i copied", "tl;dr this",
        "give me the short version of this", "summarise that for me",
        "what's the gist of this", "boil this down",
        "give me the gist of what's on my clipboard", "what's the gist of what i copied",
        "summarise what i just copied"],
        slots=slots_this, speak=None),
    Skill("translate", "translate_clipboard", [
        "translate this into spanish", "translate this to french",
        "translate what i copied into german", "put this in italian",
        "translate that into japanese", "translate this into english",
        "say this in portuguese", "turn this into spanish",
        "translate this to mandarin", "translate it into korean"],
        slots=slots_translate, speak=None),
    # WORKING IN THE DOCUMENT HE ALREADY HAS OPEN. Deliberately naming the
    # document or the sheet: a bare "what does this say" is the SCREEN, and
    # `look at this` belongs to that skill. These say which thing they mean.
    Skill("office_read", "read_open_document", [
        "what does this document say", "read my document",
        "read what i've got open", "what's in this spreadsheet",
        "read this sheet to me", "what's in the sheet",
        "read the document i'm working on", "what have i written so far",
        "read back what i've written", "what does my essay say so far",
        "look at what i'm working on"],
        speak=None),
    Skill("office_selection", "read_open_document", [
        # added 2026-09-17 from the untested-phrasings battery
        "what does this cell say", "what's in this cell",
        "read what i've highlighted", "what have i selected",
        "read the selection", "what's highlighted", "read this bit",
        "what does the highlighted part say"],
        fixed_args={"selection_only": True}, speak=None),
    # "WORK WITH ME." The window shrinks to the corner and stays out of his
    # way while he writes. Deliberately not "hide yourself" (that is the UI's
    # dismissal) and not "go to sleep" (that stops listening) - companion mode
    # is the opposite of both: smaller, and MORE attentive.
    Skill("companion_on", "companion_mode", [
        # added 2026-09-17 from the untested-phrasings battery
        "help me with this essay", "help me with my homework", "get out of my way",
        "help me with this excel sheet", "help me with this spreadsheet",
        "help me out on this excel sheet", "i'm working on a word document, help me with this",
        "work with me on this document", "work with me on this",
        "work alongside me", "get out of my way but stay with me",
        "shrink down into the corner", "go into the corner and help me",
        "minimise into the corner", "companion mode",
        "i'm writing an essay, work with me", "help me write this"],
        fixed_args={"on": True}, speak=None),
    Skill("companion_off", "companion_mode", [
        # added 2026-09-17 from the untested-phrasings battery
        "take the full screen again", "be full screen again", "come back to the full window",
        "go back to full screen", "go back to full size",
        # NOT "go back to full screen": the `switch to APP` canon eats every
        # "go back to X" and this collided head-on with the app switcher.
        "come out of the corner", "come back to full size",
        "full screen again", "full window again",
        "out of companion mode", "take the whole screen again",
        "you can come back now"],
        fixed_args={"on": False}, speak=None),
    Skill("office_what", "office_status", [
        "what am i working on", "what have i got open in word",
        "what document is open", "what workbook is open",
        "what spreadsheet am i in", "which sheet am i on",
        "am i in word or excel"],
        speak=None),
    Skill("open_site", "open_url", [
        # added 2026-09-17 from the untested-phrasings battery
        "go to youtube", "take me to reddit", "go to netflix", "head over to youtube",
        "open youtube.com", "go to wikipedia.org", "pull up amazon.com", "open the website reddit.com",
        "take me to github.com", "open up netflix.com", "go to the website espn.com", "load bbc.com",
        "bring up espn.com", "open twitch.tv for me"],
        slots=slots_site, speak=say_site, speak_first=True),
    # NAMING A PLACE IS AN INSTRUCTION ABOUT WHERE. Ahead of `search` and of
    # `news`, both of which were claiming these: "look at reddit and tell me
    # what's trending" was answered "did you mean news, sir?" twice.
    # NAMING THE SITE IS THE INSTRUCTION TO SHOW IT (his rule, 2026-09-22):
    # the site's own results open in HIS browser at once and he hears the
    # top of the list. The night before, this went to the hidden browser and
    # "can you show me?" opened another hidden page.
    Skill("site_browse", "find_on_site", [
        "find me the best mini pc for ai work on amazon",
        "can you please find me a tower fan and heater on amazon",
        "find me a usb c hub on amazon", "find a mechanical keyboard on best buy",
        "look for a used graphics card on ebay", "find me a standing desk on walmart",
        "find a ryzen mini pc on micro center",
        "look at reddit and tell me what's trending",
        "check amazon for a usb microphone",
        "search amazon for a 3d printer",
        "what's trending on reddit",
        "look for a mandalorian helmet on thingiverse",
        "find that on github",
        "look it up on wikipedia",
        "check ebay for a graphics card",
        "browse printables for an arc reactor"],
        slots=slots_site_find, speak=say_site_find, speak_first=True),
    Skill("read_site", "browser_open", [
        "open example.com and tell me what the page says", "read me what's on wikipedia.org",
        "go to bbc.com and summarize the headlines", "what does example.com say",
        "look at reddit.com and tell me what's trending", "check espn.com and tell me the scores",
        "read the page at python.org", "pull up github.com and tell me what you see"],
        slots=slots_site, llm_after=True),
    Skill("folder", "list_folder", [
        "open my downloads folder", "show me my desktop", "show my documents", "open downloads",
        "what's in my downloads", "show me my pictures", "open the documents folder", "what's on my desktop",
        "list my downloads", "show me the files on my desktop", "browse my documents", "go to my downloads"],
        slots=slots_folder, speak=say_folder),
    Skill("volume_rel", "adjust_volume", [
        # relative volume — nobody speaks in percentages
        "turn it up", "turn it down", "turn the volume up", "turn the volume down",
        "a bit louder", "a little quieter", "be quieter", "too loud", "keep it down",
        "louder please", "quiet down", "turn it down a bit", "crank it up"],
        slots=slots_volume_rel, speak=say_volume_rel),
    Skill("show_desktop", "show_desktop", [
        # NOT "show me my desktop" (that means the Desktop FOLDER, and always has)
        # and NOT "hide all my windows"/"clear my screen" (they canonicalize onto
        # the ui skill's "hide everything", which dismisses the HUD stage).
        "minimize everything", "minimize all my windows", "minimize all windows",
        "get everything out of the way", "minimize my windows",
        "minimize all the windows on my screen"],
        slots=lambda t: {}, speak=say_desktop),
    Skill("restore_windows", "restore_windows", [
        "bring my windows back", "restore my windows", "undo that minimize",
        "put the windows back", "unminimize everything"],
        slots=lambda t: {}, speak=say_restore_win),
    Skill("unremind", "cancel_reminders_matching", [
        # added 2026-09-17 from the untested-phrasings battery
        "cancel my stretch reminder", "delete the homework reminder", "cancel the reminder about laundry",
        # NOT "clear my reminders" (canonicalizes onto the ui skill's "hide
        # everything") and NOT "no more reminders" (collides with corrections).
        "don't remind me to stretch anymore", "stop reminding me to stretch",
        "cancel my reminders", "cancel all my reminders",
        "stop reminding me about the laundry", "delete my reminders",
        "don't remind me about that anymore", "stop the reminders",
        "turn off my reminders"],
        slots=slots_unremind, speak=say_unremind),
    Skill("reminders", "list_reminders", [
        "what reminders do i have", "list my reminders", "what am i being reminded about",
        "do i have any reminders", "show me my reminders", "what's on my reminder list",
        "what reminders are set"],
        slots=slots_reminders, speak=say_reminders),
    # WHAT HE DID ABOUT THEM (2026-11-07), from the record each reminder
    # leaves: the Telegram "Done", a typed "done", or saying so to him.
    Skill("reminder_record", None, [
        "have i taken my supplements this week", "did i take my supplements today",
        "did i wear my retainers last night", "have i been taking my supplements",
        "how many times did i take my supplements this week", "did i skip my supplements this week",
        "have i worn my retainers every night this week", "did i miss my supplements",
        "have i been wearing my retainers", "how often have i taken my supplements"],
        slots=slots_reminder_record, speak=say_reminder_record),
    Skill("reminder_done", None, [
        "i took my supplements", "i've taken my supplements", "i put my retainers in",
        "my retainers are in", "i just took my supplements", "done with my supplements",
        "i already took them", "retainers are in", "i've put my retainers in",
        "took my supplements"],
        slots=slots_reminder_done, speak=say_reminder_done),
    # HIS PHONE. The watch, the calendar and the Reminders app, answered
    # from what the phone last sent (tools/health.py, tools/phone.py) -
    # reflexes, so "how's my heart rate" is a third of a second and not a
    # trip through the model. The to-do list is worded without "reminders":
    # that word is JARVIS's own reminders, the skill above.
    # HOW AM I DOING (E.V., 2026-12-03): today's watch readings against his
    # own 30-day normal; "how did i sleep" stays the plain reading.
    # E.V. STEPS 3b-6 (2026-12-07). Focus mode, compare these two, the
    # workstation view, company, "do you recognise me", the webcam pulse
    # estimate, and the screen/room clock. Each tool says its own words.
    Skill("focus_on", "_focus_on", [
        "focus mode", "turn on focus mode", "start focus mode", "i need to focus",
        "focus for forty five minutes", "focus for an hour", "hold my notifications",
        "hold my messages", "do not disturb", "don't disturb me", "no interruptions please",
        "i need to concentrate", "deep work mode", "hold everything for an hour"],
        slots=lambda t: ({"minutes": focus_minutes(t)} if focus_minutes(t) else {}),
        speak=_tool_words),
    Skill("focus_off", "_focus_off", [
        "disengage", "end focus mode", "turn off focus mode", "stop focus mode",
        "focus mode off", "i'm done focusing", "you can interrupt me again",
        "release my notifications", "what came in while i was focused"],
        speak=_tool_words),
    Skill("compare_two", "_compare_two", [
        "compare these two", "compare these two pictures", "compare these two things",
        "compare the last two screenshots", "what's the difference between these two",
        "which of these two is better", "compare what i'm holding", "how do these two differ",
        "compare my last two pictures", "look at these two and compare them"],
        slots=lambda t: {"source": _compare.source_of(t)},
        speak=_announce("Let me have a look at both, sir."), speak_first=True),
    Skill("workstation", "_workstation", [
        "show me the workstation", "workstation view", "show the workstation",
        "pull up the workstation", "put every system on screen", "show me all systems",
        "system overview", "give me the full picture of the machine"],
        speak=_tool_words),
    Skill("company_on", "_company_on", [
        "keep me company", "can you keep me company", "i need someone to talk to",
        "i'm lonely", "i feel lonely", "talk with me for a while", "i just want to talk",
        "can we just talk for a bit", "stay and talk with me"],
        speak=_tool_words),
    Skill("company_off", "_company_off", [
        "thanks for the company", "that's enough company", "end company mode",
        "you can stop keeping me company", "thanks for keeping me company"],
        speak=_tool_words),
    Skill("recognise_me", "_recognise_me", [
        "do you recognize me", "do you recognise me", "do you recognize my face",
        "can you tell it's me", "is that me on the camera", "check my face",
        "verify my face", "do you know my face"],
        speak=_tool_words),
    Skill("pulse_estimate", "_estimate_pulse", [
        "estimate my heart rate from the camera", "check my pulse with the camera",
        "take my pulse", "read my pulse from the webcam", "measure my heart rate with the camera",
        "scan my heart rate", "use the camera to check my pulse"],
        speak=_announce("Hold still and face the camera for twenty seconds, sir."), speak_first=True),
    Skill("wellbeing_status", "_wellbeing_status", [
        "how long have i been at the screen", "how long have i been on the computer",
        "how loud is it in here", "is it loud in here", "how's the noise in here",
        "have i taken a break", "how long since my last break"],
        speak=_tool_words),
    Skill("how_am_i", "_how_am_i", [
        "how am i doing physically", "how's my body doing", "check in on my health",
        "anything off with my body", "am i run down", "how do my readings compare to normal",
        "compare my health to my normal", "is my body okay", "how's my body compared to usual",
        "give me a body check"],
        speak=lambda _s, r: str(r.get("spoken") or r.get("error") or "I couldn't tell, sir.")),
    Skill("health", "get_health", [
        "how's my heart rate", "what's my heart rate", "what's my heart rate right now",
        "how many steps have i taken today", "how many steps today", "what's my step count",
        "how did i sleep", "how much sleep did i get", "how did i sleep last night",
        "what's my resting heart rate", "how's my hrv", "what's my blood oxygen",
        "how's my health today", "what does my watch say", "any readings from my watch",
        "how active have i been today", "what's my weight", "how many calories have i burned",
        "what's my breathing rate", "give me all my health readings"],
        slots=slots_health, speak=say_health),
    Skill("agenda", "get_agenda", [
        # added 2026-09-17 from the untested-phrasings battery
        "how long until my next class", "when is my next class", "what's next on my schedule",
        "what's on my calendar today", "what's on my calendar", "what do i have today",
        "what do i have on today", "what do i have tomorrow", "what's on my calendar tomorrow",
        "what's on the calendar this week", "when's my next meeting", "what's my next appointment",
        "do i have anything today", "do i have any meetings today", "what's my schedule today",
        "what's my schedule tomorrow", "what's coming up this week", "when's my next appointment",
        "what's on the agenda today", "do i have anything tomorrow"],
        slots=slots_agenda, speak=say_agenda),
    Skill("phone_reminders", "get_phone_reminders", [
        "what's on my to do list", "what do i need to do today", "what are my to dos",
        "anything on my to do list", "what's on my grocery list", "what's left on my list",
        "read me my to do list", "what's on my shopping list", "what's on my errands list",
        "what do i still need to do", "what's on my list"],
        slots=slots_phone_reminders, speak=say_phone_reminders),
    Skill("sync_phone", "sync_icloud", [
        "sync my calendar", "sync my phone", "refresh my calendar", "update my calendar",
        "sync my reminders", "refresh my reminders", "pull my calendar", "resync my calendar",
        "sync with icloud", "sync icloud", "refresh from my phone", "get my latest calendar"],
        speak=say_sync_phone),
    Skill("thanks", None, [
        "thank you", "thanks", "thank you jarvis", "thanks jarvis", "cheers",
        "much appreciated", "appreciate it", "thanks a lot", "thank you very much",
        "nice work", "good job", "well done"],
        slots=slots_thanks, speak=say_thanks),
    Skill("quote", "get_stock_quote", [
        "what's apple trading at", "what's the price of nvidia", "how's tesla stock doing",
        "what is microsoft stock at", "price of amazon shares", "how much is google stock",
        "what's nvidia at right now", "quote for apple", "how is apple stock doing today",
        "how is nvidia stock doing", "how are apple shares doing", "what is tesla at today",
        "how's amazon stock", "what's meta trading at today",
        # the bare shapes a ticker canonicalises INTO ("price of RIVN" becomes
        # "price of apple") — the target of a rewrite has to be a seed itself
        "price of apple", "what is apple at"],
        # Tickers need no seeds of their own: _ticker_to_company in the router
        # rewrites "what's AAPL trading at" to this shape before it is embedded.
        # Seeding them individually taught it nothing about the NEXT ticker.
        slots=slots_quote, speak=say_quote),
    Skill("analyst", "get_analyst_view", [
        "what do analysts say about apple", "is nvidia a buy", "analyst ratings for tesla",
        "what's the price target on microsoft", "do analysts like amazon",
        "what are the analyst recommendations for google", "is tesla a good buy according to analysts"],
        slots=slots_analyst, speak=say_analyst),
    # PRESSING A KEY. "press enter to send it" was matching `to_phone` at 0.855
    # — over threshold — because "send it" is the loudest thing in that sentence
    # to an embedding, so asking to press Enter would have sent something to his
    # phone. The examples below deliberately include the "to send it" phrasing,
    # so the collision is resolved by this skill matching BETTER rather than by
    # taking words away from the other one.
    Skill("press_key", "press_keys", [
        "press enter", "hit enter", "press the enter key", "press return",
        "press enter to send it", "hit enter to send it", "press enter for me",
        "press escape", "hit escape", "press tab", "press the space bar",
        "press backspace", "press delete", "press control s", "hit ctrl s",
        "press alt tab", "press the down arrow", "press page down"],
        slots=slots_press, speak=say_press),
    Skill("to_phone", "send_to_phone", [
        # added 2026-09-17 from the untested-phrasings battery
        "text me the summary", "text that to me", "send this to my phone",
        "send it to my phone", "send that to my phone", "send it to me",
        "send that to me", "send it through telegram", "text it to me",
        "send me that on telegram", "put that on my phone", "send it over"],
        slots=slots_to_phone, speak=say_to_phone),
    Skill("article", "open_article", [
        "give me the article", "open the article", "pull up the article",
        "show me the source", "open that story", "pull it up",
        "let me read it", "open the link", "show me the full story"],
        speak=say_article),
    Skill("watchlist", "get_watchlist", [
        "how are my stocks doing", "how's my portfolio", "how is my portfolio doing",
        "check my stocks", "how are my stocks", "what are my stocks doing",
        "how are my positions", "how's my watchlist", "check my portfolio",
        "how are my shares doing"],
        speak=say_watchlist),
    Skill("market_take", "market_take", [
        "what are experts saying about the market", "what stocks should i watch",
        "what should i be watching today", "what are people talking about in the market",
        "what stocks are experts talking about", "what's moving today",
        "give me your market take", "what do analysts like right now",
        "any stocks worth looking at", "is now a good time to buy",
        "what's worth buying", "what are the top stocks today"],
        speak=say_take),
    # THE MARKET AS A STORY, not three percentages. His instruction, 2026-09-05:
    # "he mentions stocks now but I need more intelligent info". The tool
    # answers with the indexes, then what is driving them according to the
    # desks (the Journal, MarketWatch, CNBC, Reuters), then what strategists
    # are saying - each attributed. get_market_movers stays for the model.
    Skill("markets", "get_market_state", [
        "how's the market doing", "how are the markets", "how did the market close",
        "what's the market doing today", "how's the stock market", "are the markets up",
        "how's the s and p doing", "market check",
        "what's going on in the market", "why is the market down today",
        "why are stocks up today", "what's driving the market", "what's moving the market",
        "what's driving stocks today", "what's behind the move in stocks",
        "give me a market update", "what's the story in the markets today",
        "what's happening with the market", "what are the experts saying about the economy"],
        speak=say_spoken),
    Skill("earnings", "get_earnings_ahead", [
        "any earnings this week", "who reports earnings this week", "when does apple report earnings",
        "what earnings are coming up", "earnings calendar", "who's reporting this week",
        "any big earnings coming up", "when does nvidia report", "what companies report this week",
        "anything reporting tomorrow"],
        slots=slots_earnings, speak=say_spoken),
    Skill("stock_context", "get_stock_context", [
        "tell me about nvidia stock", "what should i know about apple stock",
        "give me the picture on tesla", "give me the full picture on amazon",
        "what's the story with microsoft stock", "break down apple stock for me",
        "tell me about tesla shares", "what's the situation with nvidia stock",
        "give me a rundown on apple stock", "how is amazon looking as a stock"],
        slots=slots_analyst, speak=say_spoken),
    Skill("news", "get_news", [
        # added 2026-09-17 from the untested-phrasings battery
        "summarize the news for me", "give me the headlines",
        "what's in the news", "give me the news", "what's happening in the world",
        "catch me up on the news", "any news today", "what's the latest news",
        "tell me the tech news", "what's happening in business", "sports news",
        "what's the local news", "read me the headlines", "news about the election"],
        slots=slots_news, speak=say_news),
    Skill("breaking", "get_breaking_news", [
        # added 2026-09-17 from the untested-phrasings battery
        "what just broke in the news",
        "any breaking news", "what's breaking", "anything breaking right now",
        "has anything happened", "anything urgent in the news"],
        speak=say_breaking),
    Skill("recycle_bin", "list_recycle_bin", [
        "what's in the recycle bin", "what files are in the recycle bin",
        "show me the recycle bin", "check the recycle bin", "what's in the trash",
        "show me the trash", "what did i delete", "what's in my bin",
        "list the recycle bin", "anything in the recycle bin"],
        speak=say_bin),
    Skill("restore_file", "restore_from_recycle_bin", [
        # NOT "recover the file called X": that canonicalizes to find_file's
        # 'find the file called NAME' form and steals real searches.
        "restore the budget file", "put back the notes file", "undelete report.docx",
        "bring back the screenshot i deleted", "restore that file from the recycle bin",
        "put back the plan document", "undelete the invoice", "restore it from the trash"],
        slots=slots_restore, speak=say_restore),
    Skill("find_file", "find_files", [
        "find the file called budget", "find my resume", "where is the file named invoice",
        "look for a file called notes", "search my documents for taxes", "find files with report in the name",
        "locate the folder called projects", "where's my screenshot from earlier", "find the document named plan"],
        slots=slots_find, speak=say_find),
    Skill("switch", "focus_window", [
        "switch to discord", "switch over to chrome", "focus on spotify", "go back to notepad",
        "jump to the browser", "switch to the settings window", "bring me to discord", "focus steam",
        "switch to visual studio code", "show me the spotify window"],
        slots=slots_switch, speak=say_switch),
    Skill("watch", "watch_metric", [
        "tell me if the cpu goes above 90 percent", "let me know when memory is over 90",
        "warn me if disk space drops below 100 gigabytes", "tell me when the battery is under 20 percent",
        "alert me if cpu stays above 95 for 5 minutes", "keep an eye on memory and tell me if it passes 95",
        "ping me when ram exceeds 90 percent", "let me know if the battery falls under 15"],
        slots=slots_watch, speak=say_watch),
    # EVENTS, not thresholds (2026-10-27): a request that outlives the sentence.
    # One skill per kind, each refusing the others', so the router's refusal
    # chain lands "tell me when the download finishes" on the right tool.
    Skill("watch_process", "watch_for_process", [
        "tell me when handbrake finishes", "let me know when the build is done",
        "tell me when the render finishes", "let me know when blender is finished",
        "ping me when the export completes", "tell me when the installer is done",
        "tell me once the build finishes", "let me know when the encode is finished",
        "notify me when the backup is done", "tell me when handbrake has finished",
        "warn me when the compile finishes", "let me know when steam finishes updating",
        "tell me when the upload is done"],
        slots=slots_watch_process, speak=say_watch_process),
    Skill("watch_download", "watch_for_download", [
        "tell me when the download finishes", "let me know when that download is done",
        "tell me when my download is finished", "ping me when the download completes",
        "let me know when the file finishes downloading", "tell me when the download lands",
        "notify me when the download has finished", "tell me once the download is done",
        "let me know when the iso finishes downloading", "tell me when the next download finishes",
        "watch for the download to finish"],
        slots=slots_watch_download, speak=say_watch_download),
    Skill("watch_file", "watch_for_file", [
        "tell me when a file appears in downloads", "let me know when the report shows up in documents",
        "tell me when the pdf lands in my downloads", "ping me when invoice shows up in downloads",
        "let me know when a new file appears on the desktop", "tell me when the export appears in documents",
        "watch for the stl to land in downloads", "notify me when the photo arrives in pictures",
        "tell me when the zip shows up in my downloads", "let me know when something lands in documents"],
        slots=slots_watch_file, speak=say_watch_file),
    Skill("watch_story", "watch_for_story", [
        # his words, 2026-09-30 - answered "I'll keep an eye on it" with nothing watching
        "please let me know if you hear more about that", "let me know if you hear more about that",
        "tell me if there's more on that story", "keep me posted on that story", "follow that story for me",
        "let me know if anything else comes out about that", "tell me if there are updates on that story",
        "let me know if there's more news about that", "keep me updated on that story"],
        slots=slots_watch_story, speak=say_watch_story),
    Skill("watch_battery", "watch_for_battery", [
        "tell me when the battery hits 80 percent", "let me know when it's charged",
        "tell me when the battery is fully charged", "ping me when the battery reaches 90",
        "let me know when the laptop is charged", "tell me when it's done charging",
        "tell me when the battery gets to 100", "let me know when the battery is full",
        "notify me when the battery hits 50 percent", "tell me once it's fully charged",
        "warn me when the battery reaches 70 percent"],
        slots=slots_watch_battery, speak=say_watch_battery),
    Skill("watch_list", "list_watches", [
        "what are you watching for", "what are you keeping an eye on", "what are you waiting on",
        "anything you're watching for me", "what have i asked you to watch", "are you watching for anything",
        "what are you monitoring for me", "what are you looking out for", "what are you keeping track of",
        "list what you're watching", "is there anything you're waiting for", "what watches are set"],
        slots=slots_watch_list, speak=say_watch_list),
    Skill("unwatch", "unwatch_metric", [
        "stop watching the cpu", "stop monitoring memory", "cancel the disk space alert",
        "stop telling me about the battery", "forget about the cpu rule", "stop watching everything",
        # event watches go the same way: the tool drops whichever kind is named
        "stop watching for the download", "cancel the handbrake watch", "never mind the download",
        "stop waiting on the build", "forget about the download", "cancel that watch",
        "stop watching for the file", "stop watching for the battery", "cancel all my watches",
        "never mind about the build"],
        slots=slots_unwatch, speak=say_unwatch),
    Skill("weather", "get_weather", [
        # added 2026-09-17 from the untested-phrasings battery
        "do i need a jacket", "do i need an umbrella today", "should i bring a coat",
        "what's the weather", "what's the weather like right now", "how's the weather today",
        "what's the weather in boston", "is it going to rain today", "what's the temperature outside",
        "do i need an umbrella", "what's the forecast for tomorrow", "how hot is it in phoenix",
        "is it cold out", "what's the weather like in london right now", "weather for tomorrow in framingham",
        "will it rain tonight", "is it raining right now", "will it snow tomorrow", "is it going to be hot today"],
        slots=slots_weather, speak=say_weather),
    Skill("ui", None, [
        "show me the files tab", "show the apps tab", "bring up the system panel", "open the settings tab",
        "show me the tabs", "show the hidden tabs", "bring up the menu", "pin that", "keep that panel up",
        "unpin it", "hide everything", "clear the panels", "dismiss that", "show the browser tab",
        "pull up the diagnostics panel", "show me the memory tab", "go to the tasks tab",
        # the stage era: sections by name, restore, timed pin, image focus (§6.3, §6.5).
        # "open settings" stays with open_app (canon "open APP") — show = stage, open = app.
        "show settings", "show your settings", "show the history", "show our conversation history",
        "settings history", "show diagnostics", "bring that back", "bring the pictures back",
        "keep it", "keep it for ten minutes", "keep that up for an hour",
        "make it bigger", "bigger", "zoom in on the third one", "show me the second one bigger",
        # "make that image bigger" answered "I can't locate that image window,
        # sir" — the WINDOW controls took it. slots_ui always handled the words;
        # nothing here claimed them, so the embedding sent it elsewhere.
        "make that image bigger", "make that picture bigger", "enlarge that image",
        # his numbering, as dictation writes it ("focus on image eight", 2026-09-06)
        "focus on image eight", "focus on image five", "focus on picture two",
        "enlarge image seven", "show me image four",
        "back to the grid",
        # PICKING A PICTURE BY NUMBER. "focus on number 6" went to the WINDOW
        # switcher at 1.00 and went looking for a window called "number 6" —
        # "focus" belonged to switching windows and nothing here claimed it.
        # NOT "focus on number 6" as a seed: _CANON erases the digit, so it
        # canonicalises onto switch's "focus on spotify" and the collision gate
        # rightly refuses it. slots_switch declines a bare number instead, which
        # is the more honest fix — nobody names a window after one.
        "image number 6", "show me image 4", "number 3",
        "picture six", "the sixth one",
        # ...and a range of them
        "just give me 1 through 4", "only show 2 to 5", "give me 1-4"],
        slots=slots_ui, speak=say_ui),
    Skill("company", None, [
        "i'm bored", "i'm so bored", "jarvis i'm so bored", "i am bored", "i've got nothing to do",
        "i'm tired", "i'm so tired", "i'm exhausted", "i'm worn out", "i can't sleep", "i'm wide awake",
        "rough day", "it's been a rough day", "i had a bad day", "it's been a long day",
        "i'm stressed", "i'm stressed out", "i'm overwhelmed", "i'm hungry", "i'm starving"],
        slots=slots_greeting, speak=say_company),
    Skill("greeting", None, [
        "good morning", "good afternoon", "good evening", "hello", "hello jarvis",
        "hi jarvis", "hey jarvis how are you", "how are you", "how are you today",
        "how's it going", "how are things", "how are you doing"],
        slots=slots_greeting, speak=say_greeting),
    Skill("capabilities", None, [
        # added 2026-09-17 from the untested-phrasings battery
        "help", "what can i ask you",
        "what can you do", "what are you able to do", "what do you do",
        "what are your capabilities", "what can i ask you", "what can you help me with",
        "tell me what you can do", "what are you capable of"],
        speak=say_capabilities),
    Skill("favor", None, [
        # 2026-12-21 17:26: "I need you to do me a favor" went to the model,
        # cold after twenty hours, and he heard "Hmm, let me check." and then
        # "Sure, what can I do?" a second and a half later, one on top of the
        # other. An opener is not a question to look anything up for: it is
        # answered at once, and the window stays open for what follows.
        "i need a favor", "i need you to do me a favor", "do me a favor", "can you do me a favor",
        "could you do me a favor", "i have a favor to ask", "i need your help", "i need some help",
        "can you help me with something", "could you help me out", "i need you for something",
        "i need something"],
        # (Questions - "I have a question", "can I ask you something" - are
        # go_ahead's: it already answers them at once.)
        # ONLY the opener. "I need you to render me a full suit" must never
        # land here because it begins the same way.
        slots=lambda t: {"said": t} if _OPENER_ONLY.match(t or "") else None,
        speak=lambda s, _r: "Of course, sir. What do you need?"),
    Skill("wakeack", None, [
        # "wake up" embeds near the sleep cluster — without its own skill the guard in
        # slots_sleep sends it to the LLM, which answers a wake request with whatever
        # the history suggests. /text and the wake word already woke him; just answer.
        "wake up", "wake up jarvis", "are you awake", "you up", "good morning jarvis",
        "morning jarvis", "rise and shine", "time to wake up", "you there",
        "are you there jarvis", "jarvis are you up", "are you up", "you online",
        "are you online", "are you running"],
        # "wake ME up at 7" is an alarm for the USER, not a greeting for him
        slots=lambda t: None if re.search(r"\bwake\s+(?:me|us)\b", t) else {"said": t},
        # "JARVIS, are you up?" - "For you, sir, always." The film's own
        # exchange, for the sentence that IS that exchange; the rest keep
        # the plainer line.
        speak=lambda s, _r: ("For you, sir, always."
                             if re.search(r"\b(?:you|jarvis)\s+(?:up|awake|online|running|there)\b",
                                          (s or {}).get("said", ""), re.I)
                             else "At your service.")),
    Skill("sleep", "enter_sleep_mode", [
        # He gets dismissed in a lot of different moods, so the seeds cover the clusters:
        # explicit sleep, "we're finished", military stand-down, goodbyes, and get-lost.
        "go to sleep", "enter sleep mode", "sleep mode", "go to sleep mode",
        "activate sleep mode", "time to sleep",
        "that's all for now", "that will be all", "that's all", "nothing else for now",
        "that's everything for now", "that's it for now", "we're finished",
        "i'm finished for now", "i'm set for now",
        "that's enough for now", "nothing further",
        "stand down", "stand by", "dismissed", "you're dismissed", "you can go now",
        "take a break", "you can rest", "get some rest", "take a rest",
        "goodnight jarvis", "good night jarvis", "night jarvis",
        "goodnight", "good night", "rest now jarvis", "you can switch off",
        # a thank-you wrapped around a dismissal is still a dismissal
        "that's it thanks", "thanks that's all", "okay thanks that's all",
        "thanks that is all", "alright thanks that's everything",
        "see you later", "talk to you later", "catch you later", "bye for now",
        "minimize yourself", "hide yourself", "make yourself scarce",
        "get out of the way", "go away for now", "i'm done for now",
        "out of the way please", "step out of the way", "leave me alone for now",
        "i don't need you at the moment", "go quiet for now", "go dormant",
        "power down", "shut yourself down for now",
        "that's all i need", "that's all i needed", "that's all i wanted",
        "take five", "take ten", "give me five minutes", "give me ten minutes", "leave me be", "leave me to it",
        "out of sight", "later jarvis", "see you jarvis", "adios jarvis",
        "go to standby", "standby mode", "enter standby", "back to standby",
        "you're off duty", "off duty", "take the night off", "clock out",
        "i'm good for now", "i'm done talking", "we can stop here", "that's a wrap",
        "run along", "off you go", "tuck yourself away", "hold off for now"],
        slots=slots_sleep, speak=say_sleep, speak_first=True),
    Skill("lock", "lock_computer", [
        "lock the computer", "lock my pc", "lock the screen", "lock it", "lock my computer",
        "lock the workstation", "lock windows", "lock up"],
        speak=say_lock),
    # "What protocols do I have" — the film's word for the routines he teaches
    # ("when I say lockdown protocol, lock the pc and mute"). Running one is
    # handled in brain.router.match_command; this is only the listing.
    # "What did I miss" — the delivery ledger, spoken as a report. The films'
    # JARVIS briefs; he does not wait to be asked twice.
    Skill("briefing", None, [
        "what did i miss", "anything while i was away", "catch me up",
        "anything happen while i was gone", "what happened overnight",
        "any messages while i was out", "did anything come in while i was away",
        "what did you do while i was gone", "anything i should know about"],
        slots=lambda t: {}, speak=lambda s, r: _say_briefing()),
    Skill("protocols", None, [
        "what protocols do i have", "list my protocols", "which protocols have i set up",
        "show me my protocols", "tell me my protocols", "what protocols are there",
        "what protocols do you know"],
        slots=lambda t: ({} if _protocols.wants_listing(t) else None),
        speak=lambda s, r: _say_protocols()),
    Skill("teach", None, [
        "when i say lights out, mute and open spotify", "from now on when i say good night, lock the computer",
        "teach you a command", "if i say movie time, set the volume to 70 and open netflix.com",
        "when i say focus mode, mute and close discord", "whenever i say wrap it up, take a screenshot",
        "when i say bedtime do mute", "teach you that when i say quiet time you mute"],
        slots=slots_teach),
    Skill("correction", None, [
        "no i meant open spotify", "no that's wrong", "not that", "nope i said mute",
        "that's not what i meant", "wrong, i wanted the volume at fifty", "no no no", "not that one"],
        slots=slots_correction),
    Skill("recall", "recall", [
        "what did i tell you about my coffee", "do you remember my favorite color",
        "what do you know about me", "what did i say my dentist's name was",
        "remind me what i told you about my car", "do you remember where i park",
        "what do you remember about my project", "what's my wifi password",
        # phrasings that were missing the reflex and paying an 11-second LLM round
        "what do you remember about my desk lamp", "what did i tell you about my desk",
        "do you remember what i said about the garage", "what do you remember about that",
        "what have i told you about my routine"],
        # The face guard again: "remember my face" falls through the remember
        # skill and lands here next. Refusing sends it on to face_learn.
        slots=lambda t: (None if re.search(
            r"\b(?:my face|what i look like|my appearance)\b", t, re.I)
            else {"query": t}), speak=say_recall),
]

SKILLS.append(Skill("general", None, [
    "tell me about the history of rome", "what's the difference between ram and vram",
    "explain how a transistor works", "write me a haiku about rain", "who is the president",
    "why is the sky blue", "what should i have for dinner", "give me a fun fact",
    "how do i boil an egg", "what do you think about electric cars", "summarize the plot of dune",
    "tell me a joke", "what does gpu stand for", "how are you doing today",
    "can you help me plan a trip", "translate hello to spanish", "what's a good name for a dog",
    "open the pod bay doors", "what is quantum computing", "who directed the matrix",
    "how old is the universe", "recommend a book", "what's the capital of peru",
    "compare python and rust", "what happened in 1969",
    "how many legs does a spider have", "how many moons does jupiter have", "how far is the moon",
    "give me a tip for sleeping better", "any advice for a job interview", "tell me a fun fact about space",
    "what's the tallest mountain", "who wrote hamlet", "what year did world war two end",
    "how do airplanes fly", "what's the speed of light", "is a tomato a fruit",
    "what rhymes with orange", "write a short poem", "tell me a story", "what's a synonym for happy",
    "how do you spell necessary", "how many bones are in the human body",
    "what does carpe diem mean", "why do cats purr", "how long do elephants live"]))

# ---------------------------------------------------------------- confirming
# What a skill is called when he has to HEAR it. Used for "did you mean ...,
# sir?" when the brain nearly knew - see Orchestrator._ask_if_unsure.
CONFIRM_AS = {
    "holo_make": "render that in 3D",
    "holo_show": "put that on the stage",
    "holo_hide": "put it away",
    "holo_move": "move it on the stage",
    "holo_home": "put it back how it was",
    "holo_check": "check it over",
    "holo_again": "find a different design",
    "project_start": "start a project for that",
    "project_recall": "pull that project up",
    "project_note": "note that down",
    "project_list": "list the projects",
    "render_stop": "stop the render",
    "render_how": "check how the render is going",
    "images": "show you pictures of that",
    "model_find": "look for a model of that",
    "watch_process": "tell you when that finishes",
    "watch_download": "tell you when the download finishes",
    "watch_file": "tell you when that file appears",
    "watch_battery": "tell you when the battery is charged",
    "watch_story": "follow that news story for you",
    "watch_list": "say what I'm watching for",
    "been_doing": "say what you've been doing",
    "scanner_now": "check the scanner",
    "scanner_town": "check the scanner for that town",
    "scanner_last": "say what that last call was",
    "scanner_summary": "sum up the scanner",
    "scanner_health": "check the scanner is working",
    "scanner_doctor": "read the scan doctor's report",
    "scanner_rules": "explain which scanner calls reach you",
    "scanner_more": "tell you more about the scanner call you were sent",
    "scanner_loud": "turn on scanner emergency mode",
    "scanner_quiet": "turn off scanner emergency mode",
}


_FILLER_WORDS = re.compile(r"\b(?:um+|uh+|er+|erm|hmm+|mm+|ah+|oh|yeah|yep|okay|ok|so|and|but|like|"
                           r"well|you know|i mean|i think|i guess|just)\b", re.I)
_FUNCTION_WORDS = {"im", "its", "is", "are", "was", "be", "to", "the", "that", "this", "of", "in",
                   "on", "at", "do", "dont", "not", "no", "yes", "it", "me", "my", "we", "he",
                   "she", "they", "an", "or", "if", "as", "up", "for", "with", "can", "you"}
MARGINAL_WAKE = 0.85          # at or above this, a wake is always his
_MARGINAL_WAKE = MARGINAL_WAKE


_FOLLOWUP_WORDS = frozenset("""why how what when where who which really seriously more again continue stop cancel
yes no yeah yep nope sure thanks thank please repeat louder quieter next back done wait pause resume
mute unmute sleep goodnight goodbye bye hello hi nevermind help status time weather news""".split())


_OPENER_ONLY = re.compile(
    r"^\s*(?:(?:hey|ok|okay|so|um|uh|jarvis)[,.]?\s+)*"
    r"(?:(?:can|could|would|will)\s+you\s+)?"
    r"(?:do\s+me\s+a\s+(?:favou?r|solid)"
    r"|i(?:\s+(?:need|have|got)|(?:'|’)ve\s+got)\s+a\s+(?:favou?r(?:\s+to\s+ask)?|question|request)"
    r"|i\s+need\s+(?:you\s+to\s+do\s+me\s+a\s+favou?r|your\s+help|some\s+help|you\s+for\s+something|something)"
    r"|help\s+me\s+(?:with\s+something|out)"
    r"|(?:(?:can|may|could)\s+)?i\s+ask\s+you\s+(?:something|a\s+question))"
    r"(?:[,.]?\s*(?:jarvis|sir|please))?\s*[.!?]*\s*$", re.I)


def stray_followup(text: str) -> bool:
    """One word caught in the conversation window (no wake word) that asks
    nothing: "Drivers." A question ("Why?"), an answer ("Yes.") or a
    one-word command ("Stop.") is his; a lone noun off a sentence said to
    someone else is not, and must never reach the model as a request."""
    t = (text or "").strip()
    if not t or t.endswith("?"):
        return False
    words = re.findall(r"[a-z0-9']+", _FILLER_WORDS.sub(" ", t.lower()))
    if len(words) != 1:
        return False
    return words[0] not in _FOLLOWUP_WORDS


def not_for_me(text: str, wake_score: float | None) -> bool:
    """A marginal wake followed by a fragment is the television, not him.

    2026-09-05, three times in an evening: the wake fired at 0.70-0.73 on
    background audio, the transcript was "Um", "Uh" or "I think I'm just",
    and JARVIS said "Let me see... Just take it easy" and "Sure thing, sir"
    to an empty room - one of them into a barge-in freeze. A clear wake
    (0.85 and up) is always his; below that, what follows has to carry a
    real word or it is dismissed without a sound. A bare wake word (empty
    text) is not judged here: that is the acknowledgement's job.
    """
    t = (text or "").strip()
    if not t or wake_score is None or wake_score >= _MARGINAL_WAKE:
        return False
    core = re.sub(r"[^a-z0-9 ]+", " ", _FILLER_WORDS.sub(" ", t.lower()))
    # what is left once the fillers and the function words are gone: "I think
    # I'm just" -> nothing; "turn it off" -> turn, off; "lights" -> lights
    words = [w for w in core.split() if len(w) >= 2 and w not in _FUNCTION_WORDS]
    return not words


_CORE_STRIP = re.compile(r"[^a-z0-9 ]+|\bsir\b")


def _core(text: str) -> str:
    return re.sub(r"\s+", " ", _CORE_STRIP.sub(" ", (text or "").lower())).strip()


def strip_repeat(sentence: str, previous: str) -> tuple[str, bool]:
    """A reply's first sentence with a leading repeat of the LAST reply removed.

    Asked Peru's capital and then "and Chile?", gpt-oss answers "Lima.
    Santiago." - and "Herman Melville, 1851, sir" for "and when was it
    published?". A prompt rule against it changed nothing (tried 2026-09-05),
    so the orchestrator handles the two shapes: a first sentence that IS the
    previous answer is held and dropped once a second sentence proves there
    is more (the second value says "only the repeat"); a sentence that begins
    with the previous answer and a comma loses that beginning. A reply that
    is nothing but the repeat ("repeat that") is spoken as it is.
    """
    s = (sentence or "").strip()
    p = _core(previous)
    if not s or not p:
        return s, False
    if _core(s) == p:
        return s, True
    lead = r"\W+".join(re.escape(w) for w in p.split())
    m = re.match(r"^\W*" + lead + r"\W*[,;:\-–—]\s*(.+)$", s, re.I)
    if m:
        rest = m.group(1).strip()
        if rest and _core(rest):
            return rest[0].upper() + rest[1:], False
    return s, False


# A sentence that is asking something. The near-miss question ("Did you mean
# X, sir?") is for orders he half-gave, never for questions he fully asked.
QUESTION_LEAD = re.compile(
    r"^\s*(?:hey |hi |ok |okay )?(?:jarvis[,!.]?\s*)?"
    r"(?:how (?:many|much|far|long|tall|old|big|heavy|fast|hot|cold)\b|"
    r"what(?:'s| is| are| was| were| does| do|'re)\b|who(?:'s| is| was| wrote| made)?\b|"
    r"whom\b|whose\b|when (?:is|was|did|does|do|will)\b|where (?:is|was|are|do|does)\b|"
    r"why\b|which\b|is there\b|are there\b|does\b|do you know\b)", re.I)

# Skills that ANSWER a question - the only ones a question may be a near-miss for.
QUERY_SKILLS = frozenset({
    "time", "date", "clock", "weather", "stats", "windows", "clipboard", "math",
    "quote", "analyst", "markets", "market_take", "watchlist", "earnings", "stock_context",
    "news", "breaking", "general", "recall", "protocols", "briefing", "tasks", "reminders",
    "battery", "volume_get", "where_am_i", "screen", "read_screen", "camera", "face",
    "health", "agenda", "phone_reminders", "watch_list", "been_doing", "reminder_record",
    "scanner_now", "scanner_town", "scanner_last", "scanner_summary", "scanner_health", "scanner_doctor",
    "scanner_rules", "scanner_more",
})


def ask_allowed(text: str, skill: str) -> bool:
    """May "Did you mean <skill>, sir?" be asked for this sentence?

    Not when the sentence is a question and the skill is an action. "How many
    milliliters in a US cup" ranked holo_make at 0.68 and he was asked whether
    he meant a 3D render - a wrong answer that also needs a reply."""
    # A BARE YES OR NO IS NEVER A NEAR-MISS. With nothing pending, "yes"
    # embedded near holo_again and he was asked "Did you mean find a
    # different design, sir?" (2026-09-06 18:38). An answer with no question
    # is the model's to deal with, not a guess to confirm.
    if re.fullmatch(r"\W*(?:yes|yeah|yep|yup|no|nope|ok|okay|sure|go ahead|do it|"
                    r"please|go for it|fine|right)\W*", text or "", re.I):
        return False
    return not (QUESTION_LEAD.match(text or "") and skill not in QUERY_SKILLS)


# THE VERBS HE ACTUALLY STARTS ORDERS WITH, taken from the seeds rather than
# a list I would have to remember to update. Every skill's phrasings are right
# here; their first words are what an instruction to JARVIS opens with.
_COMMAND_LEADS = frozenset(
    w for w in (
        re.sub(r"[^a-z']", "", (s.split() or [""])[0].lower())
        for sk in SKILLS for s in sk.seeds
    ) if len(w) > 1 and w not in _FUNCTION_WORDS
)


def addressed_to_me(text: str) -> bool:
    """Does this sentence look like it was said TO JARVIS?

    Only ever consulted after a marginal wake that the brain did not
    recognise — see the orchestrator. A clear wake, or a sentence the brain
    knows, never reaches this.

    The 2026-09-05 fragment rule (`not_for_me`) turned out to catch nothing:
    883 wake fires in the log and it never once dismissed anything, because
    what a television says is not "Um" — it is a whole fluent sentence.
    "You meat puncher! Got a speeding corvette over 80" woke him at 0.71 on
    2026-09-08 and went to the model. What his own speech has that the
    television's does not is shape: he asks a question, gives an order, or
    says the name.
    """
    t = (text or "").strip()
    if not t:
        return True             # a bare wake word is the acknowledgement's job
    low = t.lower()
    if "jarvis" in low:
        return True
    if QUESTION_LEAD.match(t):
        return True
    # "<verb> me ..." is him, whatever the verb: "message me on telegram when
    # it's done", "text me that", "walk me through it". The seeds cannot carry
    # every verb he will ever use, and a sentence whose second word is "me" is
    # addressed to somebody.
    if re.match(r"^[a-z']+\s+(?:me|my|us)\b", low):
        return True
    first = re.sub(r"[^a-z']", "", (low.split() or [""])[0])
    return first in _COMMAND_LEADS


def confirm_as(name: str) -> str:
    """The spoken name of a skill, for a confirmation question.

    EMPTY when there is none. The fallback used to be the identifier with the
    underscores swapped for spaces, so a near-miss on a skill outside the table
    asked "Did you mean wakeack, sir?", "…media pause, sir?", "…grid shot,
    sir?" — seventy of the eighty-eight skills, and the gate that was meant to
    catch it only looked at the entries that already existed. A skill with no
    English name does not get to ask; the caller falls through to the LLM.
    """
    return CONFIRM_AS.get(name) or ""


SKILL_BY_NAME = {s.name: s for s in SKILLS}
# tools that map to exactly one skill are safe to learn from (set_mute is mute/unmute)
_owners: dict[str, set[str]] = {}
for _s in SKILLS:
    if _s.tool:
        _owners.setdefault(_s.tool, set()).add(_s.name)
TOOL_TO_SKILL = {t: next(iter(n)) for t, n in _owners.items() if len(n) == 1}
