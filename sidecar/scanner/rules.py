"""What one transmission says: which town and agency, what kind of incident,
where, which units, and whether it names a road he drives.

Pure functions over text; nothing here touches the network, the database or
the clock, so the gate can feed it a hundred dispatch lines in a second.

Written for plain-English Massachusetts dispatch as a machine transcript
renders it: "Engine 3, Ladder 1 respond to 45 Union Avenue for a reported
structure fire, smoke showing." The transcripts are imperfect - the audio
reaching the PC peaks around -35 dBFS and some channels are digital - so the
patterns are phrases a dispatcher actually says, never single loose words, and
a negation ("no entrapment", "nothing showing") is read before anything is
matched. Rules decide; the local model only rewrites a line for the ones the
rules already think matter.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache

import geo

# ---------------------------------------------------------------- labels
_FD = re.compile(r"\b(?:fd|fire|fireground|fgnd|fg|eng|engine|ladder|dist|district)\b", re.I)
_PD = re.compile(r"\b(?:pd|police|pol|msp|sp|state police|sheriff|cruiser)\b", re.I)
_EMS = re.compile(r"\b(?:ems|amb|ambulance|medic|medics|als|bls|rescue)\b", re.I)


@dataclass(frozen=True)
class Label:
    raw: str
    town: "geo.Town | None"
    agency: str            # "FD" | "PD" | "EMS" | ""

    @property
    def agency_word(self) -> str:
        return {"FD": "Fire", "PD": "Police", "EMS": "EMS"}.get(self.agency, "")

    @property
    def spoken(self) -> str:
        """'Framingham Fire', or the label as he typed it when no town matched."""
        if self.town:
            return f"{self.town.name} {self.agency_word}".strip()
        return (self.raw or "an unnamed channel").strip()


@lru_cache(maxsize=1024)
def parse_label(name: str) -> Label:
    """The town and agency behind a 16-character channel name he typed:
    "Framnghm FD" -> Framingham / FD, "Action PD" -> Acton / PD."""
    raw = (name or "").strip()
    agency = "FD" if _FD.search(raw) else "PD" if _PD.search(raw) else "EMS" if _EMS.search(raw) else ""
    try:
        town = geo.match_town(raw) if raw else None
    except Exception:
        town = None
    return Label(raw, town, agency)


# ---------------------------------------------------------------- incident types
@dataclass(frozen=True)
class Kind:
    key: str
    label: str             # how it is said: "a working fire"
    family: str            # fire | police | traffic | ems
    severity: int          # 1..10, higher is worse
    danger: bool           # active danger: URGENT near him, ALERT elsewhere in range


KINDS: dict[str, Kind] = {k.key: k for k in (
    Kind("multiple_alarm", "a multiple-alarm fire", "fire", 10, True),
    Kind("persons_trapped", "a fire with people trapped", "fire", 10, True),
    Kind("working_fire", "a working fire", "fire", 9, True),
    Kind("hazmat", "a hazardous-materials incident", "fire", 9, True),
    Kind("smoke_showing", "a structure fire with smoke showing", "fire", 8, True),
    Kind("water_rescue", "a water rescue", "fire", 7, False),
    Kind("structure_fire", "a reported structure fire", "fire", 6, False),
    Kind("gas_leak", "a gas leak", "fire", 4, False),
    Kind("brush_fire", "a brush fire", "fire", 4, False),
    Kind("vehicle_fire", "a vehicle fire", "fire", 4, False),
    Kind("small_fire", "a small fire", "fire", 3, False),
    Kind("smoke_investigation", "a smoke investigation", "fire", 3, False),
    Kind("odor", "an odor investigation", "fire", 3, False),
    Kind("co_alarm", "a carbon monoxide call", "fire", 3, False),
    Kind("wires_down", "wires down", "fire", 3, False),
    Kind("alarm", "a fire alarm", "fire", 2, False),
    # Several companies sent to one address with the call type lost in the
    # noise. Never matched from words: read() gives it when three or more
    # fire apparatus of two or more sorts are named and nothing else is.
    # Framingham Fire, 2026-11-14: "742 Eagle Rock Apartments. Engine one,
    # rescue one, tower one, ladder three, car two" reached nobody.
    Kind("fire_response", "a full fire response", "fire", 4, False),
    Kind("shots_fired", "shots fired", "police", 10, True),
    Kind("armed_person", "an armed person", "police", 9, True),
    Kind("pursuit", "a police pursuit", "police", 8, True),
    Kind("missing_child", "a missing child", "police", 8, True),
    Kind("bomb_threat", "a suspicious package", "police", 7, False),
    Kind("stabbing", "a stabbing", "police", 7, False),
    Kind("robbery", "a robbery", "police", 6, False),
    Kind("missing_person", "a missing person", "police", 5, False),
    # A description being read out (clothing, "on foot", "last seen"): someone
    # is being looked for - a missing person or a suspect. Wayland PD,
    # 2026-11-07: a 72-year-old woman who left MetroWest on foot, black hoodie.
    Kind("lookout", "police looking for someone", "police", 4, False),
    Kind("break_in", "a break-in", "police", 4, False),
    # His police calls (2026-11-07, his answer: "Medical calls, Police calls"):
    # each reaches him quietly from anywhere in his radius (severity 3).
    Kind("larceny", "a theft report", "police", 3, False),
    Kind("suspicious", "suspicious activity", "police", 3, False),
    Kind("disturbance", "a disturbance", "police", 3, False),
    Kind("welfare_check", "a well-being check", "police", 3, False),
    Kind("traffic_stop", "a traffic stop", "police", 3, False),
    Kind("entrapment", "a crash with entrapment", "traffic", 9, True),
    Kind("pedestrian_struck", "a pedestrian struck", "traffic", 7, False),
    Kind("rollover", "a rollover crash", "traffic", 6, False),
    Kind("road_closure", "a road closure", "traffic", 5, False),
    Kind("mva", "a crash", "traffic", 3, False),
    Kind("cardiac_arrest", "a cardiac arrest", "ems", 5, False),
    Kind("overdose", "an overdose", "ems", 4, False),
    # His medical calls (2026-11-07): the complaint is the detail he wants.
    Kind("unconscious", "someone unconscious", "ems", 4, False),
    Kind("breathing", "someone having trouble breathing", "ems", 4, False),
    Kind("chest_pain", "a chest pain call", "ems", 4, False),
    Kind("stroke", "a possible stroke", "ems", 4, False),
    Kind("seizure", "a seizure", "ems", 3, False),
    Kind("fall", "a fall", "ems", 3, False),
    Kind("medical", "a medical call", "ems", 3, False),
    # A station was toned out (a two-tone page) but the words after it could
    # not be named as any kind above. Never read from text: the desk gives it.
    Kind("paged_dispatch", "a dispatch", "fire", 3, False),
)}
_KIND_ORDER = {k: i for i, k in enumerate(KINDS)}
PAGED = "paged_dispatch"
TRAFFIC = {"entrapment", "pedestrian_struck", "rollover", "mva"}
# A burst on a fire channel is a kind with no words behind it.
BURST = Kind("activity_burst", "unusual activity", "fire", 5, False)

_P = lambda s: re.compile(s, re.I)  # noqa: E731
PATTERNS: dict[str, re.Pattern] = {
    "multiple_alarm": _P(r"\b(?:second|2nd|third|3rd|fourth|4th|fifth|5th|multiple)[- ]alarm\b"
                         r"|\b(?:strike|striking|struck|requesting|request|going to|go to|upgrade to|upgraded to)"
                         r"\s+(?:a\s+|the\s+)?(?:second|2nd|third|3rd)(?:\s+alarm)?\b"
                         r"|\b[2-5][- ]alarm(?:er)?\b"),
    "working_fire": _P(r"\bworking (?:fire|structure fire|house fire|building fire)\b|\bfully involved\b"
                       r"|\bheavy fire\b|\bflames? (?:showing|visible|through|from|coming)\b"
                       r"|\bfire (?:showing|through the roof|in the walls|extending|extension"
                       r"|on (?:the )?(?:first|second|third|1st|2nd|3rd) floor)\b"
                       r"|\bdefensive (?:operations?|attack|mode)\b|\ball hands\b"
                       # Framingham, 2026-12-11 17:37: "Looks like we might have
                       # our extension into the attic" - the fire spreading, unread
                       r"|\bextension (?:in)?to the (?:attic|walls?|roof|cockloft|second floor|third floor|exposure)\b"),
    # A chemical SMELL is an odor investigation, not a hazmat incident: on
    # 2026-12-10 at 01:54 a heating system's smell sounded on his phone as "a
    # hazardous-materials incident". A spill, leak or release still is one.
    "odor": _P(r"\b(?:chemical|unknown|strange|burning|electrical|foul) (?:odou?r|smell)s?\b"
               r"|\b(?:odou?r|smell) investigation\b"),
    "hazmat": _P(r"\b(?:haz ?mat|hazardous (?:materials?|spill|leak)|chemical (?:spill|leak|release)"
                 r"|fuel (?:spill|leak)|(?:oil|diesel|gasoline) spill|tanker (?:leak|rollover)"
                 r"|unknown (?:substance|powder)|white powder)\b"),
    "smoke_showing": _P(r"\bsmoke showing\b|\bheavy smoke\b|\bsmoke (?:coming |pushing )?from (?:the )?"
                        r"(?:roof|eaves|windows?|building|house|structure|second floor|attic|basement)\b"
                        r"|\bsmoke (?:in|filling) the (?:building|house|hallway|apartment)\b"),
    "water_rescue": _P(r"\b(?:water rescue|ice rescue|dive team|(?:person|someone|party|victim) in the water"
                       r"|(?:fell|fallen|went) (?:in|into|through) the (?:water|ice|lake|pond|river)"
                       r"|through the ice|drowning|capsized)\b"),
    # "residential fire alarm" / "fire activation" is an ALARM call: on
    # 2026-11-07 "...for the residential fire activation" became a structure
    # fire. The lookahead keeps those for the alarm pattern below.
    "structure_fire": _P(r"\b(?:structure|house|building|apartment|dwelling|residential|commercial|garage|barn) fire\b"
                         r"(?!\s+(?:alarm|activation|detector|system|panel|box|drill|inspection))"
                         r"|\bfire in (?:the |a )?(?:building|house|home|apartment|basement|attic|unit|garage)\b"
                         # (the old "reported fire" alternative lived here with no
                         # alarm lookahead: "a reported fire alarm activation" was a
                         # structure fire. The pattern below covers it, with one.)
                         # How Framingham dispatches one (2026-12-11 17:27, 8 Mellon
                         # St, and 14:12 as Parakeet's "Reporter Fire"): "Report of a
                         # possible fire." Both were missed. Not an alarm, a hydrant,
                         # or a "report of a firewall/firearm" (one word, so \b stops it).
                         r"|\breport(?:ed|er)?(?: of)? (?:a )?(?:possible |smoke and |structure )?fire\b"
                         r"(?!\s+(?:alarm|activation|detector|system|panel|box|drill|inspection|hydrant|lane"
                         r"|department|chief|station|extinguisher|truck|engine|marshal|prevention|code|watch|works?)\b)"),
    "gas_leak": _P(r"\b(?:gas (?:leak|odor|smell|main|line)|(?:odor|smell) of (?:natural )?gas|natural gas"
                   r"|struck (?:a )?gas (?:line|main))\b"),
    "brush_fire": _P(r"\b(?:brush|grass|woods|forest|wildland|leaf|field) fire\b"),
    "vehicle_fire": _P(r"\b(?:car|vehicle|auto|truck|bus|motorcycle) fire\b"
                       r"|\b(?:car|vehicle|truck) (?:is )?(?:on fire|fully involved|engulfed)\b"),
    "small_fire": _P(r"\b(?:chimney|kitchen|cooking|stove|oven|dumpster|trash|mulch|electrical|outlet) fire\b"
                     r"|\bfood on the stove\b"),
    "co_alarm": _P(r"\b(?:carbon monoxide|co (?:alarm|detector|reading|levels?|call)|c o (?:alarm|detector))\b"),
    "wires_down": _P(r"\b(?:wires? (?:down|arcing|burning)|(?:power|electrical|utility) lines? down"
                     r"|tree (?:down )?on (?:the )?wires|tree (?:on|into) (?:a )?(?:house|car|wires)"
                     r"|pole (?:down|snapped|sheared))\b"),
    "alarm": _P(r"\b(?:fire alarm|fire activation|alarm (?:activation|sounding|going off|system)|box alarm|master box"
                r"|municipal box|pull station|smoke detector|sprinkler (?:alarm|activation|head)"
                r"|water ?flow(?: alarm)?)\b"),
    # "shooting" alone is not a shooting. 2026-11-18, Ashland FIRE: "Just
    # watching copyright nine button shooting rather than the walk out" SOUNDED
    # on his phone as shots fired four miles away. The word counts only as a
    # thing reported ("a shooting", "they have shooting with a fatality") or
    # with what was shot ("shooting an AK-47"); five real lines in his own log
    # say it one of those ways, five garbled ones do not.
    "shots_fired": _P(r"\b(?:shots? fired|shots? (?:heard|being fired)|gun ?shots?|gun ?fire"
                      r"|(?:a|the|have|had|reported|possible|another|fatal) shooting(?! (?:range|star|for|unit|number))"
                      r"|shooting (?:with|victim|incident|scene|suspect|at \d|an? (?:ak[- ]?\d*|gun|rifle|firearm|weapon|pistol|handgun))"
                      r"|person shot|(?:has been|was|been|got) shot|gunshot wounds?|gsw|shot ?spotter)\b"),
    "armed_person": _P(r"\b(?:armed (?:person|subject|suspect|male|female|individual|man|woman|robbery|party)"
                       # subjects as dispatchers really say them: Wellesley PD, 2026-12-06,
                       # "Somebody with a knife chasing them around" and "he was holding a
                       # knife" made no call at all
                       r"|(?:man|male|female|woman|subject|person|party|someone|somebody|anybody|anyone|suspect"
                       r"|guy|individual|he|she|they)(?: was| is|'s| were| are)? (?:with|armed with|holding"
                       r"|waving|brandishing) (?:a )?(?:gun|firearm|handgun|pistol|rifle|shotgun|knife|machete|weapon)"
                       r"|brandish(?:ed|ing)? (?:a )?(?:gun|firearm|knife|weapon)|weapon (?:involved|showing|displayed)"
                       r"|(?:gun|knife) involved|threatening (?:\w+ )?with (?:a )?(?:gun|knife))\b"),
    "pursuit": _P(r"\b(?:in pursuit|pursuit|pursuing|chasing (?:a|the) (?:vehicle|suspect|car)"
                  r"|fail(?:ed|ing)? to stop|refus(?:ed|ing) to stop|fled on foot"
                  r"|fleeing (?:police|officers|on foot|northbound|southbound|eastbound|westbound))\b"),
    "missing_child": _P(r"\b(?:missing|lost|runaway|endangered) (?:child|kid|juvenile|boy|girl|toddler|infant|baby"
                        r"|teen(?:ager)?|(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
                        r"|thirteen)[- ]year[- ]old)\b|\bamber alert\b"
                        r"|\b(?:child|kid|toddler|juvenile) (?:is |has gone |went )?(?:missing|unaccounted for|wandered off)\b"
                        r"|\bcan(?:not|'t) find (?:her|his|their) (?:child|son|daughter|kid)\b"),
    "bomb_threat": _P(r"\b(?:bomb threat|suspicious package|suspicious device|explosive device)\b"),
    "stabbing": _P(r"\b(?:stabbing|stabbed|stab wounds?|knife wound|slashed)\b"),
    "robbery": _P(r"\b(?:robbery|robbed|hold ?up|carjack(?:ed|ing)?|bank alarm)\b"),
    "missing_person": _P(r"\bmissing (?:person|party|elderly|adult|man|woman|male|female|resident|patient|hiker)\b"
                         r"|\b(?:wandered off|walked away from)\b|\bsilver alert\b"
                         r"|\bendangered (?:adult|elderly|person)\b"
                         r"|\b(?:eloped|elopement)\b"
                         r"|\bleft (?:the )?(?:hospital|facility|nursing home|group home|rehab) (?:on foot|against)"
                         r"|\bsection 12\b|\bat[- ]risk (?:adult|elder|person|female|male|woman|man)\b"),
    "lookout": _P(r"\b(?:be on the lookout|bolo|last seen (?:wearing|in|heading|walking|on|at)"
                  r"|last known (?:location|direction)|(?:fled|left|walking|last seen|took off) on foot)\b"
                  r"|\bwearing (?:a |an )?(?:black|white|gray|grey|red|blue|green|dark|light|yellow|orange|brown"
                  r"|pink|purple|tan|navy)(?: and \w+)? (?:hoodie|hooded sweatshirt|sweatshirt|jacket|coat|shirt"
                  r"|t-shirt|hat|beanie|pants|jeans|shorts|dress|vest)\b"),
    "break_in": _P(r"\b(?:b ?(?:and|&|n) ?e|breaking and entering|break[- ]?in|burglary|burglar alarm"
                   r"|house break|forced entry|broke into|breaking into)\b"),
    "disturbance": _P(r"\b(?:disturbance|fight|fighting|domestic|assault(?:ed)?|altercation|disorderly"
                      r"|noise complaint|trespass(?:ing)?|unwanted (?:party|guest|person))\b"),
    "larceny": _P(r"\b(?:larceny|shoplift(?:ing|er|ed)?|theft|stolen|steal(?:ing)?|pick ?pocket(?:ed)?"
                  r"|(?:took|grabbed|snatched) (?:her|his|my|a|the) (?:purse|wallet|phone|bag|bike|package))\b"),
    "suspicious": _P(r"\bsuspicious (?:person|vehicle|activity|male|female|party|car|individual|circumstances"
                     r"|subject|people|truck|van)\b|\bsuspicious(?:ly)? (?:looking|acting)\b|\bprowler\b"),
    "welfare_check": _P(r"\b(?:(?:well[- ]?being|wellness|welfare) check(?:ed|ing|s)?|check (?:on )?(?:the )?"
                        r"(?:well[- ]?being|welfare)|check on (?:a|an|the) (?:elderly|resident|party|male|female))\b"),
    "traffic_stop": _P(r"\b(?:traffic stop|motor vehicle stop|m ?v stop|car stop|vehicle stop|pulled (?:over|him over"
                       r"|her over|a car over|a vehicle over)|stopping a (?:car|vehicle))\b"),
    "entrapment": _P(r"\b(?:entrapment|entrapped|trapped|pinned (?:in|under)|extrication|extricate|jaws of life"
                     r"|cut (?:him|her|them) out|heavy rescue)\b"),
    "pedestrian_struck": _P(r"\b(?:pedestrian (?:struck|hit|down|versus|vs\.?|accident)|ped (?:struck|hit|versus)"
                            r"|(?:struck|hit) by a (?:car|vehicle|truck|bus|train)"
                            r"|car (?:versus|vs\.?|into|hit) (?:a )?(?:pedestrian|ped|person|bicyclist|cyclist|bike)"
                            r"|(?:bicyclist|cyclist|bicycle|bike) (?:struck|hit|versus|vs\.?))\b"),
    "rollover": _P(r"\b(?:roll ?over|rolled over|on (?:its|it's|the) (?:roof|side)|overturned|flipped(?: over)?)\b"),
    "road_closure": _P(r"\b(?:road (?:is |will be )?(?:closed|closure|shut down|blocked)"
                       r"|clos(?:e|ing|ed)(?: down)? (?:the )?(?:road|street|route|ramp|lanes?|highway"
                       r"|intersection|exit|on ?ramp|off ?ramp)"
                       r"|shut(?:ting)? down (?:the )?(?:road|street|route|highway|traffic|lanes?|ramp)"
                       r"|all lanes (?:are )?(?:blocked|closed|shut)|(?:two|both|three|several|multiple) lanes"
                       r" (?:are )?(?:blocked|closed)|detour(?:ing)? traffic"
                       r"|traffic (?:is |being )?(?:stopped|blocked|diverted|detoured))\b"),
    "mva": _P(r"\b(?:m ?v ?a|motor vehicle (?:accident|crash|collision)|car (?:accident|crash)|crash(?:ed)?"
              r"|collision|accident(?! report)|two[- ]car|(?:two|three|multi)[- ]vehicle"
              r"|(?:car|vehicle|truck|motorcycle|suv) (?:versus|vs\.?|into)"
              r"|(?:into|hit|struck) (?:a |the )?(?:pole|tree|guardrail|guard rail"
              r"|jersey barrier|wall)|hit and run)\b"),
    "cardiac_arrest": _P(r"\b(?:cardiac arrest|cpr (?:in progress|being done|started)|(?:performing|doing|started) cpr"
                         r"|not breathing|no pulse|pulseless|full arrest|code (?:blue|99)|apneic)\b"),
    "overdose": _P(r"\b(?:overdose|over dose|narcan|naloxone|possible o ?d)\b"),
    "unconscious": _P(r"\b(?:unconscious|unresponsive|passed out|syncop(?:e|al)|fainted|fainting)\b"),
    "breathing": _P(r"\b(?:difficulty breathing|trouble breathing|shortness of breath|short of breath"
                    r"|respiratory (?:distress|problems?|issues?)|can(?:not|'t) breathe|labored breathing"
                    r"|having (?:a hard time|trouble) breathing|asthma attack)\b"),
    "chest_pain": _P(r"\b(?:chest pains?|heart attack|cardiac (?:symptoms|issue|problem|complaint))\b"),
    "stroke": _P(r"\b(?:stroke|cva|slurred speech|facial droop|stroke symptoms)\b"),
    "seizure": _P(r"\b(?:seiz(?:ure|ures|ing)|convuls(?:ion|ions|ing))\b"),
    "fall": _P(r"\b(?:fell|fallen|has fallen|(?:a|the) fall\b(?! (?:alarm|season))|fall victim|slip(?:ped)? and fell"
               r"|lift assist|fell down)\b"),
    "medical": _P(r"\bmedical[.,]? (?:at |for |on )?(?:\d|(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven"
                  r"|twelve|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)\b)"
                  r"|\b(?:medical (?:call|emergency|aid|alarm|assist(?:ance)?)|for a medical|ems call|sick (?:person"
                  r"|party|male|female|child)|abdominal pains?|allergic reaction|diabetic(?: emergency| problem)?"
                  r"|bleeding|laceration|psych(?:iatric)? (?:emergency|eval(?:uation)?)|mental health"
                  r"|emotionally disturbed|intoxicated (?:person|party|male|female)|nose ?bleed"
                  r"|dizz(?:y|iness)|vomiting|back pain|head injury)\b"),
}

# Read BEFORE anything is matched: "no entrapment", "nobody is trapped",
# "negative for fire extension" must not read as the thing they deny.
_NEGATED = (r"(?:entrapment|entrapped|trapped|injur\w*|injuries|fire|smoke|flames?|extension|hazards?|shots?|"
            r"weapons?|gun|knife|pursuit|unconscious|unresponsive|chest pains?|seizures?|bleeding|stolen|"
            r"suspicious|breathing problems?|difficulty breathing|trouble breathing)")
_NEG = re.compile(
    r"\b(?:no|negative(?: for)?|not|nobody|no one|without|nothing)\s+"
    r"(?:(?:a|an|the|any|one|more|further|visible|working|reported|is|are|was|were|signs? of|"
    r"fire|for)\s+){0,3}"
    rf"{_NEGATED}\b"
    # "no smoke or fire showing" denies both, and the "showing" with them
    rf"(?:\s+(?:or|and|nor)\s+(?:any\s+)?{_NEGATED}\b)*(?:\s+(?:showing|visible|evident))?", re.I)
# The traffic says it is over. Read per transmission; a transmission that says
# both "working fire" and "under control" is a report about a fire, not a stand-down.
RESOLVED = re.compile(
    r"\b(?:false alarm|nothing (?:showing|found|evident|visible|on arrival)|unfounded|under control"
    r"|knock ?down|knocked down|fire (?:is )?(?:out|knocked down|under control)|all clear"
    r"|(?:units?|engines?|companies|everyone|all units) (?:can |may )?(?:clear|return|go back)"
    r"|clearing (?:the )?scene|(?:back|returning) (?:in|to) (?:service|quarters)"
    r"|cancel (?:all units|the call|that call)|disregard|code 4|unable to locate|gone on arrival"
    # "stand down" only for everyone. Every one of the nine heard by 2026-12-11
    # was said to ONE unit ("Hey one, stand down", "you can stand down") - and
    # that closed the whole Pike crash, so the next dispatch became a second
    # sounding "crash" message (12-11 05:34).
    r"|(?:all (?:units|companies|engines|apparatus)|everyone|everybody|units|companies) (?:can |may |should )?stand ?down"
    r"|stand ?down (?:all|everyone|everybody)"
    r"|no longer needed|accidental activation|burnt food)\b", re.I)
_STRUCTURE = re.compile(r"\b(?:structure|house|home|building|apartment|dwelling|residence|residential|"
                        r"commercial|condo|duplex|roof|attic|basement|eaves|floor|garage)\b", re.I)
_VEHICLE = re.compile(r"\b(?:car|vehicle|auto|truck|bus|motorcycle)\b", re.I)
_ELEVATOR = re.compile(r"\belevator\b", re.I)
_CONFIRMED = re.compile(r"\b(?:confirm(?:ed|ing)?|we have|we've got|got)\b", re.I)

# ---------------------------------------------------------------- spoken numbers
_ONES = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
         "eight": 8, "nine": 9}
_TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}


_NUMBER_WORDS = set(_ONES) | set(_TEENS) | set(_TENS) | {"hundred"}


def _spoken_number(words: list[str]) -> tuple[int | None, int]:
    """'four ninety five' -> (495, 3), 'one twenty six' -> (126, 3),
    'one hundred twenty six' -> (126, 4), 'twenty seven' -> (27, 2), 'nine' -> (9, 1)."""
    w = [x.strip("-,.") for x in words[:5]]

    def tens_at(i: int) -> tuple[int | None, int]:
        if i < len(w) and w[i] in _TENS:
            v = _TENS[w[i]]
            if i + 1 < len(w) and w[i + 1] in _ONES and _ONES[w[i + 1]] > 0:
                return v + _ONES[w[i + 1]], 2
            return v, 1
        if i < len(w) and w[i] in _TEENS:
            return _TEENS[w[i]], 1
        return None, 0

    if not w:
        return None, 0
    if w[0] in _ONES:
        if len(w) > 2 and w[1] == "hundred":
            t, n = tens_at(2)
            return _ONES[w[0]] * 100 + (t or 0), 2 + n
        t, n = tens_at(1)
        if t is not None:
            return _ONES[w[0]] * 100 + t, 1 + n          # "four ninety five"
        return _ONES[w[0]], 1
    return tens_at(0)


_NUM_WORD = "|".join(list(_ONES) + list(_TEENS) + list(_TENS) + ["hundred"])
_SPOKEN_AFTER = re.compile(rf"\b(route|rt|rte|interstate|highway|exit|i)\s+((?:(?:{_NUM_WORD})[\s-]+)*(?:{_NUM_WORD}))\b",
                           re.I)
# Highways people name by number alone, said the way people say them.
_BARE_HIGHWAYS = {"four ninety five": "495", "one twenty eight": "128", "two ninety": "290"}


def normalise(text: str) -> str:
    """Lower case, one space, highway numbers as digits ('route nine' -> 'route 9')."""
    t = re.sub(r"\s+", " ", (text or "").lower()).strip()
    for said, digits in _BARE_HIGHWAYS.items():
        t = re.sub(rf"\b{said}\b", digits, t)

    def one(m: "re.Match") -> str:
        v, _n = _spoken_number(re.split(r"[\s-]+", m.group(2)))
        return f"{m.group(1)} {v}" if v is not None else m.group(0)
    t = _SPOKEN_AFTER.sub(one, t)
    return re.sub(r"\b(?:rt|rte)\.?\s+(\d)", r"route \1", t)


# ---------------------------------------------------------------- his roads
# Route 9, 30, 126, 135, 20, 27, 85, I-90 (the Pike), I-95/128, I-495, Route 290.
_ROUTE_NAMES = {"9": "Route 9", "20": "Route 20", "27": "Route 27", "30": "Route 30", "85": "Route 85",
                "126": "Route 126", "135": "Route 135", "290": "Route 290", "90": "the Mass Pike",
                "95": "Route 128", "128": "Route 128", "495": "Route 495"}
_ROUTE_RE = re.compile(r"\b(?:route|highway|state route)\s+(9|20|27|30|85|126|135|290|128|495|95|90)\b"
                       r"|\b(?:i|interstate)[\s-]*(90|95|495|290)\b"
                       r"|\b(128|495|290)\s+(?:north|south|east|west)(?:bound)?\b"
                       r"|\b(?:on|onto|off) (128|495|290)\b", re.I)
_PIKE = re.compile(r"\b(?:mass(?:achusetts)? ?pike|masspike|the pike|turnpike)\b", re.I)
# Local names for his routes, only in the towns where the name IS the route.
_ROAD_ALIASES = (
    (re.compile(r"\bworcester (?:road|rd|street|st)\b", re.I), "Route 9",
     {"Framingham", "Natick", "Wellesley", "Southborough", "Westborough", "Shrewsbury", "Newton"}),
    (re.compile(r"\bboston post (?:road|rd)\b", re.I), "Route 20",
     {"Sudbury", "Wayland", "Marlborough", "Weston", "Waltham", "Northborough"}),
    (re.compile(r"\bcochituate (?:road|rd)\b", re.I), "Route 30", {"Framingham", "Wayland"}),
    (re.compile(r"\bcommonwealth (?:avenue|ave)\b", re.I), "Route 30", {"Newton"}),
    (re.compile(r"\b(?:concord|hollis) (?:street|st)\b", re.I), "Route 126", {"Framingham", "Ashland"}),
    (re.compile(r"\bwaverl(?:e)?y (?:street|st)\b", re.I), "Route 135", {"Framingham"}),
)


def my_roads(text: str, town: str = "") -> list[str]:
    """The roads he drives that this text names, as he would say them."""
    t = normalise(text)
    out: list[str] = []
    for m in _ROUTE_RE.finditer(t):
        num = next(g for g in m.groups() if g)
        name = _ROUTE_NAMES.get(num)
        if name and name not in out:
            out.append(name)
    if _PIKE.search(t) and "the Mass Pike" not in out:
        out.append("the Mass Pike")
    for rx, name, towns in _ROAD_ALIASES:
        if town in towns and rx.search(t) and name not in out:
            out.append(name)
    return out


# ---------------------------------------------------------------- addresses and units
_SUFFIX = {"street": "St", "st": "St", "avenue": "Ave", "ave": "Ave", "road": "Rd", "rd": "Rd",
           "drive": "Dr", "dr": "Dr", "lane": "Ln", "ln": "Ln", "way": "Way", "court": "Ct", "ct": "Ct",
           "place": "Pl", "pl": "Pl", "boulevard": "Blvd", "blvd": "Blvd", "circle": "Cir", "cir": "Cir",
           "terrace": "Ter", "ter": "Ter", "parkway": "Pkwy", "pkwy": "Pkwy", "highway": "Hwy",
           "square": "Sq", "sq": "Sq", "path": "Path", "turnpike": "Tpke", "plaza": "Plaza", "row": "Row"}
_SPOKEN_SUFFIX = {"St": "Street", "Ave": "Avenue", "Rd": "Road", "Dr": "Drive", "Ln": "Lane", "Ct": "Court",
                  "Pl": "Place", "Blvd": "Boulevard", "Cir": "Circle", "Ter": "Terrace", "Pkwy": "Parkway",
                  "Hwy": "Highway", "Sq": "Square", "Tpke": "Turnpike"}
_UNIT_WORDS = {"engine", "ladder", "rescue", "medic", "ambulance", "truck", "tower", "squad", "tanker",
               "brush", "forestry", "marine", "boat", "battalion", "deputy", "district", "car", "unit",
               "cruiser", "sector", "sergeant", "lieutenant", "captain", "k9", "box", "exit", "station"}
_STOP = _UNIT_WORDS | {
    "respond", "responding", "response", "to", "for", "at", "on", "in", "the", "a", "an", "with", "and",
    "of", "units", "report", "reported", "reporting", "caller", "from", "by", "near", "is", "are", "was",
    "be", "structure", "fire", "smoke", "showing", "alarm", "crash", "accident", "mva", "route", "rt",
    "eastbound", "westbound", "northbound", "southbound", "area", "vicinity", "police", "please", "go",
    "going", "that", "this", "there", "here", "out", "up", "down", "just", "we", "have", "got", "its",
    "it's", "who", "what", "off", "into", "onto", "under", "over", "corner", "front", "rear", "side",
    "behind", "across", "possible", "working", "heavy", "house", "building", "apartment", "car's",
    "vehicle", "person", "party", "male", "female", "en", "enroute", "copy", "received", "okay", "ok",
}
_DIRS = {"eastbound", "westbound", "northbound", "southbound"}
_UNIT_RE = re.compile(r"\b(engine|ladder|rescue|medic|ambulance|truck|tower|squad|tanker|brush|forestry|marine"
                      r"|battalion|deputy|car|cruiser)\s*(\d{1,3})\b", re.I)


def _title(words: list[str]) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in words)


_COMPASS = {"north", "south", "east", "west"}
_ABBREV = {"st.", "mt.", "dr.", "ft."}         # "St. Mary's Road": this dot ends no sentence
# "Seven Hills Road" is a name, not number 7 on Hills Road
_COUNTED = {"hills", "springs", "oaks", "corners", "mile", "miles", "pines", "elms", "rivers", "acre", "acres"}
# before a spoken number these make it part of a garbled unit ("And one. Union
# Street" is Engine 1), so the street is kept and the number is not a house
_NOT_A_HOUSE = {"and", "an", "a", "en", "or", "route"}


def _house_words(name: list[str], before: str) -> tuple[str, list[str]]:
    """A house number said in words at the front of a street name: 'nine mary'
    -> ('9', ['mary']). "Medical. Nine Mary Drive" reached his phone as
    "Medical Nine Mary Drive" (2026-12-22)."""
    v, used = _spoken_number(name)
    if v is None or used >= len(name) or name[used] in _COUNTED:
        return "", name
    if before.strip(".").isdigit():
        return "", name                        # "1598 Seven Old Avenue" has its number already
    if v == 0 or before.strip(".") in _UNIT_WORDS | _NOT_A_HOUSE:
        return "", name[used:]
    return str(v), name[used:]


def _street_spans(tokens: list[str]) -> list[dict]:
    """Street names (and 'Route 9') found in a token list, in order."""
    spans = []
    i = 0
    floor = 0              # tokens before this belong to a route already read
    while i < len(tokens):
        tok = tokens[i]
        if tok == "route" and i + 1 < len(tokens) and tokens[i + 1].isdigit():
            end = i + 1
            nxt = [t.strip(".") for t in tokens[end + 1:end + 3]] + ["", ""]
            d = nxt[0] if nxt[0] in _DIRS else ""
            if nxt[0] in _COMPASS and nxt[1] in _COMPASS:
                d = nxt[0] + "bound"           # "Route 9 West, North Main Street": the west is the route's
            floor = end + (2 if d else 1)
            spans.append({"start": i, "end": end + (1 if d else 0), "name": f"Route {tokens[i + 1]}",
                          "key": f"route {tokens[i + 1]}", "dir": d})
            i = end + 1
            continue
        if tok.rstrip(".") in _SUFFIX and i > 0:
            name: list[str] = []
            j = i - 1
            while j >= floor and (len(name) < 3 or (name[0] in _NUMBER_WORDS
                                                    and tokens[j].strip(".") in _NUMBER_WORDS)):
                w = tokens[j].strip(".'")
                if not w.isalpha() or w in _STOP:
                    break
                if name and tokens[j].endswith(".") and tokens[j] not in _ABBREV:
                    break                      # "Medical. Carlton Road": the last sentence is not the street
                if w == "medical" and name and name[0] != "center":
                    break                      # the dispatcher's word for the call, not a street
                name.insert(0, w)
                j -= 1
            house = ""
            if name:
                said = len(name)
                house, name = _house_words(name, tokens[j] if j >= 0 else "")
                j += said - len(name)
            if name:
                suf = _SUFFIX[tok.rstrip(".")]
                spans.append({"start": j + 1, "end": i, "name": f"{_title(name)} {suf}",
                              "key": f"{' '.join(name)} {suf.lower()}", "dir": "", "house": house})
        i += 1
    return spans


# Police and fire spelling alphabets (APCO and NATO). Two of these beside a
# "street" mean a plate or a name is being spelled out: "Master 3, Fox drive,
# Charlie, Romeo 213" was a licence plate, not 3 Fox Drive (2026-11-07).
_PHONETIC = {"adam", "boy", "charlie", "david", "edward", "frank", "george", "henry", "ida", "john",
             "king", "lincoln", "mary", "nora", "ocean", "paul", "queen", "robert", "sam", "tom",
             "victor", "william", "xray", "young", "zebra", "alpha", "bravo", "delta", "echo",
             "foxtrot", "golf", "hotel", "india", "juliet", "kilo", "lima", "mike", "november", "oscar",
             "papa", "quebec", "romeo", "sierra", "tango", "uniform", "whiskey", "yankee", "zulu"}


def _capitals(text: str) -> tuple[set[str], set[str]]:
    """(words written with a capital anywhere, words with a capital that is
    not just the start of a sentence), lowercased. Parakeet writes names with
    capitals, so a street it heard as a name is in here and "why do you cut
    it about one place" is not."""
    anywhere: set[str] = set()
    inner: set[str] = set()
    for m in re.finditer(r"[A-Za-z][A-Za-z']*", text or ""):
        w = m.group(0)
        if not w[0].isupper():
            continue
        anywhere.add(w.lower())
        before = text[:m.start()].rstrip()
        if before and before[-1] not in ".!?":
            inner.add(w.lower())
    return anywhere, inner


