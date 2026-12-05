#!/usr/bin/env python3
"""Tests for the name matching. Run: python scripts/test_matching.py

Every pair here is a real way the same supplier or product gets written down
twice. The scores fall into three bands and each pair must land in its own:

  SAME      >= 80  the server treats these as one thing and resolves it
  CANDIDATE 60-79  shown to the caller to choose from, never acted on alone
  DIFFERENT  < 60  not offered at all

The middle band is the point of the design. 'Hassan' and 'Hussein' share every
consonant, and no amount of string cleverness can tell them apart - so they
score as a candidate and a human decides, instead of two companies being
silently merged. Once decided, the confirmed spelling goes in the record's
`aka` column and matches at full strength from then on.
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                              errors="replace", line_buffering=True)

import sh_core as core  # noqa: E402

SAME_FLOOR = 80
CANDIDATE_FLOOR = 60

SAME = [
    # one Arabic name, transliterated by different people
    ("Mohamed", "Mohammed"),
    ("Mohamed", "Muhammad"),
    ("Mohamed", "Mohamad"),
    ("Ahmed", "Ahmad"),
    ("Noor", "Nour"),
    ("Noor", "Nur"),
    ("Hassan", "Hasan"),
    ("Khaled", "Khalid"),
    ("Gamal", "Jamal"),
    ("Othman", "Osman"),
    ("Abdallah", "Abdalla"),
    ("Sayed", "Sayyed"),
    ("Tarek", "Tarik"),
    ("Sherif", "Shereef"),
    ("Moustafa", "Mostafa"),
    ("Ibrahim", "Ibraheem"),
    ("Mahmoud", "Mahmood"),
    ("Hussein", "Hussien"),
    # Arabic script against its Latin transliteration
    ("محمد", "Mohamed"),
    ("نور", "Noor"),
    ("أحمد", "Ahmed"),
    ("حسن", "Hassan"),
    ("علي", "Ali"),
    ("النور", "El Nour"),
    ("شركة النور",
     "El Nour Company"),
    ("نور للتجارة",
     "Noor Trading"),
    # the definite article comes and goes
    ("El Nour", "Al Nour"),
    ("El Nour", "Elnour"),
    ("El-Nour", "El Nour"),
    ("Al Shorouk", "El Shourouk"),
    # typing mistakes
    ("Noor Electric", "Nor Electric"),
    ("Noor Electric", "Noor Electirc"),
    ("Noor Electric", "Noor Elecric"),
    ("شركة النور للتجارة", "Noor Electric"),
    ("النور", "Noor"),
    ("Smart Switch 2 Gang", "smart switch 2 gang"),
    ("Tuya", "Tuya "),
    # company words that carry no identity
    ("Noor Electric", "Noor"),
    ("Noor Electric Trading Co", "Noor Trading"),
    ("Noor Electric", "Noor Electrical Company"),
    ("Karim", "Kareem Plastics Factory"),
    # word order
    ("Nour Smart Homes", "Smart Homes Nour"),
    ("Zigbee Motion Sensor", "Motion Sensor Zigbee"),
    ("2 gang smart switch", "smart switch 2 gang"),
]

# Real possibilities the server must surface but must not decide alone.
CANDIDATE = [
    ("Youssef", "Yusuf"),
    ("Hassan", "Hussein"),
    ("Mohamed", "Mahmoud"),
    ("Ahmed", "Hamed"),

    ("Zigbee Motion Sensor", "Zigbee Door Sensor"),
]

DIFFERENT = [
    ("Noor Electric", "Samir Plastics"),
    ("El Nour", "El Nasr"),
    ("Smart Switch 2 Gang", "Smart Curtain Motor"),
    ("Tuya", "Sonoff"),
    ("Noor Electric", "Cairo Cables Factory"),
    ("محمد", "Samir"),
]

# Known limits, printed for honesty but not asserted. Arabic script writes no
# short vowels, so محمد and محمود reduce to the same four consonants. If both
# spellings exist as records, resolve_one() reports them as ambiguous and the
# caller picks; the risk only exists when one of the two is absent.
KNOWN_LIMITS = [
    ("محمد", "Mahmoud"),
    ("سعيد", "Saad"),
]

PHONE_SAME = [
    ("01000000000", "+201000000000"),
    ("01000000000", "0100 000 0000"),
    ("01000000000", "0020 100 000 0000"),
    ("01000000000", "٠١٠٠٠٠٠٠"
                    "٠٠٠"),
    ("01000000000", "01000000000 "),
]
PHONE_DIFF = [
    ("01000000000", "01000000001"),
    ("01112223334", "01012223334"),
]


def band(pairs, label, low, high, failures):
    print("%s (%s)" % (label, "score >= %d" % low if high is None
                       else "%d-%d" % (low, high)))
    for a, b in pairs:
        score, why = core.name_score(a, b)
        ok = score >= low and (high is None or score <= high)
        print("  %-4s %3d  %-26s %-26s %s"
              % ("ok" if ok else "FAIL", score, a, b, why))
        if not ok:
            failures.append("'%s' vs '%s' scored %d, wanted %s"
                            % (a, b, score,
                               ">= %d" % low if high is None
                               else "%d-%d" % (low, high)))


def main():
    failures = []
    band(SAME, "SAME THING", SAME_FLOOR, None, failures)
    print()
    band(CANDIDATE, "CANDIDATE ONLY", CANDIDATE_FLOOR, SAME_FLOOR - 1,
         failures)
    print()
    band(DIFFERENT, "DIFFERENT", 0, CANDIDATE_FLOOR - 1, failures)

    print()
    print("PHONE NUMBERS")
    for a, b in PHONE_SAME:
        ok = core.normalize_phone(a) == core.normalize_phone(b)
        print("  %-4s same    %-22s %-22s -> %s"
              % ("ok" if ok else "FAIL", a, b, core.normalize_phone(a)))
        if not ok:
            failures.append("phones '%s' and '%s' should match" % (a, b))
    for a, b in PHONE_DIFF:
        ok = core.normalize_phone(a) != core.normalize_phone(b)
        print("  %-4s differ  %-22s %-22s" % ("ok" if ok else "FAIL", a, b))
        if not ok:
            failures.append("phones '%s' and '%s' should differ" % (a, b))

    print()
    print("KNOWN LIMITS (not asserted - Arabic omits short vowels)")
    for a, b in KNOWN_LIMITS:
        score, why = core.name_score(a, b)
        print("  note %3d  %-26s %-26s %s" % (score, a, b, why))

    print()
    print("SKELETONS")
    for word in ["Mohamed", "Mohammed", "Muhammad", "Mahmoud",
                 "محمد", "Hassan", "Hussein",
                 "Noor", "Nour", "Nur", "نور",
                 "El Nour Electric Trading Co"]:
        print("  %-28s vowels: %-14s consonants: %s"
              % (word, core.skeleton(word) or "-",
                 core.consonant_skeleton(word) or "-"))

    print()
    total = (len(SAME) + len(CANDIDATE) + len(DIFFERENT) + len(PHONE_SAME)
             + len(PHONE_DIFF))
    if failures:
        print("%d of %d FAILED:" % (len(failures), total))
        for f in failures:
            print("  -", f)
        return 1
    print("All %d matching tests passed." % total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
