#!/usr/bin/env python3
"""Prove the spelling corrector fixes what it should and nothing else.

Automatic correction is the one feature here that can quietly destroy data.
A matcher that guesses wrong shows you a wrong candidate and you say no. A
corrector that guesses wrong writes a wrong word into the database and tells
you it saved your record. Nobody notices for months.

So this file has two halves, and the second matters more than the first:

  MUST_CORRECT      spellings we promise to fix
  MUST_NOT_CORRECT  words we promise to leave alone, including every pair of
                    real terms that look alike - hub/hue, bridge/fridge,
                    meter/metre, shell/shelly

The safety rule under test: a word that is itself a correct term is never
corrected, whatever it resembles. Plus the scoping rule: unit terms only
apply in the unit column, so "energy meter" never becomes "energy metre".

Run: python scripts/test_lexicon.py
"""
from __future__ import annotations

import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                  errors="replace", line_buffering=True)

import sh_core as c  # noqa: E402

NAME = c.FIELD_KINDS["name"]

# (typed, what it must become, which kinds apply)
MUST_CORRECT = [
    # The p/b confusion: Arabic has no p, so these are the commonest of all.
    ("lamb", "lamp", NAME),
    ("Smart lamb 9w", "Smart lamp 9w", NAME),
    ("blug", "plug", NAME),
    ("banel", "panel", NAME),
    ("LED strib", "LED strip", NAME),
    ("bulp", "bulb", NAME),
    ("rebeater", "repeater", NAME),
    ("sbotlight", "spotlight", NAME),
    ("keybad", "keypad", NAME),
    ("sbeaker", "speaker", NAME),
    # Ordinary typos.
    ("swich", "switch", NAME),
    ("swtich", "switch", NAME),
    ("socet", "socket", NAME),
    ("dimer", "dimmer", NAME),
    ("sensr", "sensor", NAME),
    ("curtian", "curtain", NAME),
    ("camara", "camera", NAME),
    ("zigbe", "zigbee", NAME),
    ("thermostate", "thermostat", NAME),
    ("moiton sensr", "motion sensor", NAME),
    # Brands.
    ("Tuay", "Tuya", NAME),
    ("Sonof", "Sonoff", NAME),
    ("Aquara", "Aqara", NAME),
    ("Shely", "Shelly", NAME),
    ("Xiomi", "Xiaomi", NAME),
    ("Hikvison", "Hikvision", NAME),
    ("Phillips", "Philips", NAME),
    # Categories.
    ("lightning", "lighting", ("category",)),
    ("securty", "security", ("category",)),
    ("netwrok", "network", ("category",)),
    ("climat", "climate", ("category",)),
    # Units, which only apply in the unit column.
    ("pcs", "piece", ("unit",)),
    ("peice", "piece", ("unit",)),
    ("meter", "metre", ("unit",)),
    ("license", "licence", ("unit",)),
    # Cities.
    ("Kairo", "Cairo", ("city",)),
    ("Gizah", "Giza", ("city",)),
    ("Alexandia", "Alexandria", ("city",)),
    # Arabic orthography: final ta-marbuta written as ha, ya as alef maqsura.
    ("لمبه", "لمبة", NAME),
    ("كاميره", "كاميرا", NAME),
    ("ستاره", "ستارة", NAME),
    ("كهربائى", "كهربائي", NAME),
    # Case is preserved, not flattened.
    ("Lamb", "Lamp", NAME),
    ("LAMB", "LAMP", NAME),
]

# Words that must come back exactly as typed.
MUST_NOT_CORRECT = [
    # Real terms that look like each other. This is the whole point.
    ("hub", NAME, "a hub is a hub, not a Hue"),
    ("Hub", NAME, "a hub is a hub, not a Hue"),
    ("hue", NAME, "Hue is a real brand, not a typo for hub"),
    ("Hue", NAME, "Hue is a real brand, not a typo for hub"),
    ("bridge", NAME, "a Zigbee bridge is not a fridge"),
    ("fridge", NAME, "a fridge is not a bridge"),
    ("Yale", NAME, "a real lock brand"),
    ("Nice", NAME, "a real motor brand"),
    ("set", ("unit",), "a real unit"),
    ("box", ("unit",), "a real unit"),
    ("pair", ("unit",), "a real unit"),
    # Scoping: the unit correction must not reach into a product name.
    ("energy meter", NAME, "a meter is a device; only the unit column means metre"),
    ("water meter", NAME, "same"),
    ("3 phase meter", NAME, "same"),
    # Words with no business being touched.
    ("Noor", NAME, "a supplier name"),
    ("Mohamed", NAME, "a person"),
    ("Hassan", NAME, "a person"),
    ("Hussein", NAME, "a person, and not a typo for Hassan"),
    ("شركة النور", NAME, "a company name in Arabic"),
    ("TS0012", NAME, "a model number"),
    ("CR2032", NAME, "a battery type"),
    ("9w", NAME, "a wattage"),
    ("220v", NAME, "a voltage"),
    ("", NAME, "empty stays empty"),
    ("   ", NAME, "whitespace stays whitespace"),
]