_PLATE_WORD = re.compile(r"^(?:plate|plates|registration|reg|tag|tags|mass|ma)$")


def _plate_side(words: list[str], house: str = "") -> bool:
    """Two spelling-alphabet words on one side of a 'street', with a plate
    in play - a number on that side other than the house number, or the word
    plate/registration/tag nearby. "Caller is John Young at 45 Union Avenue"
    is two names and an address; "Fox drive, Charlie, Romeo 213" is a plate."""
    w = [x.strip(".,'") for x in words]
    if sum(1 for x in w if x in _PHONETIC) < 2:
        return False
    return any(_PLATE_WORD.match(x) for x in w) or any(re.search(r"\d", x) and x != house for x in w)


def _said_twice(tokens: list[str], start: int, end: int) -> bool:
    """"Medical 32 book street. 32 book street.": a numbered street given twice
    is an address even when the recogniser wrote it in small letters."""
    if start < 1 or not re.fullmatch(r"\d{1,5}", tokens[start - 1]):
        return False
    want = [t.strip(".") for t in tokens[start - 1:end + 1]]
    bare = [t.strip(".") for t in tokens]
    return sum(bare[i:i + len(want)] == want for i in range(len(bare))) >= 2


def _believable(span: dict, tokens: list[str], cased: bool, caps: tuple[set[str], set[str]]) -> dict | None:
    """This 'street' as a street, or None. None when it sits inside a
    spelled-out plate. When the transcript has capitals, the words in front
    that were not written as a name are trimmed off ("the caller states
    Union Avenue" -> Union Avenue; "cut it about one place" -> nothing)."""
    start, end = span["start"], span["end"]
    house = tokens[start - 1] if start >= 1 and re.fullmatch(r"\d{1,5}[a-z]?", tokens[start - 1]) else ""
    window = tokens[max(0, start - 6):start] + tokens[end + 1:end + 6]
    if _plate_side(tokens[max(0, start - 6):start], house) or _plate_side(tokens[end + 1:end + 6]) or \
            (any(_PLATE_WORD.match(x.strip(".,'")) for x in window) and
             sum(1 for x in window if x.strip(".,'") in _PHONETIC) >= 2):
        return None
    if span["name"].startswith("Route"):
        return span
    if len("".join(span["key"].split()[:-1])) < 2:
        return None                    # "G Street": a letter the radio dropped a name around
    if not cased or _said_twice(tokens, start, end):
        return span
    anywhere, inner = caps
    name = span["key"].split()[:-1]
    while name and name[0] not in anywhere:
        name.pop(0)                    # junk in front of the name: drop it, keep the street
    suffix = tokens[end].rstrip(".")
    if not name or not all(w in anywhere for w in name) or not (any(w in inner for w in name) or suffix in inner):
        return None
    if len(name) == len(span["key"].split()) - 1:
        return span
    suf = span["name"].split()[-1]
    return {"start": end - len(name), "end": end, "name": f"{_title(name)} {suf}",
            "key": f"{' '.join(name)} {suf.lower()}", "dir": span.get("dir", "")}


