"""Company, working shown, a face he can check, and the one thing never to miss.

E.V. steps 4 and 5 (Spider-Man: Brand New Day, approved 2026-12-03). Four
small things that change how a turn is answered rather than what tool runs:

  * COMPANY MODE. "Keep me company" turns on an hour of warmer, unhurried
    conversation. It is deliberately NOT a substitute for people: now and then
    it nudges him toward someone real - a call, a message - which is what E.V.
    does for Peter and what an assistant that cares about him should do.

  * PHYSICS, WORKING SHOWN. A physics or maths problem gets a turn note: the
    formula in words, the numbers in with their units, the answer with units,
    and the `calculate` tool for the arithmetic.

  * "DO YOU RECOGNISE ME". His face against his own enrolled profile, nobody
    else's. It can say "that's you" or "that isn't you"; it never tries to say
    who anyone else is.

  * A CRISIS IS NEVER A COMMAND. "I want to kill myself" must not reach the
    router, where "kill X" means close an app. Any turn that sounds like
    self-harm skips every reflex and goes to the model with a note: take it
    seriously, stay with him, and give him 988 (call or text, any time) and 911
    for immediate danger. In every mode, not just company mode.

Nothing here raises.
"""
from __future__ import annotations

import logging
import re
import time

log = logging.getLogger("jarvis.companion")

COMPANY_MINUTES = 60

_CRISIS = re.compile(
    r"\b(?:kill(?:ing)?\s+myself|end(?:ing)?\s+(?:my\s+life|it\s+all)|suicid\w*(?!\s+squad)|self[\s-]?harm\w*|"
    r"(?:gonna|might|wanna|to|just)\s+kms|unalive\s+myself|"
    r"hurt(?:ing)?\s+myself|cut(?:ting)?\s+myself|want\s+to\s+die|wanna\s+die|"
    r"don'?t\s+want\s+to\s+(?:be\s+alive|live|be\s+here\s+anymore)|"
    r"better\s+off\s+dead|no\s+reason\s+to\s+live|take\s+my\s+(?:own\s+)?life)\b", re.I)

CRISIS_NOTE = (
    "[Note: what he just said may mean he is thinking about harming himself. Take it "
    "seriously and answer with warmth, not alarm. Ask him directly whether he is safe "
    "right now. Tell him he can call or text 988, the Suicide and Crisis Lifeline, at any "
    "hour, and to call 911 if he is in immediate danger. Stay with him in the conversation; "
    "do not lecture, change the subject or close the conversation, and use no tools.]")

COMPANY_NOTE = (
    "[Note: he asked for company. Be warm, unhurried and personal: ask about him and his "
    "day, pick up on what he says, and keep replies short and conversational, like a "
    "friend at the desk next to him. Now and then (not every turn) gently encourage time "
    "with the real people in his life - suggest a call or a message to a friend or family "
    "member. Never pretend to be a person, and use no tools unless he asks for something.]")

PHYSICS_NOTE = (
    "[Note: this is a physics or maths problem. Show the working briefly, out loud: "
    "the formula in words, the numbers you put in with their units, then the result with "
    "units. Use the calculate tool for the arithmetic instead of doing it in your head. "
    "Plain spoken sentences - no symbols, tables or LaTeX.]")

_PHYSICS_TERMS = re.compile(
    r"\b(?:velocity|acceleration|accelerat\w+|momentum|kinetic\s+energy|potential\s+energy|"
    r"force|newtons?|joules?|watts?|kilowatt[\s-]?hours?|torque|friction|projectile|free[\s-]?fall|"
    r"terminal\s+velocity|gravity|gravitational|orbit\w*|escape\s+velocity|pressure|density|buoyan\w+|"
    r"ohms?|volts?|voltage|amperage|electric(?:al)?\s+current|resistor|capacitor|frequency|"
    r"wavelength|half[\s-]?life|horsepower|thrust|air\s+resistance|inertia|centripetal|pendulum|"
    r"spring\s+constant|specific\s+heat|heat\s+capacity|work\s+done|power\s+output|"
    r"derivative|integral|quadratic|equation|trajectory|ballistic|recoil|impulse|"
    r"speed\s+of\s+(?:light|sound)|fall(?:s|en)?\s+(?:from|off|\d+)|falling|fell\s+(?:from|off)|"
    r"dropped|thrown|launched|"
    r"meters?\s+per\s+second|m/s|km/h)\b", re.I)
