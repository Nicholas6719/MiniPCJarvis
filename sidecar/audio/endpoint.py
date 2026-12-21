"""Semantic end-of-turn: decide whether the sentence is FINISHED, not just quiet.

A fixed silence timer is wrong in both directions. Pause to think mid-sentence
and it cuts you off; finish a sentence cleanly and it still makes you wait out
the full window before anything happens.

The field's answer (LiveKit, Pipecat) is a small transformer that reads the
partial transcript and predicts completion. We get most of that for free: we
already run Parakeet at ~140 ms and a brain that scores utterances in ~45 ms. So
when silence begins we transcribe what has been said so far and choose a budget:

  dangling ("what's the weather in ...", "and then")   -> wait longer
  a command the brain recognises, or a complete clause -> cut almost immediately
  anything unclear                                     -> the old fixed window

Nothing here can end a turn early on its own — it only moves the deadline the
capture loop already enforces, and every failure falls back to that window.
"""
from __future__ import annotations

import logging
import re

from config import config

log = logging.getLogger("jarvis.endpoint")

# Budgets in seconds of trailing silence.
SNAP = 0.20        # finished by the words AND by the sound of it (turn model, 2026-09-18)
FAST = 0.40        # clearly finished
NORMAL = 0.90      # unchanged default
PATIENT = 1.90     # clearly mid-thought — let them finish

# A trailing word that means more is coming. Conjunctions, prepositions,
# articles, auxiliaries and hesitations: no English sentence ends here.
_DANGLING = re.compile(
    r"\b(?:and|but|or|so|because|since|although|while|if|unless|until|whether|"
    r"the|a|an|my|your|our|their|his|her|its|this|that|these|those|"
    r"to|for|with|without|about|from|into|onto|over|under|between|at|by|on|in|of|"
    r"is|are|was|were|am|be|been|being|do|does|did|can|could|will|would|shall|"
    r"should|may|might|must|going|want|need|"
    r"um|uh|erm|hmm|well|like|let|then|maybe|actually|just)\s*[.?!]?\s*$", re.I)
# Trailing punctuation is allowed through because Parakeet punctuates every clip
# it is handed, finished or not, from grammar alone: "remind me to" comes back as
# "Remind me to." and "what's the weather in" as "What's the weather in?" — the
# mark is invented, so only the last WORD carries information here.
# This does cost ~1.5 s on questions that legitimately strand a preposition
# ("who's it by?", "where's it from?"). That is the trade we want: waiting a
# moment too long is a pause, cutting someone off makes them say it all again.
# Deliberately NOT dangling, though they look like function words: pronouns end
# perfectly good sentences ("what time is IT", "read IT", "call HIM") and so do
# politeness words ("...in detail PLEASE"). Listing them cost 1.9 s of dead air
# on some of the most common utterances there are.

# Fixed phrases that are grammatically complete yet obviously unfinished
# requests. No trailing-word rule catches these: "can you" ends in a pronoun,
# "how do i" in a subject.
_STEM_ONLY = re.compile(
    r"^\s*(?:"
    r"(?:can|could|would|will|should|do|does|did)\s+(?:you|i|we)|"
    r"(?:how|what|where|when|why|which)\s+(?:do|does|did|can|could|should|would)\s+(?:i|we|you)|"
    r"(?:i|we)\s+(?:want|need|would like)|"
    r"(?:please|hey|ok|okay)"
    r")\s*[.?!]?\s*$", re.I)

# ...and a trailing comma or dash is the same signal in punctuation.
_OPEN_PUNCT = re.compile(r"[,;:\-–—]\s*$")

# A finished question or statement, by shape.
_TERMINAL = re.compile(r"[.?!]\s*$")
_QUESTION_STEM = re.compile(r"^\s*(?:what|who|when|where|why|which|how|is|are|do|does|"
                            r"did|can|could|would|should|will|tell|show|give|find|"
                            r"open|close|play|set|remind|search|look|read)\b", re.I)


# the last token is one letter that is not a word on its own
_CUT_WORD = re.compile(r"(?:^|\s)(?![aiAI]\b)[A-Za-z]-?\s*[.?!]?\s*$")
# an article or possessive, then one describing word, then nothing
_HALF_NOUN = re.compile(
    r"\b(?:a|an|the|my|your|some|another|this|that)\s+"
    r"(?:full|whole|complete|entire|new|big|small|little|large|huge|quick|short|long|good|nice|"
    r"proper|real|custom|detailed|simple|basic|high|low|full-size|full-sized|life-size|life-sized|"
    r"3d|3-d|three-d)"
    r"\s*[.?!]?\s*$", re.I)