def extract_address(text: str) -> tuple[str, str]:
    """(address as written, street key for merging). A house number and a
    street first, then an intersection, then a route with its direction, then
    a street on its own. ('', '') when the transmission names no place."""
    t = normalise(text)
    tokens = re.findall(r"[a-z0-9][a-z0-9'.]*|&", t)
    cased = any(c.isupper() for c in text or "") and any(c.islower() for c in text or "")
    caps = _capitals(text)
    spans = [b for b in (_believable(s, tokens, cased, caps) for s in _street_spans(tokens)) if b]
    # a house number: digits right before the street, not a unit's number
    for s in spans:
        k = s["start"] - 1
        if k >= 0 and re.fullmatch(r"\d{1,5}[a-z]?", tokens[k]) and not s["name"].startswith("Route"):
            if k >= 1 and (tokens[k - 1] in _UNIT_WORDS or tokens[k - 1] == "route"):
                continue
            return f"{tokens[k].upper() if tokens[k][-1:].isalpha() else tokens[k]} {s['name']}", s["key"]
        if s.get("house"):
            return f"{s['house']} {s['name']}", s["key"]
    for a, b in zip(spans, spans[1:]):
        joint = tokens[a["end"] + 1] if b["start"] - a["end"] == 2 else ""
        if joint in ("and", "&", "at", "near", "by"):
            first = f"{a['name']} {a['dir']}".strip()
            return f"{first} {'at' if joint in ('at', 'near', 'by') else 'and'} {b['name']}", a["key"]
    for s in spans:
        if s["name"].startswith("Route"):
            return (f"{s['name']} {s['dir']}".strip(), s["key"])
    if spans:
        return spans[0]["name"], spans[0]["key"]
    return "", ""