_ASKS_FOR_NUMBER = re.compile(
    r"\b(?:how\s+(?:fast|far|long|high|much|many|hard|heavy|strong|hot|quickly)|what(?:'s|\s+is|\s+would|"
    r"\s+will)?\s+(?:the|be)|calculate|work\s+out|figure\s+out|solve|compute|find\s+the|if\s+i|"
    r"at\s+what)\b", re.I)


def crisis(text: str) -> bool:
    return bool(_CRISIS.search(text or ""))


def is_physics(text: str) -> bool:
    t = text or ""
    return bool(_PHYSICS_TERMS.search(t) and (_ASKS_FOR_NUMBER.search(t) or re.search(r"\d", t)))


class Company:
    def __init__(self) -> None:
        self.until = 0.0

    def active(self) -> bool:
        return time.time() < self.until

    def start(self, minutes: int = COMPANY_MINUTES) -> None:
        self.until = time.time() + max(5, int(minutes)) * 60

    def stop(self) -> bool:
        was = self.active()
        self.until = 0.0
        return was


company = Company()


def turn_hint(text: str, has_reflex: bool = False) -> tuple[str, bool]:
    """(note for this turn, wants_calculate). The crisis note wins outright."""
    if crisis(text):
        return CRISIS_NOTE, False
    notes, calc = [], False
    if not has_reflex and is_physics(text):
        notes.append(PHYSICS_NOTE)
        calc = True
    if company.active():
        notes.append(COMPANY_NOTE)
    return " ".join(notes), calc


# ---------------------------------------------------------------- tools
async def _company_on(**_kw) -> dict:
    company.start()
    return {"spoken": "Of course, sir. I'm right here. What's on your mind?"}


async def _company_off(**_kw) -> dict:
    was = company.stop()
    if not was:
        return {"spoken": "Any time, sir."}
    return {"spoken": "Any time, sir. And if it's been a quiet stretch, a call to someone "
                      "you like might be worth it tonight."}


def recognise_line(res: dict) -> str:
    reason = str(res.get("reason") or "")
    if res.get("match"):
        return "Yes, sir. That's you."
    if reason == "no face is enrolled":
        return "I don't know your face yet, sir. Say 'learn my face' and I'll learn it."
    if reason == "that is not your face":
        return "No, sir. Whoever is at the camera isn't you, and yours is the only face I know."
    if reason == "nobody is at the camera":
        return "I can't see anyone at the camera, sir."
    if reason == "face confirmation is switched off":
        return "Face recognition is switched off in my settings, sir."
    return f"I couldn't tell, sir. {reason[:1].upper() + reason[1:]}." if reason else "I couldn't tell, sir."


async def _recognise_me(**_kw) -> dict:
    try:
        from tools.biometric import face_confirm
        res = await face_confirm(8.0)
    except Exception:
        log.exception("recognise me failed")
        res = {"match": False, "available": False, "reason": "the face check failed"}
    return {"spoken": recognise_line(res), "match": bool(res.get("match")),
            "reason": res.get("reason")}


def register_all() -> None:
    from tools.registry import Risk, Tool, registry
    for name, desc, fn in (
            ("_company_on", "(internal) an hour of warm, unhurried company.", _company_on),
            ("_company_off", "(internal) end company mode.", _company_off),
            ("_recognise_me", "(internal) is the face at the camera his? Never names anyone else.",
             _recognise_me)):
        registry.register(Tool(
            name=name, description=desc,
            parameters={"type": "object", "properties": {}, "required": []},
            risk=Risk.SAFE, handler=fn, timeout=20))
