#!/usr/bin/env python3
"""Build the "JARVIS Health" iPhone Shortcut as a file, so nobody has to build it by hand.

    python3 apple/make_shortcut.py            # writes apple/JARVIS Health.shortcut (unsigned XML)

Standard library only: it runs on the PC and on the Mac. iOS will only import
a SIGNED file, and only a Mac can sign one, so apple/install_on_mac.sh signs
the file this writes (`shortcuts sign --mode anyone`) and opens it in Shortcuts,
which syncs it to his iPhone through iCloud.

WHAT THE SHORTCUT DOES (an automation runs it every time he opens Messages):

  1. "Core" readings, every run: heart rate (the newest single sample),
     resting heart rate (daily buckets, last two days), and today's steps and
     active calories. Written as text into the notes of ONE calendar event
     titled "JARVIS Health".
  2. Once a day (the first run after 5 AM): heart rate variability, last
     night's sleep, respiratory rate, then blood oxygen - each in its own event.

JARVIS reads those events over CalDAV, takes the readings, and deletes them.
The events are dated ten years in the past (now minus 3,650 days) so they never
appear in his calendar, his widgets or on his watch, and they go in his DEFAULT
calendar, so there is no calendar to create and no calendar picker to get wrong.

WHY IT IS BUILT THE WAY IT IS - each rule below comes from a shortcut someone
else built in the Shortcuts app and ran on a real phone, not from a guess:

  * Health data cannot be read while the iPhone is locked ("Protected health
    data is inaccessible"), so the trigger is opening Messages, never a clock.
  * A Find Health Samples that finds NOTHING shows a blocking "no samples
    found" alert and stalls the automation. Every core lookup therefore groups
    the samples by day with Fill Missing on, which always returns buckets - except
    heart rate, which takes the newest one of the last SEVEN days, so it is only
    empty after a week without the watch. Sleep cannot be grouped, so it lives in the once-a-day block, and
    the day marker is saved BEFORE the sleep lookup: a night without the watch
    costs at most one alert that morning, never one per Messages open.
  * Sleep finds nothing with no date filter or with "is between"; only "Start
    Date is in the last 1 day" works.
  * Heart rate must NEVER be grouped: Shortcuts ADDS UP the samples of a group
    for that type (his first run, 2026-12-25: 1,172 "bpm" for one sleeping hour),
    while it averages breathing, blood oxygen and variability as it should.
  * "In the last N days" is Operator 1001 with Unit 16 (NSCalendarUnitDay) and
    the Number as a string.
  * The Find Health Samples type goes in a locked "Type is" row of the filter
    (Values.Enumeration / WFStringSubstitutableState). The picker labels for the
    finder are "Steps", "Active Calories", "Sleep", "Heart Rate Variability" -
    not the Log Health Sample names ("Step Count").
  * Dates are formatted inside a Repeat with Each, one line per sample, with a
    Format Date action - the route proven on a phone. The sample's value comes
    from the Repeat Item with a "Value" property aggrandizement.
  * The calendar event's END date is set explicitly (an hour after its start);
    left unset it would default to an hour from NOW and stretch over ten years.
  * Blood oxygen comes last of all. Its serialized type name is the one thing
    here not seen in a phone-built shortcut ("Oxygen Saturation", the stable
    name from the Workflow days, the way "Steps" stayed "Steps" when the UI
    became "Step Count"). If it is wrong, only blood oxygen is lost; rebuild
    with --spo2-label "Blood Oxygen".

Background and sources: docs/APPLE_WATCH_SETUP.md.
"""
from __future__ import annotations

import argparse
import plistlib
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "JARVIS Health"
OBJ = "￼"                      # where a variable sits inside a text token
SAMPLES = "Health Samples"          # output names are display labels; UUIDs do the linking
MARKER = "JARVIS-HEALTH 2"
EVENT_TITLE = "JARVIS Health"
DAY_FILE = "jarvis-health-day.txt"
AGO_DAYS = "3650"
DATE_PATTERN = "yyyy-MM-dd'T'HH:mm:ss"
DAY_UNIT = 16                       # NSCalendarUnitDay, for "is in the last N days"
DAY_PATTERN = r"^\s*(\d{4}-\d{2}-\d{2})\s*\|\1$"   # "<saved day>|<today>": the same day twice