def spoken_address(address: str) -> str:
    """'45 Union Ave' -> '45 Union Avenue', for the voice."""
    words = (address or "").split()
    return " ".join(_SPOKEN_SUFFIX.get(w, w) for w in words)


_UNIT_WORD_RE = re.compile(r"\b(engine|ladder|rescue|medic|ambulance|truck|tower|squad|tanker|brush|forestry"
                           r"|marine|battalion|deputy|car|cruiser)\s+(one|two|three|four|five|six|seven|eight"
                           r"|nine|ten|eleven|twelve)\b", re.I)


def extract_units(text: str) -> list[str]:
    """'Engine 3, Ladder 1' - and the way Parakeet often writes them, 'car
    three, ambulance one' (2026-11-07, Sudbury FD)."""
    found: list[tuple[int, str]] = []
    for m in _UNIT_RE.finditer(text or ""):
        found.append((m.start(), f"{m.group(1).title()} {m.group(2)}"))
    words = {**_ONES, **_TEENS}
    for m in _UNIT_WORD_RE.finditer(text or ""):
        found.append((m.start(), f"{m.group(1).title()} {words[m.group(2).lower()]}"))
    out: list[str] = []
    for _pos, u in sorted(found):
        if u not in out:
            out.append(u)
    return out[:8]


