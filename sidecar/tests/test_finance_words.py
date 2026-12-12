"""'Is Nvidia a buy?' was heard as 'bye' (2026-09-03, open until 2026-12-11).
The fix must put the finance phrasings right and leave every real goodbye alone,
because "goodbye" ends the conversation."""
import os
import sys
import tempfile

os.environ.setdefault("JARVIS_DB", os.path.join(tempfile.mkdtemp(), "finance_words.db"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from audio.stt import _tidy, _finance_words  # noqa: E402

FAILS = 0


def check(name, ok, got=None):
    global FAILS
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"   got: {got!r}"))
    FAILS += 0 if ok else 1


FIXED = {
    "Is Nvidia a bye?": "Is Nvidia a buy?",
    "is nvidia a bye right now": "is nvidia a buy right now",
    "is Apple a good bye": "is Apple a good buy",
    "is Tesla a strong bye": "is Tesla a strong buy",
    "is it a bye or a sell": "is it a buy or a sell",
    "bye or sell on AMD": "buy or sell on AMD",
    "should I bye Nvidia": "should I buy Nvidia",
    "should I bye more Apple": "should I buy more Apple",
    "do you think I should bye the dip": "do you think I should buy the dip",
    "bye the dip": "buy the dip",
    "is now a time to bye": "is now a time to buy",
    "Analysts rate it a bye.": "Analysts rate it a buy.",
}
KEPT = [
    "goodbye", "Goodbye, Jarvis", "good bye", "Good bye Jarvis", "bye", "bye for now",
    "bye Jarvis", "okay bye", "say bye to everyone", "is it a bye week for the Patriots",
    "they got a bye in the first round", "bye bye", "alright, bye then",
]

print("\n-- the finance phrasings are put right --")
for said, want in FIXED.items():
    got = _finance_words(said)
    check(f"{said!r} -> {want!r}", got == want, got)

print("\n-- every real goodbye is left alone --")
for said in KEPT:
    got = _finance_words(said)
    check(f"{said!r} unchanged", got == said, got)

print("\n-- and it runs on what Parakeet returns --")
check("through _tidy", _tidy("is  Nvidia a bye ") == "is Nvidia a buy", _tidy("is  Nvidia a bye "))

print("\nALL PASS" if not FAILS else f"\n{FAILS} FAILED")
sys.exit(1 if FAILS else 0)