# (section name JARVIS reads, Find Health Samples type, group by, days, unit)
# Only type names seen in phone-built shortcuts go in the every-run block: one
# wrong name there would stop every run. The rest are in the once-a-day block.
CORE = [
    ("heart_rate", "Heart Rate", None, 7, "count/min"),        # None = the newest sample alone
    ("resting_heart_rate", "Resting Heart Rate", "Day", 2, "count/min"),
    ("steps", "Steps", "Day", 1, "count"),
    ("active_energy", "Active Calories", "Day", 1, "kcal"),
]
REPEAT_ITEM = {"Type": "Variable", "VariableName": "Repeat Item"}
VALUE_OF_ITEM = dict(REPEAT_ITEM, Aggrandizements=[
    {"Type": "WFPropertyVariableAggrandizement", "PropertyName": "Value"}])


_SEQ = [0]


def _uid() -> str:
    """Deterministic, so rebuilding gives the identical file (a diff means a real change)."""
    _SEQ[0] += 1
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"jarvis-health-shortcut/{_SEQ[0]}")).upper()


class Builder:
    def __init__(self) -> None:
        self.actions: list[dict] = []

    def add(self, ident: str, params: dict, uid: bool = True) -> str:
        params = dict(params)
        if uid:
            params["UUID"] = _uid()
        self.actions.append({"WFWorkflowActionIdentifier": "is.workflow.actions." + ident,
                             "WFWorkflowActionParameters": params})
        return params.get("UUID", "")

    @staticmethod
    def out(uid: str, name: str) -> dict:
        return {"Type": "ActionOutput", "OutputUUID": uid, "OutputName": name}

    @staticmethod
    def attach(ref: dict) -> dict:
        return {"Value": ref, "WFSerializationType": "WFTextTokenAttachment"}

    @staticmethod
    def text(*parts) -> dict:
        """A text token: plain strings mixed with variable references. Positions
        are counted in UTF-16 code units, as Shortcuts counts them."""
        string, attachments = "", {}
        for part in parts:
            if isinstance(part, str):
                string += part
            else:
                attachments[f"{{{len(string.encode('utf-16-le')) // 2}, 1}}"] = part
                string += OBJ
        value = {"string": string}
        if attachments:
            value["attachmentsByRange"] = attachments
        return {"Value": value, "WFSerializationType": "WFTextTokenString"}

    # ---------------------------------------------------------------- actions
    def gettext(self, *parts) -> str:
        return self.add("gettext", {"WFTextActionText": self.text(*parts)})

    def format_date(self, ref: dict, pattern: str = DATE_PATTERN) -> str:
        return self.add("format.date", {"WFDateFormatStyle": "Custom", "WFDateFormat": pattern,
                                        "WFDate": self.text(ref)})

    def adjust(self, ref: dict, op: str, magnitude: str, unit: str) -> str:
        return self.add("adjustdate", {
            "WFAdjustOperation": op, "WFDate": self.text(ref),
            "WFDuration": {"Value": {"Unit": unit, "Magnitude": magnitude},
                           "WFSerializationType": "WFQuantityFieldValue"}})

    def find_health(self, type_name: str, days: int, group: str | None = None,
                    unit: str | None = None, newest: bool = False) -> str:
        params = {
            "WFContentItemFilter": {
                "Value": {
                    "WFActionParameterFilterPrefix": 1,
                    "WFContentPredicateBoundedDate": False,
                    "WFActionParameterFilterTemplates": [
                        {"Bounded": True, "Operator": 4, "Property": "Type", "Removable": False,
                         "Values": {"Enumeration": {"Value": type_name,
                                                    "WFSerializationType": "WFStringSubstitutableState"}}},
                        {"Bounded": True, "Operator": 1001, "Property": "Start Date", "Removable": False,
                         "Values": {"Number": str(days), "Unit": DAY_UNIT}},
                    ],
                },
                "WFSerializationType": "WFContentPredicateTableTemplate",
            },
            "WFContentItemSortProperty": "Start Date",
            "WFContentItemSortOrder": "Oldest First",
            "WFContentItemLimitEnabled": False,
        }
        if newest:
            params["WFContentItemSortOrder"] = "Latest First"
            params["WFContentItemLimitEnabled"] = True
            params["WFContentItemLimitNumber"] = 1
        if group:
            params["WFHKSampleFilteringGroupBy"] = group
            params["WFHKSampleFilteringFillMissing"] = True     # never empty: no blocking alert
        if unit:
            params["WFHKSampleFilteringUnit"] = unit
        return self.add("filter.health.quantity", params)

    def detail(self, ref: dict, name: str) -> str:
        return self.add("properties.health.quantity", {"WFInput": self.attach(ref),
                                                       "WFContentItemPropertyName": name})

    def each(self, samples_uid: str, body) -> str:
        """Repeat with Each over a Find's samples; returns the UUID whose output
        ("Repeat Results") is the list of per-sample lines."""
        group = _uid()
        self.add("repeat.each", {"WFInput": self.attach(self.out(samples_uid, SAMPLES)),
                                 "GroupingIdentifier": group, "WFControlFlowMode": 0})
        body()
        return self.add("repeat.each", {"GroupingIdentifier": group, "WFControlFlowMode": 2})

    def bucket_line(self) -> None:
        """"<start>;<value>" for the current (grouped) sample."""
        start = self.detail(REPEAT_ITEM, "Start Date")
        fmt = self.format_date(self.out(start, "Start Date"))
        self.gettext(self.out(fmt, "Formatted Date"), ";", VALUE_OF_ITEM)

    def sleep_line(self) -> None:
        """"<start>;<end>;<stage>" for the current sleep sample."""
        start = self.detail(REPEAT_ITEM, "Start Date")
        fs = self.format_date(self.out(start, "Start Date"))
        end = self.detail(REPEAT_ITEM, "End Date")
        fe = self.format_date(self.out(end, "End Date"))
        self.gettext(self.out(fs, "Formatted Date"), ";", self.out(fe, "Formatted Date"), ";", VALUE_OF_ITEM)

    def event(self, notes_uid: str, start: str, end: str) -> str:
        return self.add("addnewevent", {
            "WFCalendarItemTitle": self.text(EVENT_TITLE),
            "WFCalendarItemStartDate": self.text(self.out(start, "Adjusted Date")),
            "WFCalendarItemEndDate": self.text(self.out(end, "Adjusted Date")),
            "WFCalendarItemAllDay": False,
            "WFAlertTime": "None",
            "WFCalendarItemNotes": self.text(self.out(notes_uid, "Text")),
            "ShowWhenRun": False,
        })

    def conditional(self, mode: int, group: str, **cond) -> None:
        self.add("conditional", {"GroupingIdentifier": group, "WFControlFlowMode": mode, **cond},
                 uid=(mode == 2))