# ---------------------------------------------------------------- the details
# What a call is like, beyond what kind it is: the facts he would want on his
# phone ("2 vehicles, one patient, transported to MetroWest"). Each is a short
# phrase, said only when the words are there - never inferred.
_HOSPITALS = (("metrowest", "MetroWest"), ("metro west", "MetroWest"), ("framingham union", "MetroWest"),
              ("leonard morse", "Leonard Morse"), ("newton wellesley", "Newton-Wellesley"),
              ("newton-wellesley", "Newton-Wellesley"), ("emerson", "Emerson"), ("marlborough hospital",
              "Marlborough Hospital"), ("marlboro hospital", "Marlborough Hospital"), ("milford", "Milford"),
              ("umass", "UMass Memorial"), ("u mass", "UMass Memorial"), ("mass general", "Mass General"),
              ("mgh", "Mass General"), ("beth israel", "Beth Israel"), ("st. elizabeth", "St. Elizabeth's"),
              ("saint elizabeth", "St. Elizabeth's"), ("brigham", "the Brigham"), ("children's", "Children's"))
_N = r"(one|two|three|four|five|1|2|3|4|5)"
_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_NOT_A_CAR = r"(?! (?:garage|fire|seat|lot|port|wash|one|two|three|four|five|\d))"
_DETAILS: tuple[tuple[re.Pattern, str], ...] = tuple((re.compile(p, re.I), d) for p, d in (
    (r"\bhit[- ]and[- ]run\b", "hit and run"),
    (rf"\b(?:single|one|1)[- ]?(?:car|vehicle)\b{_NOT_A_CAR}", "1 vehicle"),
    (rf"\b{_N}[- ]?(?:car|vehicle)s?\b{_NOT_A_CAR}", "{n} vehicles"),
    (r"\bno (?:apparent |reported |visible )?injur(?:y|ies)\b|\bnegative (?:for )?injur|\buninjured\b"
     r"|\bno one (?:is |was )?(?:hurt|injured)\b", "no injuries"),
    (r"\bnon[- ]?life[- ]threatening\b", "non-life-threatening injuries"),
    (r"\bminor injur", "minor injuries"),
    (r"\b(?:serious|severe|life[- ]threatening|critical) injur|\bseriously (?:injured|hurt)\b", "serious injuries"),
    (rf"\b{_N} patients?\b", "{n} patient(s)"),
    (r"\b(?:unconscious|unresponsive)\b", "someone unconscious"),
    (r"\bconscious and breathing\b", "conscious and breathing"),
    (r"\bcpr\b", "CPR in progress"),
    (r"\brefus(?:ed|es|ing|al)\s+(?:of\s+)?(?:transport|treatment|care|medical|ems|to be (?:seen|transported))"
     r"|\b(?:patient|pt|party|male|female)\s+(?:is\s+)?refus\w*|\bsigned (?:a |the )?refusal", "a patient refused transport"),
    (r"\bairbags? (?:were |was |have |had |all )?(?:deployed|went off|are out)\b|\bairbag deployment\b",
     "airbags deployed"),
    (r"\bfront[- ]end damage\b", "front-end damage"),
    (r"\b(?:heavy|major|significant|extensive) damage\b", "heavy damage"),
    (r"\bminor damage\b", "minor damage"),
    (r"\bdisabled (?:vehicle|car)\b", "a disabled vehicle"),
    (r"\b(?:doesn'?t|does not|don'?t|do not) (?:wish|want) to (?:file|make|pursue) (?:a |the )?report\b",
     "no report wanted"),
    (r"\bfluids? (?:on|across|in|all over) (?:the )?(?:road|roadway|street|pavement|lanes?|ground)\b"
     r"|\bleaking fluids?\b|\bfluids? leak", "fluids on the road"),
    (r"\btow (?:truck|requested)\b|\brequest(?:ing)? a tow\b|\bneed a tow\b", "tow requested"),
    (r"\b(?:lanes?|road|roadway|street) (?:is |are )?(?:blocked|closed|shut down)\b|\bblocking (?:the |a )?lane",
     "road blocked"),
    (r"\b(?:fire|flames) (?:showing|visible|through the roof)\b|\bfully involved\b", "fire showing"),
    (r"\bsmoke (?:showing|visible|in the (?:building|house|basement))\b", "smoke showing"),
    (r"\bnothing (?:showing|found|evident)\b", "nothing showing"),
    (r"\b(?:everyone|everybody|all occupants|occupants) (?:is |are )?out\b", "everyone out"),
    (r"\bon (?:scene|location)\b", "units on scene"),
    (r"\bmutual aid\b", "mutual aid"),
    (r"\bpolice (?:requested|needed|to respond)\b|\brequest(?:ing)? (?:pd|police)\b", "police requested"),
))
# "they would like her transport it back" is a wish, not a transport: only
# the words for one happening count
_TRANSPORT = re.compile(r"\b(?:transporting|transported|being transported|transport to)\b", re.I)
# A clause about the past is history, not this call ("this party was
# transported there last night", Wayland PD 2026-11-07)
_PAST = re.compile(r"\b(?:last night|yesterday|last week|the other day|earlier today|previously|prior to)\b")
# Who is being described - for a lookout, a missing person, a patient
_AGE = re.compile(r"\b(\d{1,3})[- ](?:year|yr)s?[- ]old (male|female|man|woman|boy|girl)\b")
_CLOTHES = re.compile(r"\bwearing (?:a |an )?((?:black|white|gray|grey|red|blue|green|dark|light|yellow|orange|brown"
                      r"|pink|purple|tan|navy)(?: and [a-z]+)? (?:hoodie|hooded sweatshirt|sweatshirt|jacket|coat"
                      r"|shirt|t-shirt|hat|beanie|pants|jeans|shorts|dress|vest))\b")
