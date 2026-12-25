"""A storm, seen across towns rather than one call at a time.

On 2026-12-24 the desk had wires down in Wayland, Acton and Billerica, ten
channels in a busy spell and a Wind Advisory in force, and told him twice that
"Framingham Fire is unusually busy". Each channel was judged alone.

A busy spell says nothing about a storm: eight towns have one on every ordinary
day. DIFFERENT TOWNS reporting trees and wires inside six hours does. Replayed
over 31 days (2026-11-24 to 12-25): six towns on 12-07 and four on 12-24, both
real wind storms, and never more than two on any other day.

Pure reading and wording; scanner_desk decides when it is said.
"""
from __future__ import annotations

import re

WINDOW_S = 6 * 3600.0
MIN_TOWNS = 3

_THING = r"(?:wires?|power lines?|limbs?|trees?|(?:utility |telephone )?poles?|branch(?:es)?)"
_STATE = (r"(?:down|arcing|sparking|burning|on fire|hanging|leaning|block\w*|across|"
          r"in the (?:middle|road|street|roadway)|on (?:a|the) (?:house|car|wires?|primar\w+|secondar\w+|roof))")
_SIGNS = (
    ("flooding", re.compile(r"\bflood(?:ed|ing)\b", re.I)),
    ("power out", re.compile(r"\bpower (?:is |are )?out\b|\bpower outages?\b", re.I)),
    ("wires", re.compile(rf"\b(?:wires?|power lines?)\b[^.?!]{{0,25}}\b{_STATE}\b|"
                         r"\b(?:down(?:ed)?|low[- ]hanging|hanging|arcing|sparking) (?:\w+ )?(?:wires?|power lines?)\b|"
                         r"\bwires? (?:with|on) (?:it|the primar\w+)", re.I)),
    ("trees", re.compile(rf"\b(?:limbs?|trees?|poles?|branch(?:es)?)\b[^.?!]{{0,25}}\b{_STATE}\b|"
                         r"\b(?:down(?:ed)?|fallen|hanging) (?:\w+ )?(?:trees?|limbs?|poles?)\b|"
                         r"\bremove (?:that|the|a) (?:tree|limb)\b", re.I)),
)
_NOT = re.compile(rf"\b(?:no|not|without|negative)\s+(?:\w+\s+){{0,2}}{_THING}\b", re.I)
# the Weather Service's words for weather that does this
WEATHER = re.compile(r"\b(?:wind|storm|flood|snow|ice|blizzard|hurricane|tornado|winter|thunderstorm)\b", re.I)
_SAID = {"trees": "trees", "wires": "wires", "flooding": "flooding", "power out": "power out"}


def signs(text: str) -> list[str]:
    """What storm damage one transmission reports: any of trees, wires,
    flooding, power out. [] for "no wires down"."""
    said = _NOT.sub(" ", text or "")
    return [k for k, p in _SIGNS if p.search(said)]


def gather(hits: list[dict], trust: float = 0.0) -> dict[str, dict]:
    """{town: {"kinds": [...], "first": ts, "last": ts}} from stored transmissions."""
    out: dict[str, dict] = {}
    for h in hits:
        town = h.get("town") or ""
        if not town or not h.get("transcript") or float(h.get("asr_conf") or 0.0) < trust:
            continue
        got = signs(h["transcript"])
        if not got:
            continue
        t = float(h["ts"])
        x = out.setdefault(town, {"kinds": [], "first": t, "last": t})
        x["kinds"] += [k for k in got if k not in x["kinds"]]
        x["first"], x["last"] = min(x["first"], t), max(x["last"], t)
    return out


def _and(items: list[str], word: str = "and") -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {word} {items[-1]}"


def damage_line(towns: dict[str, dict], home: str) -> str:
    """"trees or wires down in Framingham, Wayland and Acton; flooding in Natick"
    - his own town first, then in the order they were heard."""
    order = sorted(towns, key=lambda t: (t != home, towns[t]["first"]))
    parts = []
    down = [t for t in order if {"trees", "wires"} & set(towns[t]["kinds"])]
    if down:
        kinds = {k for t in down for k in towns[t]["kinds"]} & {"trees", "wires"}
        what = "trees or wires" if len(kinds) == 2 else next(iter(kinds))
        parts.append(f"{what} down in {_and(down)}")
    for k in ("flooding", "power out"):
        there = [t for t in order if k in towns[t]["kinds"]]
        if there:
            parts.append(f"{_SAID[k]} in {_and(there)}")
    return "; ".join(parts)