LONG_ENOUGH = "long enough to be a whole thought"

COMPLETE = 0.85    # turn model: confidently finished
INCOMPLETE = 0.15  # turn model: confidently mid-thought


def budget_for(text: str, brain_hit: bool, turn_p: float | None = None) -> tuple[float, str]:
    """(seconds of silence to require, why) for a partial transcript, and the
    turn model's probability that the SOUND of it was a finished turn."""
    secs, why = _by_words(text, brain_hit)
    if turn_p is None:
        return secs, why
    # The words keep the first say when they say he trailed off: prosody
    # cannot override "remind me to".
    if secs == PATIENT:
        return secs, why
    if turn_p >= COMPLETE:
        if secs == FAST:
            return SNAP, why + ", and it sounded finished"
        return FAST, "unclear by the words but it sounded finished"
    if turn_p <= INCOMPLETE:
        if secs == NORMAL:
            return PATIENT, "unclear by the words and it sounded unfinished"
        # "LONG ENOUGH" IS THE WEAKEST REASON THERE IS. "I need you to render me
        # a full" (2026-12-21 17:26) is eight words; the turn model heard him
        # mid-breath (0.01) and he was cut off after 0.4 s - twice, and the
        # second time he had to give up on the sentence. Length alone never
        # outvotes the sound of a sentence that has not ended.
        # Every OTHER reason the words gave stands: "who directed jaws?" is a
        # whole question however it sounded (tests/test_turn_model.py).
        if why == LONG_ENOUGH:
            return PATIENT, "long, but it sounded unfinished"
    return secs, why


def _by_words(text: str, brain_hit: bool) -> tuple[float, str]:
    t = (text or "").strip()
    if not t:
        return NORMAL, "nothing heard yet"
    # Trailing off outranks everything, the brain included: "remind me to" and
    # "set a timer for" match their skills perfectly and are obviously only half
    # a sentence. Cutting in there is the exact rudeness this module exists to
    # prevent, so the shape of the words gets the first say.
    if _OPEN_PUNCT.search(t) or _DANGLING.search(t) or _STEM_ONLY.match(t):
        return PATIENT, "trails off mid-thought"
    # A word the recogniser only half heard - "render me a f" - is a word he
    # was still saying (2026-12-21 17:27:05: cut off at 0.20 s on exactly this).
    if _CUT_WORD.search(t):
        return PATIENT, "a word cut off mid-way"
    # "...me a full", "a new", "the whole": an article and an adjective with no
    # noun after it is half a noun phrase, whatever the turn model thinks.
    if _HALF_NOUN.search(t):
        return PATIENT, "trails off before the noun"
    # Otherwise the brain recognising the whole utterance is the strongest
    # signal there is that it is finished.
    if brain_hit:
        return FAST, "a command the brain recognises"
    if _TERMINAL.search(t):
        return FAST, "ends on a full stop"
    words = t.split()
    # A question that opened with a question word and has a subject after it is
    # almost always finished ("what time is it", "how tall is the eiffel tower").
    if _QUESTION_STEM.match(t) and len(words) >= 3:
        return FAST, "a complete question"
    if len(words) >= 8:
        return FAST, LONG_ENOUGH
    return NORMAL, "unclear"


async def decide(audio, stt, brain) -> tuple[float, str, str]:
    """Transcribe the utterance so far and pick the silence budget.

    Returns (seconds, why, text). Never raises: on any failure the caller keeps
    the fixed window it would have used anyway.
    """
    if not config.get("wake", "semantic_endpoint", default=True):
        return NORMAL, "disabled", ""
    # The turn model listens while Parakeet reads: both off the loop, in
    # parallel, so the sound-based verdict costs no extra wait.
    import asyncio
    from audio import turn_model
    turn_task = (asyncio.ensure_future(asyncio.to_thread(turn_model.predict, audio))
                 if turn_model.available() else None)
    try:
        text = (await stt.transcribe(audio) or "").strip()
    except Exception:
        log.debug("endpoint transcribe failed", exc_info=True)
        if turn_task is not None:
            turn_task.cancel()
        return NORMAL, "transcribe failed", ""
    turn_p = None
    if turn_task is not None:
        try:
            turn_p = await asyncio.wait_for(turn_task, timeout=0.25)
        except Exception:
            turn_p = None
    brain_hit = False
    try:
        if text and config.get("brain", "enabled", default=True):
            brain_hit = await brain.decide(text) is not None
    except Exception:
        brain_hit = False
    secs, why = budget_for(text, brain_hit, turn_p)
    if turn_p is not None:
        why = f"{why} [turn {turn_p:.2f}]"
    return secs, why, text