_HAIR = re.compile(r"\b((?:short |long )?(?:blonde?|brown|black|red|gray|grey|white|dark|light)(?: short| long)? hair)\b")
_ON_FOOT = re.compile(r"\bon foot\b")
# facts that are themselves a denial: never "negated" by their own "no"
_DENIALS = frozenset({"no injuries", "non-life-threatening injuries", "nothing showing", "no report wanted"})
# a negation just after the words undoes these ("CPR not in progress")
_DENIED_AFTER = frozenset({"CPR in progress", "transport"})
_NEGATOR = re.compile(r"^(?:no|not|negative|without|non|never|nobody|none|denies|deny|denied|didn't|doesn't|"
                      r"isn't|aren't|wasn't|weren't|can't|cannot|won't)$")


def _sentence(t: str, start: int, end: int) -> tuple[str, str, bool]:
    """(words before the match in its clause, words after it in its clause,
    is its sentence a question). "No injuries, two vehicles": the "no"
    belongs to the clause before the comma."""
    a = max(t.rfind(ch, 0, start) for ch in ".!?,;") + 1
    clause_ends = [i for i in (t.find(ch, end) for ch in ".!?,;") if i != -1]
    b = min(clause_ends) if clause_ends else len(t)
    sentence_ends = [i for i in (t.find(ch, end) for ch in ".!?") if i != -1]
    s = min(sentence_ends) if sentence_ends else len(t)
    return t[a:start], t[end:b], s < len(t) and t[s] == "?"


def _denied(t: str, m: re.Match, fact: str) -> bool:
    """Is this match denied, asked about, or a unit's name rather than a fact?"""
    before, after, question = _sentence(t, m.start(), m.end())
    if question:
        return True                                  # "is everyone out?" is not a fact
    words = re.findall(r"[a-z']+", before)
    if fact not in _DENIALS and any(_NEGATOR.match(w) for w in words[-3:]):
        return True                                  # "no serious injuries", "not on scene yet"
    if _PAST.search(before) or _PAST.search(after):
        return True                                  # "transported there last night"
    if fact in _DENIED_AFTER and any(_NEGATOR.match(w) for w in re.findall(r"[a-z']+", after)[:2]):
        return True                                  # "CPR not in progress", "transport not needed"
    if ("{n}" in fact or fact.endswith("vehicle")) and words and words[-1] in _UNIT_WORDS:
        return True                                  # "Ladder 2 car fire", "Medic 2 patient"
    return False