def build(spo2_label: str = "Oxygen Saturation") -> dict:
    b = Builder()
    _SEQ[0] = 0
    now = b.add("date", {"WFDateActionMode": "Current Date"})
    sent = b.format_date(b.out(now, "Date"))
    start = b.adjust(b.out(now, "Date"), "Subtract", AGO_DAYS, "days")
    end = b.adjust(b.out(start, "Adjusted Date"), "Add", "1", "hr")

    def header(part: str) -> list:
        return [MARKER + "\nsent=", b.out(sent, "Formatted Date"), f"\npart={part}\n"]

    # 1. Core, every run. Grouped with Fill Missing (or a week deep), so none comes back empty.
    lines = {}
    for name, label, group, days, unit in CORE:
        lines[name] = b.each(b.find_health(label, days, group, unit, newest=group is None), b.bucket_line)
    parts = header("core")
    for name, *_ in CORE:
        parts += [f"#{name}\n", b.out(lines[name], "Repeat Results"), "\n"]
    parts.append("end")
    b.event(b.gettext(*parts), start, end)

    # 2. Once a day, after 5 AM: the day marker is "now minus five hours", so a
    #    run at 00:30 still belongs to yesterday and does not use up today's.
    day = b.format_date(b.out(b.adjust(b.out(now, "Date"), "Subtract", "5", "hr"), "Adjusted Date"),
                        "yyyy-MM-dd")
    saved = b.add("documentpicker.open", {"WFGetFilePath": DAY_FILE, "WFFileErrorIfNotFound": False,
                                          "WFShowFilePicker": False})
    # the file read AS TEXT (its contents, not its name) - empty on the first run
    as_text = dict(b.out(saved, "File"), Aggrandizements=[
        {"Type": "WFCoercionVariableAggrandizement", "CoercionItemClass": "WFStringContentItem"}])
    both = b.gettext(as_text, "|", b.out(day, "Formatted Date"))
    match = b.add("text.match", {"text": b.text(b.out(both, "Text")),
                                 "WFMatchTextPattern": b.text(DAY_PATTERN),
                                 "WFMatchTextCaseSensitive": False})
    grp = _uid()
    b.conditional(0, grp, WFCondition=101, WFInput={"Type": "Variable",
                                                    "Variable": b.attach(b.out(match, "Matches"))})
    # ...mark the day FIRST: a night without the watch then costs one alert, not one per open
    mark = b.gettext(b.out(day, "Formatted Date"))
    named = b.add("setitemname", {"WFInput": b.attach(b.out(mark, "Text")), "WFName": DAY_FILE})
    b.add("documentpicker.save", {"WFInput": b.attach(b.out(named, "Renamed Item")),
                                  "WFAskWhereToSave": False, "WFSaveFileOverwrite": True})

    # Each daily reading is its OWN event, most certain first: a step that stops
    # (a night without the watch; a type name that turns out wrong) loses only
    # itself and what comes after it - never the core readings, already sent.
    def daily(name: str, label: str, days: int = 2, group: str | None = "Day",
              unit: str | None = None, line=None) -> None:
        found = b.find_health(label, days, group, unit)
        got = b.each(found, line or b.bucket_line)
        b.event(b.gettext(*header(name), f"#{name}\n", b.out(got, "Repeat Results"), "\nend"), start, end)

    daily("hrv", "Heart Rate Variability", unit="ms")
    daily("sleep", "Sleep", days=1, group=None, line=b.sleep_line)   # may be empty: last but two
    daily("respiratory_rate", "Respiratory Rate", unit="count/min")
    daily("blood_oxygen", spo2_label, unit="%")
    b.conditional(2, grp)

    return {
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowClientVersion": "4610.1",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983, "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowTypes": [],
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowImportQuestions": [],
        "WFQuickActionSurfaces": [],
        "WFWorkflowActions": b.actions,
    }


def write(path: Path, spo2_label: str = "Oxygen Saturation") -> int:
    workflow = build(spo2_label)
    with open(path, "wb") as f:
        plistlib.dump(workflow, f, fmt=plistlib.FMT_XML, sort_keys=True)
    return len(workflow["WFWorkflowActions"])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=HERE / f"{NAME}.shortcut")
    p.add_argument("--spo2-label", default="Oxygen Saturation",
                   help='the Health type name for blood oxygen (try "Blood Oxygen" if it never arrives)')
    args = p.parse_args()
    n = write(args.out, args.spo2_label)
    print(f"{n} actions -> {args.out} (unsigned; sign it on a Mac with apple/install_on_mac.sh)")


if __name__ == "__main__":
    main()