# Columns that must never be rewritten, however wrong they look.
FREE_TEXT = [
    ("products", "notes", "the lamb arrived swich blug - leave this alone"),
    ("products", "specs", "9w lamb 220v"),
    ("products", "model", "LAMB-200"),
    ("calls", "summary", "he said the lamb was blug and ready"),
    ("suppliers", "notes", "sells lamb and swich, cheap"),
    ("leads", "needs", "wants lamb for the whole villa"),
]


def main() -> int:
    failures = []

    print("Spellings that must be fixed")
    print("-" * 62)
    for typed, want, kinds in MUST_CORRECT:
        got, changes = c.correct_text(typed, kinds)
        mark = "ok " if got == want else "BAD"
        if got != want:
            failures.append("%r should become %r, got %r" % (typed, want, got))
        print("  %s %-22s -> %-22s %s" % (mark, typed, got,
                                          "" if got == want
                                          else "expected " + want))
        if got == want and typed.strip() and not changes:
            failures.append("%r changed but reported no correction" % typed)

    print()
    print("Words that must be left exactly as typed")
    print("-" * 62)
    for typed, kinds, why in MUST_NOT_CORRECT:
        got, changes = c.correct_text(typed, kinds)
        clean = (got == typed and not changes)
        if not clean:
            failures.append("%r was changed to %r (%s)" % (typed, got, why))
        print("  %s %-22s %s" % ("ok " if clean else "BAD", typed or "(empty)",
                                 why))

    print()
    print("Every real term, against every other")
    print("-" * 62)
    lex = c.lexicon()
    canon = sorted({r["canonical"].strip() for r in lex["terms"].values()})
    collisions = []
    for term in canon:
        got, changes = c.correct_text(term)
        if changes:
            collisions.append("%r was turned into %r" % (term, got))
    if collisions:
        failures.extend(collisions)
        for line in collisions[:10]:
            print("  BAD " + line)
    else:
        print("  ok  all %d canonical terms survive unchanged" % len(canon))

    print()
    print("Free text and model numbers, which are never touched")
    print("-" * 62)
    for table, col, text in FREE_TEXT:
        fixed, changes = c.clean_fields(table, {col: text})
        clean = fixed.get(col) == text and not changes
        if not clean:
            failures.append("%s.%s was rewritten: %r -> %r"
                            % (table, col, text, fixed.get(col)))
        print("  %s %-10s %-9s %s" % ("ok " if clean else "BAD", table, col,
                                      text[:40]))

    print()
    print("Suggestions, which are for asking about and never applied")
    print("-" * 62)
    for word, expect in [("lmap", "lamp"), ("swithch", "switch"),
                         ("thermstat", "thermostat"), ("Tuyya", "Tuya")]:
        got, changes = c.correct_text(word, NAME)
        ideas = [s["suggestion"] for s in c.suggest_terms(word, NAME)]
        # It may be a known variant (fixed outright) or merely close (asked
        # about). Either is fine; silence on both counts is not.
        handled = (got != word) or (expect in ideas)
        if not handled:
            failures.append("%r neither corrected nor suggested %r (got %s)"
                            % (word, expect, ideas))
        how = "corrected to " + got if got != word else "suggests " + str(ideas[:3])
        print("  %s %-12s %s" % ("ok " if handled else "BAD", word, how))

    print()
    if failures:
        print("%d FAILURE(S):" % len(failures))
        for f in failures:
            print("  - " + f)
        return 1
    print("All lexicon tests passed: %d corrections, %d protected words, "
          "%d canonical terms intact."
          % (len(MUST_CORRECT), len(MUST_NOT_CORRECT), len(canon)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