def details(text: str) -> list[str]:
    """Short facts in one transmission, in the order of _DETAILS. Each is
    said only when the words are there, not denied, and not asked about
    (review of 2026-11-07: "non-life-threatening injuries" had come out as
    serious injuries, "no transport needed" as transported)."""
    t = normalise(text)
    out: list[str] = []
    for rx, d in _DETAILS:
        m = next((m for m in rx.finditer(t) if not _denied(t, m, d)), None)
        if m is None:
            continue
        if "{n}" in d:
            n = m.group(1).lower()
            n = _NUM.get(n, n)
            d = d.replace("{n}", str(n))
            if d.endswith("(s)"):
                d = d[:-3] + ("" if str(n) == "1" else "s")
            if d == "1 vehicles":
                d = "1 vehicle"
        if d not in out:
            out.append(d)
    if "no injuries" in out or "non-life-threatening injuries" in out:
        out = [d for d in out if d != "serious injuries" and (d != "minor injuries" or "no injuries" not in out)]
    if "a patient refused transport" not in out:
        place = next((name for key, name in _HOSPITALS
                      if re.search(rf"\b(?:to|for)\s+(?:the\s+)?{re.escape(key)}", t)), "")
        moving = any(not _denied(t, m, "transport") for m in _TRANSPORT.finditer(t))
        if moving or (place and re.search(r"\b(?:en route|headed|going|taking (?:him|her|them|the patient))\s+to\b", t)):
            out.append(f"transported to {place}" if place else "a patient transported")
    # who is being described (a lookout, a missing person, a patient): the
    # first age, clothing and hair said, as said
    m = _AGE.search(t)
    if m:
        out.append(f"{m.group(1)}-year-old {m.group(2)}")
    m = _CLOTHES.search(t)
    if m:
        out.append(f"wearing a {m.group(1)}")
    m = _HAIR.search(t)
    if m:
        out.append(m.group(1))
    if _ON_FOOT.search(t) and not any(_denied(t, x, "on foot") for x in _ON_FOOT.finditer(t)):
        out.append("on foot")
    return out[:10]


# ---------------------------------------------------------------- reading one transmission
@dataclass
class Reading:
    types: list[str] = field(default_factory=list)   # highest severity first
    severity: int = 0
    danger: bool = False
    family: str = ""
    address: str = ""
    street: str = ""
    roads: list[str] = field(default_factory=list)
    units: list[str] = field(default_factory=list)
    resolved: bool = False
    confirmed: bool = False      # "entrapment confirmed", "we have a working fire"
    towns: list[str] = field(default_factory=list)

    @property
    def top(self) -> str:
        return self.types[0] if self.types else ""

    @property
    def label(self) -> str:
        return describe(self.types)


def describe(types: list[str]) -> str:
    """How a set of kinds is said: 'a crash closing the road', 'a working fire'."""
    if not types:
        return ""
    ts = set(types)
    top = max(types, key=lambda k: KINDS[k].severity if k in KINDS else 0)
    if top == "road_closure" and ts & TRAFFIC:
        return "a crash closing the road"
    if top in TRAFFIC and "road_closure" in ts:
        return KINDS[top].label + " closing the road"
    if top == "multiple_alarm":
        return "a multiple-alarm fire"
    return KINDS[top].label if top in KINDS else BURST.label


_MUTUAL_AID = re.compile(r"\b(?:mutual aid|cover(?:ing)?|assist(?:ing)?|requested by|box to|station coverage)\b", re.I)
TRUST = 0.35      # below this a transcript is kept but never starts or changes an incident


# Words that frame a transmission as a call being run: someone is sent, a
# caller reported, a unit is on its way or there.
_DISPATCH = re.compile(r"\b(?:respond(?:s|ed|ing)?|response|dispatch(?:ed|ing)?|reports? of|reported|reporting|"
                       r"caller|rp|who'?s calling|calling (?:in|from|about)|called in|complaining of|"
                       r"wants? to report|en ?route|on (?:scene|location)|requesting|request(?:ed)?|"
                       r"box alarm|still alarm|mutual aid|units? (?:respond|to)|call for|calling for)\b", re.I)


def anchored(text: str, reading: "Reading | None" = None) -> bool:
    """Does ONE transmission state something concrete about its call - a
    street, a unit, a fact, dispatch wording, or the call named as what
    someone is going FOR ("for a two-car MVA", "out for a well-being check")?
    "Anyone, A1. Why do we have a crash be on anyone A1? I need a crash"
    (0.70, Natick FD, 2026-11-07) has the word and nothing else; it reached
    his phone as "A crash" and made no sense. Such a line waits for a second
    transmission to agree."""
    rd = reading or read(text)
    if rd.address or rd.units or rd.roads:
        return True
    if details(text):
        return True
    t = normalise(text)
    if _DISPATCH.search(t):
        return True
    for k in rd.types:
        rx = PATTERNS.get(k)
        for m in (rx.finditer(t) if rx else ()):
            before = re.findall(r"[a-z']+", _sentence(t, m.start(), m.end())[0])
            if "for" in before[-4:]:
                return True
    return False


# Dispatch words as Parakeet writes them off a weak signal. Every one is from
# Framingham Fire's own traffic, 2026-11-14..19, where the same dispatch was
# read twice and the second reading gave the word away: "Entonces five ...
# Engine five", "Anger 1, Angular 2 ... Anulance 2", "fox alone" / "box
# along" beside "Box 268". Only ever beside a number (or as the two-word box
# phrase), so ordinary speech is left alone.
_N_NEXT = (r"(?=\s+(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b)")
_HEARD_AS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(rf"\b(?:entonces|enton|anger|angry|england){_N_NEXT}", re.I), "Engine"),
    (re.compile(rf"\b(?:anulance|angular|ambulence){_N_NEXT}", re.I), "Ambulance"),
    (re.compile(rf"\bcard{_N_NEXT}", re.I), "Car"),
    (re.compile(rf"\b(?:later|larry){_N_NEXT}", re.I), "Ladder"),
    (re.compile(r"\b(?:fox|box) (?:alone|along)\b", re.I), "box alarm"),
    (re.compile(rf"\bboxing{_N_NEXT}", re.I), "box alarm"),
    # Route 20 through Sudbury and Wayland: "556 Boston Close Road", "297 Boss
    # Close Road" (2026-11/12) were Boston Post Road, and read as closures
    (re.compile(r"\b(?:boston|boss|bostin|bosten) clos(?:e|ed) road\b", re.I), "Boston Post Road"),
)


def repair(text: str) -> str:
    """The transmission with its misheard dispatch words put right."""
    t = text or ""
    for rx, word in _HEARD_AS:
        t = rx.sub(word, t)
    return t


_APPARATUS = {"engine", "ladder", "tower", "rescue", "truck", "squad", "tanker"}
# companies named because they are leaving, not because they are being sent
_GOING_HOME = re.compile(r"\b(?:clear|cleared|clearing|returning|return|available|in service|in quarters"
                         r"|cancel(?:led|ed)?)\b")


def full_response(units: list[str]) -> bool:
    """Three or more fire apparatus of at least two sorts: a structure
    assignment, not an engine and an ambulance on a medical."""
    rigs = [u for u in units if u.split()[0].lower() in _APPARATUS]
    return len(rigs) >= 3 and len({u.split()[0].lower() for u in rigs}) >= 2


# "556 Boston Close Road", "192 ball closed road": a house number and a word
# or two before "close road" is an ADDRESS the radio garbled, not a closure.
# "Engine 3, close the road" is still a closure: the street-name form has no
# "the", and its number is not a unit's.
_IN_ADDRESS = re.compile(r"(?:^|[^a-z0-9]\s*)([a-z]+)?\s*\b\d{1,5}\s+(?:[a-z']+\s+){0,2}$", re.I)
_ADDR_UNIT_WORDS = {"engine", "ladder", "tower", "rescue", "truck", "squad", "tanker", "car", "ambulance",
               "medic", "unit", "units", "a", "box", "station", "district", "sector", "cruiser"}


def _address_not_closure(text: str, m: re.Match) -> bool:
    if not re.fullmatch(r"clos(?:e|ed) (?:road|street)", m.group(0), re.I):
        return False
    a = _IN_ADDRESS.search(text[:m.start()])
    return bool(a) and (a.group(1) or "").lower() not in _ADDR_UNIT_WORDS


def read(text: str, channel_town: str = "") -> Reading:
    """Everything the rules can see in one transmission."""
    text = repair(text)
    t = normalise(text)
    scrubbed = _NEG.sub(" ~neg~ ", t)
    # A kind named only inside a question is not a report of one: "Why do we
    # have a crash be on anyone A1?" (Natick FD, 2026-11-07) asked, it told
    # nothing. ~neg~ scrubbing keeps the punctuation, so sentences line up.
    found = [k for k, rx in PATTERNS.items()
             if any(not _sentence(scrubbed, m.start(), m.end())[2]
                    and not (k == "road_closure" and _address_not_closure(scrubbed, m))
                    for m in rx.finditer(scrubbed))]
    ts = set(found)
    # a vehicle that is "fully involved" is a vehicle fire, not a house
    if "vehicle_fire" in ts and not _STRUCTURE.search(scrubbed):
        ts -= {"working_fire", "smoke_showing"}
    if ts & {"working_fire", "smoke_showing"} and _VEHICLE.search(scrubbed) and not _STRUCTURE.search(scrubbed):
        ts -= {"working_fire", "smoke_showing"}
        ts.add("vehicle_fire")
    # smoke with no building behind it is an investigation, not a fire
    if "smoke_showing" in ts and not _STRUCTURE.search(scrubbed) and not ts & {"structure_fire", "working_fire"}:
        ts.discard("smoke_showing")
        ts.add("smoke_investigation")
    # an elevator rescue is not a crash
    if "entrapment" in ts and _ELEVATOR.search(scrubbed):
        ts.discard("entrapment")
    # people trapped in a burning building are not a crash either - and are worse
    if "entrapment" in ts and ts & {"working_fire", "structure_fire", "smoke_showing", "multiple_alarm"}:
        ts.discard("entrapment")
        ts -= {"structure_fire", "smoke_showing"}
        ts.add("persons_trapped")
    # a kitchen fire is not a structure fire unless it says it has spread
    if "small_fire" in ts and "structure_fire" in ts and not ts & {"working_fire", "smoke_showing"}:
        ts.discard("structure_fire")
    # the bigger word wins inside a family: a working fire is also a structure fire
    if ts & {"working_fire", "multiple_alarm"}:
        ts -= {"structure_fire", "smoke_showing", "smoke_investigation", "alarm"}
    # a real fire or hazmat call that also mentions a smell is that call
    if "odor" in ts and ts & {"hazmat", "gas_leak", "working_fire", "structure_fire", "smoke_showing",
                              "multiple_alarm", "persons_trapped", "small_fire", "vehicle_fire", "co_alarm"}:
        ts.discard("odor")
    if "armed_person" in ts:
        ts.discard("robbery")
    if "entrapment" in ts or "rollover" in ts or "pedestrian_struck" in ts:
        ts.discard("mva")
    if "missing_child" in ts:
        ts.discard("missing_person")
    # a tie is broken by the table's order: a set's own order changes from one
    # run to the next, and so did "a crash" / "wires down" for the same words
    types = sorted(ts, key=lambda k: (-KINDS[k].severity, _KIND_ORDER[k]))
    r = Reading(types=types)
    if types:
        top = KINDS[types[0]]
        r.severity, r.family = top.severity, top.family
        r.danger = any(KINDS[k].danger for k in types)
        # a crash that has closed the road is the active danger on the list
        if "road_closure" in ts and ts & TRAFFIC:
            r.danger = True
    r.resolved = bool(RESOLVED.search(t)) and not r.danger
    r.confirmed = bool(_CONFIRMED.search(t)) and r.danger
    r.address, r.street = extract_address(text)
    r.roads = my_roads(text, channel_town)
    if not r.address and r.roads:
        way = re.search(r"\b(eastbound|westbound|northbound|southbound)\b", t)
        r.address = f"{r.roads[0]} {way.group(1)}" if way else r.roads[0]
        r.street = r.roads[0].lower()
    r.units = extract_units(text)
    r.towns = _other_towns(text, t, channel_town)
    if not r.types and r.address and full_response(r.units) and not RESOLVED.search(t)             and not _GOING_HOME.search(t):
        k = KINDS["fire_response"]
        r.types, r.severity, r.family = [k.key], k.severity, k.family
    return r


_SUFFIX_ALT = "|".join(sorted(_SUFFIX, key=len, reverse=True))


def _other_towns(text: str, t: str, channel_town: str) -> list[str]:
    """Another town named as WHERE this is: beside mutual-aid words, or as
    "in Natick". A town's name inside a street's ("Worcester Road", "Boston
    Post Road", "Natick Avenue") is a street, not a place."""
    out: list[str] = []
    try:
        found = geo.find_towns(text or "")
    except Exception:
        return out
    aid = bool(_MUTUAL_AID.search(t))
    for f in found:
        name = f.town.name
        if name == channel_town or f.miles > 40 or name in out:
            continue
        said = re.escape(f.said.lower())
        place = re.compile(rf"\b{said}\b(?!\s+(?:[a-z]+\s+)?(?:{_SUFFIX_ALT})\b)")
        spots = list(place.finditer(t))
        if not spots:
            continue
        # WHERE it is, not where someone goes: "in Natick", "into Natick",
        # "the town of Natick", or sent "to Natick" by a dispatch verb. A town
        # named as a destination ("transport her back to Framingham", Wayland
        # PD 2026-11-07) or a source ("from Framingham") does not move a call.
        if aid or any(re.search(r"\b(?:in|into|(?:town|city) of)\s+$", t[:m.start()]) or
                      re.search(r"\b(?:respond(?:ing)?|send(?:ing)?|sent|dispatch(?:ed|ing)?|request(?:ed|ing)?|"
                                r"assist(?:ing)?)\b(?:\s+[a-z0-9']+){0,4}\s+to\s+$", t[:m.start()])
                      for m in spots):
            out.append(name)
    return out


def escalation(old_types: list[str], new: Reading) -> str:
    """The words for what just got worse ('a second alarm', 'entrapment
    confirmed'), or '' when nothing did."""
    old = max((KINDS[k].severity for k in old_types if k in KINDS), default=0)
    if new.severity <= old and not (new.confirmed and "entrapment" in new.types and "entrapment" in old_types):
        return ""
    top = new.top
    if top == "multiple_alarm":
        return "it has gone to a second alarm"
    if top == "persons_trapped":
        return "people are reported trapped"
    if top == "entrapment":
        return "entrapment confirmed" if new.confirmed else "there is entrapment"
    if top == "working_fire":
        return "it is a working fire"
    return describe(new.types)


# ---------------------------------------------------------------- how much to trust a transcript
_DISPATCH_WORDS = re.compile(
    r"\b(?:engine|ladder|rescue|medic|ambulance|respond|responding|units?|car|cruiser|dispatch|copy|received"
    r"|en ?route|on scene|street|avenue|road|route|caller|report(?:ed|ing)?|alarm|fire|police|officer|address"
    r"|scene|clear|station|priority|command|sector|patient|male|female|vehicle|plate|registration)\b", re.I)
_JUNK = re.compile(r"^(?:thank you|thanks|you|bye|okay|ok|uh+|um+|hmm+|yeah|no|yes|the|a|so|oh)[.!?]*$", re.I)


def asr_confidence(text: str, duration_s: float, quality: dict | None = None) -> float:
    """A HEURISTIC 0..1 for a machine transcript of radio audio - Parakeet
    reports no confidence of its own. Speaking rate inside what people do on a
    radio, dispatch vocabulary, the console's own quality call; a short
    stock phrase or a word repeated over and over (what a recogniser makes of
    squelch hiss) scores low."""
    s = (text or "").strip()
    words = re.findall(r"[A-Za-z']+|\d+", s)
    n = len(words)
    if n == 0 or _JUNK.match(s):
        return 0.0 if n == 0 else 0.1
    rate = n / max(float(duration_s or 0.0), 0.5)
    score = 0.45
    score += 0.15 if 0.8 <= rate <= 4.8 else -0.2
    score += min(0.25, 0.06 * len(_DISPATCH_WORDS.findall(s)))
    if n >= 5:
        top = Counter(w.lower() for w in words).most_common(1)[0][1]
        if top / n > 0.4:
            score -= 0.35
    if n <= 2:
        score -= 0.15
    cls = str((quality or {}).get("class") or "")
    if cls == "analog_clear":
        score += 0.1
    elif cls == "analog_noisy":
        score -= 0.05
    return round(max(0.0, min(1.0, score)), 2)


def transcribable(quality: dict | None) -> bool:
    """Worth running the recogniser on: everything except what the console
    already knows has no words in it (digital voice, squelch noise, silence)."""
    cls = str((quality or {}).get("class") or "")
    return cls not in ("digital", "noise_squelch", "no_audio")
