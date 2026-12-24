#!/usr/bin/env python3
"""SmartHomes data engine: matching, validation, reading and writing.

Both the CLI (db.py) and the MCP server (mcp_server.py) sit on top of this
module, so the rules live in exactly one place.

The interesting part is name matching. Supplier and product names arrive
spoken over the phone, typed by three different people, and written in either
Arabic or Latin letters. "Mohamed", "Mohammed", "Muhammad" and "محمد" are one
man. This module reduces every name to a consonant skeleton that survives
those differences, then scores candidates so nothing is silently mismatched.
"""
from __future__ import annotations

import contextlib
import csv
import datetime as dt
import difflib
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
EXPORTS = ROOT / "exports"
NOTES = ROOT / "notes"
SCHEMA = ROOT / "schema"
ARCHIVE = DATA / "_archive.csv"


def today() -> str:
    return dt.date.today().isoformat()


def now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def stamp() -> str:
    """Second precision, for logs where two entries can share a minute."""
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------- table shapes
# table -> (id prefix, zero-pad width, singular alias)
TABLES = {
    "suppliers": ("SUP", 3, "supplier"),
    "contacts": ("CNT", 3, "contact"),
    "products": ("PRD", 3, "product"),
    "prices": ("PRC", 4, "price"),
    "calls": ("CALL", 4, "call"),
    "leads": ("LEAD", 3, "lead"),
}
ALIASES = {alias: name for name, (_, _, alias) in TABLES.items()}

ENUMS = {
    "type": ["manufacturer", "distributor", "wholesaler", "retailer",
             "online_store", "retail_shop", "installer", "freelancer", "other"],
    "status": ["prospect", "active", "inactive", "blacklisted"],
    "protocol": ["zigbee", "zwave", "wifi", "bluetooth", "matter", "thread",
                 "knx", "rs485", "wired", "ip", "other"],
    "source": ["phone_call", "whatsapp", "online_store", "showroom_visit",
               "catalog", "email", "exhibition", "referral", "facebook",
               "instagram", "website", "walk_in", "marketplace",
               "word_of_mouth", "other"],
    "confidence": ["confirmed", "quoted", "estimate", "rumor"],
    "direction": ["in", "out"],
    "counterparty_type": ["supplier", "customer", "installer", "other"],
    "outcome": ["quote_received", "info_only", "no_answer",
                "callback_requested", "negotiating", "deal", "lost",
                "follow_up", "other"],
    "stage": ["new", "contacted", "site_visit", "quoted", "negotiating",
              "won", "lost", "on_hold"],
    "in_stock": ["yes", "no", "partial", "unknown"],
    "includes_install": ["yes", "no", "unknown"],
}

FKS = {
    "supplier_id": "suppliers",
    "product_id": "products",
    "lead_id": "leads",
    "contact_id": "contacts",
}

DATE_COLS = {"date", "valid_until", "first_contact", "last_contact",
             "next_action_date", "last_checked"}
NUM_COLS = {"price", "budget", "rating", "duration_min", "lead_time_days",
            "warranty_months", "qty_min"}

# Which columns a fuzzy name search looks at.
SEARCH_FIELDS = {
    "suppliers": ["name", "aka", "category", "city", "area", "notes"],
    "contacts": ["name", "role", "notes"],
    "products": ["name", "aka", "brand", "model", "subcategory", "category",
                 "specs"],
    "leads": ["name", "needs", "area", "city", "notes"],
    "calls": ["contact_name", "topic", "summary"],
    "prices": ["notes", "source_ref"],
}
# How much a hit in each column says about identity. 'aka' holds spellings we
# have already confirmed by hand, so it counts as much as the name itself.
FIELD_WEIGHTS = {
    "name": 1.0, "aka": 1.0, "contact_name": 1.0,
    "brand": 0.95, "model": 0.95, "subcategory": 0.85,
    "topic": 0.8, "source_ref": 0.8, "category": 0.7, "specs": 0.7,
    "role": 0.7, "city": 0.6, "area": 0.6, "needs": 0.6, "notes": 0.55,
    "summary": 0.55,
}
PHONE_FIELDS = ["phone", "whatsapp"]

DEFAULTS = {
    "suppliers": {"status": "prospect", "first_contact": today},
    "prices": {"date": today, "currency": "EGP", "confidence": "quoted"},
    "calls": {"datetime": now},
    "leads": {"date": today, "stage": "new", "currency": "EGP"},
}


def resolve_table(name: str) -> str:
    key = (name or "").strip().lower()
    if key in TABLES:
        return key
    if key in ALIASES:
        return ALIASES[key]
    raise ValueError(
        "Unknown table '%s'. Use one of: %s" % (name, ", ".join(TABLES)))


# ------------------------------------------------------------- normalisation
ARABIC_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")

ARABIC_LETTER_FOLD = {
    "آ": "ا", "أ": "ا", "إ": "ا",
    "ٱ": "ا", "ٲ": "ا", "ٳ": "ا",
    "ى": "ي", "ئ": "ي",
    "ة": "ه",
    "ؤ": "و",
}

# Arabic letter -> Latin, chosen to match how Egyptians transliterate.
ARABIC_TO_LATIN = {
    "ا": "a", "ب": "b", "ت": "t", "ث": "s",
    "ج": "g", "ح": "h", "خ": "kh", "د": "d",
    "ذ": "d", "ر": "r", "ز": "z", "س": "s",
    "ش": "sh", "ص": "s", "ض": "d", "ط": "t",
    "ظ": "z", "ع": "a", "غ": "gh", "ف": "f",
    "ق": "k", "ك": "k", "ل": "l", "م": "m",
    "ن": "n", "ه": "h", "و": "w", "ي": "y",
    "ء": "", "ـ": "",
    # Persian/Egyptian extras seen on invoices
    "پ": "b", "چ": "sh", "ژ": "z", "ڤ": "f",
    "گ": "g", "ک": "k", "ی": "y",
}

ARABIC_DIGITS = {ord("٠") + i: str(i) for i in range(10)}
ARABIC_DIGITS.update({ord("۰") + i: str(i) for i in range(10)})

# Words that say nothing about which company this is. Matched against the
# NORMALISED form of each word, so the Arabic entries are transliterations.
STOP_WORDS = {
    "co", "company", "companies", "est", "establishment", "trading", "trade",
    "group", "and", "the", "for", "llc", "ltd", "inc", "sae", "sa", "import",
    "export", "imports", "exports", "intl", "international", "egypt", "eg",
    "store", "stores", "shop", "online", "official", "general", "supplies",
    "supply", "technologies", "technology", "tech", "systems", "system",
    "solutions", "electric", "electrical", "electronics", "smart", "home",
    "homes", "sons", "bros", "brothers", "agency", "agencies", "center",
    "centre", "factory", "factories", "works", "industries", "industry",
    "limited", "holding", "branch", "main",
    # Arabic, as `normalize` renders it
    "al", "el", "la",
    "shrkh", "shrkt", "mwssh", "mwsst", "ltgarh", "tgarh", "lltgarh",
    "grwb", "mhl", "mkhzn", "twkylat", "msna", "msnaa", "alkhrbaeyh",
    "khrbaeyh", "wkyl", "lltwrydat", "twrydat", "msr", "fra",
}

VOWELS = set("aeiouwy")
# Transliteration splits Arabic vowels two ways: back/rounded (o, u, w) and
# front (a, e, i, y). Folding inside each group makes Mohamed == Muhammad
# while keeping Hassan apart from Hussein.
VOWEL_GROUP = {"o": "u", "u": "u", "w": "u",
               "a": "a", "e": "a", "i": "a", "y": "a"}

# Applied in order: spelling variants collapsed onto one form.
DIGRAPHS = [
    ("tch", "s"), ("sch", "s"), ("kh", "h"), ("gh", "g"), ("sh", "s"),
    ("th", "s"), ("ph", "f"), ("ch", "s"), ("dh", "d"), ("zh", "z"),
    ("ck", "k"), ("ou", "u"), ("oo", "u"), ("ee", "i"), ("aa", "a"),
    ("ei", "i"), ("ai", "a"), ("ay", "a"), ("ey", "i"),
]
SINGLES = str.maketrans({"q": "k", "c": "k", "j": "g", "p": "b", "v": "f",
                         "x": "k"})


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def has_arabic(text: str) -> bool:
    return any("؀" <= c <= "ۿ" for c in text or "")


def transliterate(text: str) -> str:
    """Arabic script -> Latin letters, leaving Latin text untouched."""
    text = ARABIC_DIACRITICS.sub("", text or "")
    text = "".join(ARABIC_LETTER_FOLD.get(c, c) for c in text)
    out = []
    for ch in text:
        if ch in ARABIC_TO_LATIN:
            out.append(ARABIC_TO_LATIN[ch])
        else:
            out.append(ch)
    return "".join(out)


def normalize(text: str) -> str:
    """Comparable lower-case Latin form: accents, script and punctuation gone."""
    text = (text or "").translate(ARABIC_DIGITS)
    text = transliterate(text)
    text = strip_accents(text).lower()
    text = re.sub(r"[^a-z0-9\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# Arabic writes the definite article joined to the noun - النور is one word
# where El Nour is two - so it is removed from both sides before comparing.
ARTICLES = ("al", "el")


def strip_article(word: str) -> str:
    for art in ARTICLES:
        if word.startswith(art) and len(word) - len(art) >= 3:
            return word[len(art):]
    return word


def _fold_word(word: str, drop_vowels: bool) -> str:
    w = strip_article(word)
    for a, b in DIGRAPHS:
        w = w.replace(a, b)
    w = w.translate(SINGLES)
    if not w:
        return ""
    # a final -h from ة/ه is written or dropped at random: Abdallah/Abdalla
    if len(w) > 2 and w[-1] == "h" and w[-2] in VOWELS:
        w = w[:-1]
    if drop_vowels:
        head = "a" if w[0] in VOWELS else w[0]
        w = head + "".join(c for c in w[1:] if c not in VOWELS)
    else:
        w = "".join(VOWEL_GROUP.get(c, c) for c in w)
    w = re.sub(r"(.)\1+", r"\1", w)          # mm -> m
    w = re.sub(r"([au])[au]+", r"\1", w)     # one vowel per run
    return w


def skeleton(text: str) -> str:
    """Spelling-tolerant form that keeps vowel colour.

    mohamed / mohammed / muhammad -> muhamad   (mahmoud stays mahmud)
    noor / nour / nur             -> nur
    """
    words = [_fold_word(w, False) for w in normalize(text).split()
             if w not in ARTICLES]
    return " ".join(w for w in words if w)


def consonant_skeleton(text: str) -> str:
    """Vowels dropped entirely, for comparing against Arabic script.

    Arabic writes no short vowels, so محمد carries no more than m-h-m-d.
    Within Latin text this is too lossy to trust on its own (it cannot tell
    Hassan from Hussein), so it only ever produces a candidate, never a
    confident match.
    """
    words = [_fold_word(w, True) for w in normalize(text).split()
             if w not in ARTICLES]
    return " ".join(w for w in words if w)


def content_tokens(text: str, drop_vowels: bool = False) -> list[str]:
    """Identity-bearing words only: 'Noor Electric Trading Co' -> ['nur']."""
    kept = [w for w in normalize(text).split()
            if w not in STOP_WORDS and (len(w) > 1 or w.isdigit())]
    if not kept:
        kept = normalize(text).split()
    toks = [_fold_word(w, drop_vowels) for w in kept]
    return [t for t in toks if t]


def normalize_phone(text: str) -> str:
    """Last 9-10 significant digits, so +20 10x / 010x / ٠١٠ all agree."""
    digits = re.sub(r"\D", "", (text or "").translate(ARABIC_DIGITS))
    if not digits:
        return ""
    for prefix in ("0020", "020", "20"):
        if digits.startswith(prefix) and len(digits) - len(prefix) >= 9:
            digits = digits[len(prefix):]
            break
    digits = digits.lstrip("0")
    return digits[-10:] if len(digits) > 10 else digits


# -------------------------------------------------------------------- scoring
def ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


# Anything above this is treated as the same thing and may be resolved
# automatically. Anything below is only ever offered as a candidate.
CONFIDENT = 80
CANDIDATE_CEILING = 79


def name_score(query: str, candidate: str) -> tuple[int, str]:
    """0-100 similarity plus a short reason, tuned for Arabic transliteration.

    Scores at or above CONFIDENT come from a structural match: the same name,
    the same key words, or the same letters once spelling variation is folded
    away. Everything softer than that is capped into the candidate band, so a
    merely similar-looking name is shown to a human (or to the calling agent)
    instead of being acted on.
    """
    if not query or not candidate:
        return 0, "empty"

    nq, nc = normalize(query), normalize(candidate)
    if not nq or not nc:
        return 0, "empty"
    if nq == nc:
        return 100, "exact name"

    cross_script = has_arabic(query) != has_arabic(candidate)

    # ---- structural matches: confident
    sq, sc = skeleton(query), skeleton(candidate)
    if sq and sq == sc:
        return 96, "same name, different spelling"
    if sq and sc and sq.replace(" ", "") == sc.replace(" ", ""):
        return 96, "same name, spacing differs"

    tq, tc = set(content_tokens(query)), set(content_tokens(candidate))
    if tq and tq == tc:
        return 96, "same key words"
    # Arabic glues the article on - النور is one word where El Nour is two -
    # so compare the key words joined as well, order-independently.
    jq, jc = "".join(sorted(tq)), "".join(sorted(tc))
    if jq and len(jq) >= 4 and jq == jc:
        return 96, "same key words, joined differently"

    if cross_script:
        cq, cc = consonant_skeleton(query), consonant_skeleton(candidate)
        if cq and (cq == cc or cq.replace(" ", "") == cc.replace(" ", "")):
            return 88, "same name in Arabic and Latin letters"
        kq = set(content_tokens(query, drop_vowels=True))
        kc = set(content_tokens(candidate, drop_vowels=True))
        if kq and kq == kc:
            return 88, "same key words in Arabic and Latin letters"
        jkq, jkc = "".join(sorted(kq)), "".join(sorted(kc))
        if jkq and len(jkq) >= 4 and jkq == jkc:
            return 88, "same key words in Arabic and Latin letters"

    if tq and tc and (tq < tc or tc < tq):
        return 90, "same name plus extra words"

    # ---- everything below is a candidate only, never acted on alone
    best, why = 0, "not similar"

    if not cross_script:
        cq, cc = consonant_skeleton(query), consonant_skeleton(candidate)
        if cq and cq == cc:
            best, why = 78, "possibly the same name (same consonants)"

    sk = min(CANDIDATE_CEILING, int(ratio(sq, sc) * 82))
    if sk > best:
        best, why = sk, "very similar spelling"

    plain = min(CANDIDATE_CEILING, int(ratio(nq, nc) * 80))
    if plain > best:
        best, why = plain, "similar spelling"

    if tq and tc:
        shared = tq & tc
        if shared:
            coverage = len(shared) / min(len(tq), len(tc))
            partial = min(CANDIDATE_CEILING, int(55 + 24 * coverage))
            if partial > best:
                best, why = partial, "some words in common"
        pairs = [max(ratio(a, b) for b in tc) for a in tq]
        if pairs:
            avg = min(CANDIDATE_CEILING,
                      int(sum(pairs) / len(pairs) * 78))
            if avg > best:
                best, why = avg, "words loosely match"

    if len(nq) >= 4 and (nq in nc or nc in nq) and best < 75:
        best, why = 75, "name contained in the other"

    return max(0, min(best, CANDIDATE_CEILING)), why


# --------------------------------------------------------------- the lexicon
# Two different jobs, kept apart on purpose:
#
#   the lexicon   fixes a WRONG spelling to the one correct form. "lamb"
#                 becomes "lamp". The data ends up holding one spelling.
#   the aka field records a LEGITIMATELY different name for the same thing -
#                 the Arabic spelling of a company, a shop's own listing
#                 title. Those are not errors and must not be "fixed".
#
# This is an exact lookup, deliberately not another fuzzy heuristic: a
# correction only ever happens for a pair a human already put in the file, so
# it cannot quietly widen what counts as a confident match.
LEXICON = DATA / "lexicon.csv"
LEXICON_FIELDS = ["term_id", "canonical", "variants", "kind", "notes"]
LEXICON_KINDS = ("product_word", "brand", "category", "city", "unit",
                 "supplier_word")

# Which kinds of term may touch which column. Scoping matters: "meter" is a
# misspelling of the unit "metre", but "energy meter" is a real product name,
# so unit terms are confined to the unit column and never rewrite a name.
FIELD_KINDS = {
    "name": ("product_word", "brand", "supplier_word"),
    "aka": ("product_word", "brand", "supplier_word"),
    "brand": ("brand",),
    "category": ("category", "product_word"),
    "subcategory": ("category", "product_word"),
    "city": ("city",),
    "area": ("city",),
    "unit": ("unit",),
    "project_type": ("category",),
}
# Free text is never touched. A mangled note is worse than a typo in a note,
# and model numbers must survive exactly as the supplier wrote them.
NEVER_CORRECT = ("notes", "specs", "summary", "needs", "model", "source_ref",
                 "address", "website", "email", "phone", "whatsapp")

def lex_key(text: str) -> str:
    """The lookup key for the lexicon: lighter than normalize() on purpose.

    normalize() exists for *matching*, so it folds away the differences that
    make two spellings of one name comparable - it transliterates Arabic to
    Latin and treats ة and ه, ى and ي as the same letter. That is exactly
    right for finding a supplier and exactly wrong here: a corrector has to
    tell لمبه from لمبة to be able to fix one into the other.

    So this keeps the letters as written and only removes what carries no
    meaning at all: case, tashkeel, Latin accents and punctuation.
    """
    t = (text or "").translate(ARABIC_DIGITS)
    t = ARABIC_DIACRITICS.sub("", t)
    t = strip_accents(t).lower()
    t = re.sub(r"[^\w]+", " ", t, flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip()


_lex: dict = {"mtime": None, "by_kind": {}, "canon_by_kind": {}, "terms": {}}


def lexicon() -> dict:
    """The lexicon, reloaded whenever the file changes.

    Returns {"by_kind": {kind: {variant key: term_id}},
             "canon_by_kind": {kind: {canonical word keys}},
             "terms": {term_id: row}}
    """
    empty = {"mtime": None, "by_kind": {}, "canon_by_kind": {}, "terms": {}}
    try:
        mtime = LEXICON.stat().st_mtime
    except OSError:
        if _lex["mtime"] is not None:
            _lex.update(empty)
        return _lex
    if _lex["mtime"] == mtime:
        return _lex

    by_kind: dict[str, dict[str, str]] = {k: {} for k in LEXICON_KINDS}
    canon_by_kind: dict[str, set] = {k: set() for k in LEXICON_KINDS}
    terms: dict[str, dict] = {}
    with LEXICON.open(newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            tid = (row.get("term_id") or "").strip()
            good = (row.get("canonical") or "").strip()
            kind = (row.get("kind") or "").strip()
            if not tid or not good or kind not in by_kind:
                continue
            terms[tid] = row
            for word in lex_key(good).split():
                canon_by_kind[kind].add(word)
            for variant in (row.get("variants") or "").split(";"):
                key = lex_key(variant)
                if key and key not in by_kind[kind]:
                    by_kind[kind][key] = tid

    _lex.update({"mtime": mtime, "by_kind": by_kind,
                 "canon_by_kind": canon_by_kind, "terms": terms})
    return _lex


def _match_case(original: str, replacement: str) -> str:
    """Keep the shape the person typed: NEW -> UPPER, New -> Title."""
    if original.isupper() and len(original) > 1:
        return replacement.upper()
    if original[:1].isupper() and not replacement[:1].isupper():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def correct_word(word: str, kinds: tuple = ()) -> dict | None:
    """One word -> the correct spelling, or None to leave it alone."""
    lex = lexicon()
    key = lex_key(word)
    if not key:
        return None
    kinds = tuple(kinds) or LEXICON_KINDS

    # The rule that makes this safe to run unattended: a word that is itself
    # a correct term is never "corrected". Hub stays hub, Hue stays Hue.
    #
    # Scoped to the kinds in play, because correctness depends on the column.
    # In a product name "meter" is a real device and must survive; in the unit
    # column it is a misspelling of "metre". Same word, different answer.
    for kind in kinds:
        if key in lex["canon_by_kind"].get(kind, ()):
            return None

    for kind in kinds:
        tid = lex["by_kind"].get(kind, {}).get(key)
        if tid:
            good = lex["terms"][tid]["canonical"].strip()
            if lex_key(good) == key:
                return None
            return {"typed": word, "stored": _match_case(word, good),
                    "term_id": tid, "kind": kind}
    return None


def correct_text(text: str, kinds: tuple = ()) -> tuple[str, list[dict]]:
    """Correct known misspellings in a string, word by word.

    Returns the corrected string and a list of what changed. Punctuation,
    spacing and unknown words are left exactly as they were.
    """
    raw = text or ""
    if not raw.strip():
        return raw, []
    parts = re.split(r"(\s+|[^\w\s])", raw, flags=re.UNICODE)
    changes = []
    for i, part in enumerate(parts):
        if not part or not part.strip() or re.fullmatch(r"[^\w\s]", part):
            continue
        hit = correct_word(part, kinds)
        if hit:
            parts[i] = hit["stored"]
            changes.append(hit)
    return "".join(parts), changes


def suggest_terms(word: str, kinds: tuple = (), limit: int = 3) -> list[dict]:
    """Close-but-unconfirmed terms, for ASKING about. Never applied silently.

    This is the "did you mean lamp?" path: the word is not in the lexicon at
    all, but it looks like something that is.
    """
    lex = lexicon()
    key = lex_key(word)
    if not key or correct_word(word, kinds):
        return []
    for kind in (tuple(kinds) or LEXICON_KINDS):
        if key in lex["canon_by_kind"].get(kind, ()):
            return []
    out = []
    for tid, row in lex["terms"].items():
        kind = (row.get("kind") or "").strip()
        if kinds and kind not in kinds:
            continue
        good = row["canonical"].strip()
        score = int(round(ratio(key, lex_key(good)) * 100))
        if score >= 70:
            out.append({"suggestion": good, "score": score, "term_id": tid,
                        "kind": kind})
    out.sort(key=lambda d: -d["score"])
    return out[:max(1, limit)]


CORRECTIONS = DATA / "corrections.csv"
CORRECTION_FIELDS = ["ts", "actor", "table", "record_id", "field", "typed",
                     "stored", "term_id"]


def log_corrections(table: str, record_id: str, changes: list[dict],
                    actor: str = "") -> None:
    """Keep what was typed, even though the record holds the corrected form.

    Nothing the person wrote is lost: this file is both the audit trail and
    the raw material for growing the lexicon.
    """
    if not changes:
        return
    try:
        fresh = not CORRECTIONS.exists()
        with CORRECTIONS.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CORRECTION_FIELDS)
            if fresh:
                w.writeheader()
            for ch in changes:
                w.writerow({"ts": stamp(), "actor": actor_name(actor),
                            "table": table, "record_id": record_id,
                            "field": ch.get("field", ""),
                            "typed": ch.get("typed", ""),
                            "stored": ch.get("stored", ""),
                            "term_id": ch.get("term_id", "")})
    except OSError:
        pass


def clean_fields(table: str, fields: dict) -> tuple[dict, list[dict]]:
    """Correct the spelling of a record's identifying fields before storing.

    Only identity and classification columns are touched, each against the
    kinds of term that belong in it. Free text and model numbers are left
    alone entirely.
    """
    table = resolve_table(table)
    cols = set(header(table))
    out = dict(fields or {})
    changes = []
    for col, value in list(out.items()):
        if col not in cols or col in NEVER_CORRECT:
            continue
        kinds = FIELD_KINDS.get(col)
        if not kinds or not isinstance(value, str) or not value.strip():
            continue
        fixed, made = correct_text(value, kinds)
        if made:
            out[col] = fixed
            for ch in made:
                ch["field"] = col
            changes.extend(made)
    return out, changes


def add_term(canonical: str, variants: str = "", kind: str = "product_word",
             notes: str = "") -> dict:
    """Teach the lexicon a spelling, so the same question is never asked twice."""
    canonical = (canonical or "").strip()
    if not canonical:
        raise ValueError("A canonical spelling is required")
    kind = (kind or "product_word").strip()
    if kind not in LEXICON_KINDS:
        raise ValueError("kind must be one of: " + ", ".join(LEXICON_KINDS))

    wanted = [v.strip() for v in (variants or "").replace(",", ";").split(";")
              if v.strip()]
    with write_lock():
        existing = []
        if LEXICON.exists():
            with LEXICON.open(newline="", encoding="utf-8-sig") as fh:
                existing = [r for r in csv.DictReader(fh) if r.get("term_id")]

        for v in wanted:
            if normalize(v) == normalize(canonical):
                raise ValueError("'%s' is the correct spelling already" % v)

        row = None
        for r in existing:
            if normalize(r.get("canonical", "")) == normalize(canonical) \
                    and r.get("kind") == kind:
                row = r
                break

        if row is None:
            highest = 0
            for r in existing:
                tail = r["term_id"].split("-")[-1]
                if tail.isdigit():
                    highest = max(highest, int(tail))
            row = {"term_id": "LEX-%03d" % (highest + 1),
                   "canonical": canonical, "variants": ";".join(wanted),
                   "kind": kind, "notes": notes}
            existing.append(row)
            action = "added"
        else:
            have = [v for v in (row.get("variants") or "").split(";")
                    if v.strip()]
            seen = {normalize(v) for v in have}
            for v in wanted:
                if normalize(v) not in seen:
                    have.append(v)
                    seen.add(normalize(v))
            row["variants"] = ";".join(have)
            if notes and not (row.get("notes") or "").strip():
                row["notes"] = notes
            action = "extended"

        tmp = LEXICON.with_suffix(".csv.tmp")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=LEXICON_FIELDS)
            w.writeheader()
            for r in existing:
                w.writerow({c: r.get(c, "") for c in LEXICON_FIELDS})
        tmp.replace(LEXICON)

    _lex["mtime"] = None    # force a reload on the next lookup
    audit("lexicon " + action, "lexicon", row["term_id"],
          "%s <- %s" % (row["canonical"], row["variants"]))
    return {"action": action, "term": row}


# ------------------------------------------------------------ write serialising
# Several people write now: the owner at the command line, an agent over MCP,
# friends through the Discord bridge. next_id() scans the file for the highest
# id and insert() then appends, so without a lock two writers in the same
# second both claim PRC-0005 and one of the two rows carries an id that lies.
#
# A lock file opened with O_CREAT|O_EXCL is atomic on Windows and POSIX alike
# and costs no dependency. The whole read-then-write window goes inside it.
LOCK = DATA / ".write.lock"
LOCK_TIMEOUT = 15.0   # stop waiting for another writer after this long
LOCK_STALE = 30.0     # a lock older than this belonged to a process that died
_held = threading.local()


class Busy(RuntimeError):
    """Another writer held the lock and did not let go in time."""


@contextlib.contextmanager
def write_lock(timeout: float = LOCK_TIMEOUT):
    """Serialise writers across processes. Re-entrant within one thread."""
    depth = getattr(_held, "depth", 0)
    if depth:
        # update() and archive() call write_all(); nesting must not deadlock.
        _held.depth = depth + 1
        try:
            yield
        finally:
            _held.depth -= 1
        return

    DATA.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    # A token identifies this holder, so releasing the lock can only ever
    # delete our own. Without it, a process whose lock was broken as stale
    # would delete the next owner's lock on the way out, and two writers
    # would be inside at once - the exact thing this is here to prevent.
    token = "%d-%s" % (os.getpid(), uuid.uuid4().hex)
    denied = 0
    while True:
        try:
            fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, token.encode())
            finally:
                os.close(fd)
            break
        except OSError as exc:
            # EEXIST is the ordinary "someone else holds it". Windows also
            # raises EACCES (PermissionError) when the file is in a
            # delete-pending state, which is precisely the moment another
            # writer is releasing it - so that is a retry, not a failure.
            # Catching only FileExistsError crashed roughly one writer in
            # twelve under load.
            if not isinstance(exc, (FileExistsError, PermissionError)):
                raise
            if isinstance(exc, PermissionError):
                denied += 1
            try:
                if time.time() - LOCK.stat().st_mtime > LOCK_STALE:
                    LOCK.unlink()      # whoever held it is gone
                    continue
            except OSError:
                pass                   # vanished under us; race for it again
            if time.monotonic() > deadline:
                raise Busy(
                    "The database is busy - another write is in progress. "
                    "Try again in a moment." +
                    (" (Permission was denied %d time(s) while waiting; if "
                     "this keeps happening, check that %s is writable.)"
                     % (denied, DATA) if denied else ""))
            time.sleep(0.05)

    _held.depth = 1
    _held.token = token
    try:
        yield
    finally:
        _held.depth = 0
        _held.token = None
        try:
            # Only remove it if it is still ours.
            if LOCK.read_text(encoding="utf-8", errors="replace") == token:
                LOCK.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- audit trail
# One file answers "who put this here", so none of the six tables needs a new
# column for it. The Discord bridge writes its own lines here too.
AUDIT = DATA / "audit.csv"
AUDIT_FIELDS = ["ts", "actor", "source", "action", "table", "record_id",
                "detail"]


_actor_override = ""


def set_actor(name: str) -> None:
    """Name whoever this process is acting for.

    The Discord bridge sets this per message so every row written in that turn
    is attributed to the right person, without each tool having to pass it.
    """
    global _actor_override
    _actor_override = (name or "").strip()


def actor_name(given: str = "") -> str:
    """Who is acting. The caller may name them; otherwise the environment."""
    return ((given or _actor_override or os.environ.get("SH_ACTOR")
             or "").strip() or "unknown")


def audit(action: str, table: str = "", record_id: str = "", detail: str = "",
          actor: str = "", source: str = "") -> None:
    """Append one line to data/audit.csv.

    Deliberately silent on failure: a broken audit must never lose the write
    it was describing.
    """
    try:
        fresh = not AUDIT.exists()
        with AUDIT.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=AUDIT_FIELDS)
            if fresh:
                w.writeheader()
            w.writerow({
                "ts": stamp(),
                "actor": actor_name(actor),
                "source": (source or os.environ.get("SH_SOURCE")
                           or "local").strip(),
                "action": action,
                "table": table,
                "record_id": record_id,
                "detail": (detail or "")[:400],
            })
    except OSError:
        pass


# ------------------------------------------------------------------ csv layer
def path_for(table: str) -> Path:
    return DATA / (table + ".csv")


def bootstrap() -> list[str]:
    """Create any missing data file from its template in schema/.

    The tools are public and the data is private, so they live in separate
    repositories and a fresh checkout of the tools has an empty data/. The
    column definitions are schema rather than data, which is why schema/
    holds header-only copies plus the seed lexicon.

    Never overwrites: an existing file is left exactly as it is.
    """
    made = []
    if not SCHEMA.is_dir():
        raise ValueError("No schema/ directory at %s - cannot create the "
                         "tables." % SCHEMA)
    DATA.mkdir(parents=True, exist_ok=True)
    for template in sorted(SCHEMA.glob("*.csv")):
        target = DATA / template.name
        if target.exists():
            continue
        target.write_bytes(template.read_bytes())
        made.append(target.name)
    return made


def header(table: str) -> list[str]:
    path = path_for(table)
    if not path.exists():
        # The tools live in one repo and the data in another, so a fresh
        # checkout has no data/ yet. Say so plainly instead of throwing a
        # traceback at someone who has just cloned.
        raise ValueError("%s is missing. Run `python scripts/db.py init` to "
                         "create the tables from schema/, or check out the "
                         "data repository into data/." % path)
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return next(csv.reader(fh))


def rows(table: str) -> list[dict]:
    p = path_for(table)
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8-sig") as fh:
        out = []
        for r in csv.DictReader(fh):
            r.pop(None, None)
            if any((v or "").strip() for v in r.values() if v is not None):
                out.append({k: (v or "") for k, v in r.items() if k})
        return out


def write_all(table: str, records: list[dict]) -> None:
    head = header(table)
    tmp = path_for(table).with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=head)
        w.writeheader()
        for r in records:
            w.writerow({c: r.get(c, "") for c in head})
    tmp.replace(path_for(table))


def id_column(table: str) -> str:
    return header(table)[0]


def next_id(table: str) -> str:
    prefix, width, _ = TABLES[table]
    col = id_column(table)
    highest = 0
    for r in rows(table):
        val = r.get(col, "").strip()
        if val.startswith(prefix + "-"):
            tail = val.split("-", 1)[1]
            if tail.isdigit():
                highest = max(highest, int(tail))
    return "%s-%0*d" % (prefix, width, highest + 1)


def get(table: str, record_id: str) -> dict | None:
    col = id_column(table)
    target = (record_id or "").strip().upper()
    for r in rows(table):
        if r.get(col, "").strip().upper() == target:
            return r
    return None


def validate(table: str, fields: dict) -> list[str]:
    head = header(table)
    problems = []
    for col, raw in fields.items():
        if col not in head:
            problems.append("'%s' is not a column of %s. Columns: %s"
                            % (col, table, ", ".join(head)))
            continue
        val = (raw or "").strip()
        if not val:
            continue
        if col in ENUMS and val.lower() not in ENUMS[col]:
            problems.append("%s='%s' is not allowed. Use one of: %s"
                            % (col, val, ", ".join(ENUMS[col])))
        if col in DATE_COLS:
            try:
                dt.date.fromisoformat(val)
            except ValueError:
                problems.append("%s='%s' must be a date like 2026-12-04"
                                % (col, val))
        if col in NUM_COLS:
            try:
                float(val.replace(",", ""))
            except ValueError:
                problems.append("%s='%s' must be a number (no currency symbol)"
                                % (col, val))
        if col in FKS and col != id_column(table):
            if not get(FKS[col], val):
                problems.append("%s='%s' does not exist in %s.csv"
                                % (col, val, FKS[col]))
    return problems


def insert(table: str, fields: dict) -> dict:
    """Validate, fill defaults and append. Returns the stored row."""
    table = resolve_table(table)
    head = header(table)
    clean = {}
    for k, v in (fields or {}).items():
        if v is None:
            continue
        clean[k.strip()] = str(v).strip()
    clean = {k: v for k, v in clean.items() if v != ""}

    # Spelling is fixed here rather than in each caller, so a row written from
    # the command line is spelled the same as one written from Discord.
    clean, corrections = clean_fields(table, clean)

    problems = validate(table, clean)
    if problems:
        raise ValueError("; ".join(problems))

    idcol = id_column(table)
    # Claiming the id and appending the row have to be one indivisible step,
    # or two simultaneous writers are handed the same id.
    with write_lock():
        if not clean.get(idcol):
            clean[idcol] = next_id(table)
        elif get(table, clean[idcol]):
            raise ValueError("%s %s already exists" % (idcol, clean[idcol]))

        for col, default in DEFAULTS.get(table, {}).items():
            if col in head and not clean.get(col):
                clean[col] = default() if callable(default) else default

        with path_for(table).open("a", newline="", encoding="utf-8") as fh:
            csv.DictWriter(fh, fieldnames=head).writerow(
                {c: clean.get(c, "") for c in head})

    stored = {c: clean.get(c, "") for c in head}
    # Audited here rather than in each caller, so no write can slip through
    # unattributed however it arrived - CLI, MCP tool or Discord.
    audit("add", table, stored.get(idcol, ""), summarise(table, stored))
    log_corrections(table, stored.get(idcol, ""), corrections)
    return stored


def summarise(table: str, row: dict) -> str:
    """A short human label for a row, for logs and messages."""
    for col in ("name", "contact_name", "topic"):
        if row.get(col):
            return row[col][:120]
    bits = [v for k, v in row.items() if v and k != id_column(table)]
    return " ".join(bits)[:120]


def update(table: str, record_id: str, fields: dict) -> dict:
    table = resolve_table(table)
    idcol = id_column(table)
    clean = {k.strip(): ("" if v is None else str(v).strip())
             for k, v in (fields or {}).items()}
    clean.pop(idcol, None)
    if not clean:
        raise ValueError("No fields given to change")
    clean, corrections = clean_fields(table, clean)
    problems = validate(table, {k: v for k, v in clean.items() if v})
    if problems:
        raise ValueError("; ".join(problems))

    target = (record_id or "").strip().upper()
    # Read, change, write the whole file back: a writer landing in the middle
    # of that would be silently overwritten, so it all holds the lock.
    with write_lock():
        records = rows(table)
        found, before = None, {}
        for r in records:
            if r.get(idcol, "").strip().upper() == target:
                before = dict(r)
                r.update(clean)
                found = r
                break
        if not found:
            raise ValueError("%s '%s' not found in %s.csv"
                             % (idcol, record_id, table))
        write_all(table, records)

    # Record what the value *was*, not just what it became. An edit is the one
    # change that is not otherwise recoverable: a removed row is kept whole in
    # the archive, but an overwritten field would be gone without this line.
    changed = "; ".join(
        "%s: %s -> %s" % (col, before.get(col, "") or "(blank)",
                          val or "(blank)")
        for col, val in clean.items() if before.get(col, "") != val)
    audit("update", table, target, changed or "no values actually changed")
    log_corrections(table, target, corrections)
    return found


ARCHIVE_FIELDS = ["removed_at", "table", "record_id", "reason", "row",
                  "row_json"]


def archive(table: str, record_id: str, reason: str = "") -> dict:
    """Remove a row, keeping a copy in data/_archive.csv so it is recoverable.

    The row goes in twice: `row` reads well in Excel, `row_json` is what
    restore() reads back, because a note containing " | " would defeat the
    readable form.
    """
    table = resolve_table(table)
    idcol = id_column(table)
    target = (record_id or "").strip().upper()
    with write_lock():
        records = rows(table)
        kept, removed = [], None
        for r in records:
            if r.get(idcol, "").strip().upper() == target and removed is None:
                removed = r
            else:
                kept.append(r)
        if removed is None:
            raise ValueError("%s '%s' not found in %s.csv"
                             % (idcol, record_id, table))

        fresh = not ARCHIVE.exists()
        with ARCHIVE.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=ARCHIVE_FIELDS)
            if fresh:
                w.writeheader()
            w.writerow({"removed_at": stamp(), "table": table,
                        "record_id": removed.get(idcol, ""), "reason": reason,
                        "row": " | ".join("%s=%s" % (k, v)
                                          for k, v in removed.items() if v),
                        "row_json": json.dumps(removed, ensure_ascii=False)})
        write_all(table, kept)
    audit("remove", table, removed.get(idcol, ""),
          "%s | reason: %s" % (summarise(table, removed),
                               reason or "none given"))
    return removed


def archived(table: str = "", record_id: str = "") -> list[dict]:
    """What is sitting in the archive, newest first."""
    if not ARCHIVE.exists():
        return []
    want_t = resolve_table(table) if table else ""
    want_r = (record_id or "").strip().upper()
    out = []
    with ARCHIVE.open(newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if want_t and r.get("table", "") != want_t:
                continue
            if want_r and r.get("record_id", "").strip().upper() != want_r:
                continue
            out.append(r)
    out.reverse()
    return out


def restore(table: str, record_id: str) -> dict:
    """Put back the most recently archived copy of a row.

    The other half of archive(). Without it a delete is final, and deletes
    made from a phone are exactly the ones most likely to be mistakes.
    """
    table = resolve_table(table)
    idcol = id_column(table)
    target = (record_id or "").strip().upper()

    if get(table, target):
        raise ValueError("%s %s is still in %s.csv - nothing to restore"
                         % (idcol, record_id, table))

    for entry in archived(table, target):
        raw = (entry.get("row_json") or "").strip()
        if not raw:
            continue          # archived before row_json existed
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        row = {k: v for k, v in row.items() if k in header(table)}
        row[idcol] = entry.get("record_id", "") or target
        restored = insert(table, row)
        audit("restore", table, restored.get(idcol, ""),
              "archived at %s" % entry.get("removed_at", ""))
        return restored

    raise ValueError("No archived copy of %s %s found in data/_archive.csv"
                     % (idcol, record_id))


def dependents(table: str, record_id: str) -> dict[str, list[str]]:
    """Rows elsewhere that point at this record."""
    found: dict[str, list[str]] = {}
    for col, target in FKS.items():
        if target != table:
            continue
        for other in TABLES:
            if other == table or col not in header(other):
                continue
            hits = [r.get(id_column(other), "") for r in rows(other)
                    if r.get(col, "").strip().upper() == record_id.strip().upper()]
            if hits:
                found.setdefault(other, []).extend(hits)
    return found


# ------------------------------------------------------------------- matching
def search(table: str, query: str, limit: int = 5,
           min_score: int = 55) -> list[dict]:
    """Fuzzy search one table. Returns [{record, score, matched_on, ...}]."""
    table = resolve_table(table)
    q = (query or "").strip()
    if not q:
        return []
    # A misspelled search should find the right record, not nothing: someone
    # asking for a "lamb" means the lamp that is already on file.
    fixed, _ = correct_text(q, FIELD_KINDS["name"])
    if fixed.strip() and normalize(fixed) != normalize(q):
        q = fixed.strip()
    idcol = id_column(table)
    fields = SEARCH_FIELDS.get(table, ["name"])
    phone_q = normalize_phone(q)
    looks_like_phone = len(phone_q) >= 7

    results = []
    for r in rows(table):
        # an exact id is never a guess
        if r.get(idcol, "").strip().upper() == q.upper():
            results.append({"record": r, "score": 100, "matched_on": "id",
                            "field": idcol})
            continue

        best, why, field = 0, "", ""
        if looks_like_phone:
            for col in PHONE_FIELDS:
                if col in r and r[col] and normalize_phone(r[col]) == phone_q:
                    best, why, field = 99, "phone number matches", col
                    break
        if best < 99:
            for col in fields:
                if col not in r or not r[col]:
                    continue
                weight = FIELD_WEIGHTS.get(col, 0.7)
                # 'aka' can hold several confirmed spellings: "Nour; نور"
                variants = (re.split(r"[;|/]", r[col]) if col == "aka"
                            else [r[col]])
                for variant in variants:
                    variant = variant.strip()
                    if not variant:
                        continue
                    raw, why_one = name_score(q, variant)
                    score = int(raw * weight)
                    if score > best:
                        best, why, field = score, why_one, col
        if best >= min_score:
            results.append({"record": r, "score": best, "matched_on": why,
                            "field": field})

    results.sort(key=lambda x: (-x["score"], x["record"].get(idcol, "")))
    return results[:limit]


def resolve_one(table: str, query: str, gap: int = 8) -> dict:
    """Pin a query to exactly one record.

    Returns {"status": "ok"|"none"|"ambiguous", ...}. Ambiguous means two
    candidates scored within `gap` of each other, so the caller must choose
    rather than have the wrong supplier picked for them.
    """
    table = resolve_table(table)
    if not (query or "").strip():
        return {"status": "none", "candidates": [], "query": query}
    hits = search(table, query, limit=5, min_score=55)
    if not hits:
        return {"status": "none", "candidates": [], "query": query}
    top = hits[0]
    rivals = [h for h in hits[1:] if top["score"] - h["score"] < gap]
    if rivals and top["score"] < 100:
        return {"status": "ambiguous", "candidates": hits[:4], "query": query}
    if top["score"] < CONFIDENT:
        return {"status": "ambiguous", "candidates": hits[:4], "query": query}
    return {"status": "ok", "record": top["record"], "score": top["score"],
            "matched_on": top["matched_on"], "query": query}


def search_all(query: str, limit_per_table: int = 4) -> dict:
    return {t: search(t, query, limit=limit_per_table) for t in TABLES
            if search(t, query, limit=limit_per_table)}


# -------------------------------------------------------------------- sqlite
# The six tables, plus the supporting files. Those are not tables anyone
# enters data into, but they hold the answers to "who added this", "what do
# people misspell" and "what did we delete", so they belong in SQL too.
EXTRA_SQL_FILES = {
    "audit": lambda: AUDIT,
    "corrections": lambda: CORRECTIONS,
    "lexicon": lambda: LEXICON,
    "archive": lambda: ARCHIVE,
}


def _load_csv(con: sqlite3.Connection, name: str, path: Path) -> None:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        try:
            head = next(reader)
        except StopIteration:
            return
        head = [c for c in head if c]
        if not head:
            return
        con.execute('CREATE TABLE "%s" (%s)'
                    % (name, ", ".join('"%s"' % c for c in head)))
        batch = [row[:len(head)] + [""] * (len(head) - len(row))
                 for row in reader if any(v.strip() for v in row)]
        if batch:
            con.executemany('INSERT INTO "%s" VALUES (%s)'
                            % (name, ", ".join("?" * len(head))), batch)


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    for table in TABLES:
        if not path_for(table).exists():
            continue
        head = header(table)
        con.execute('CREATE TABLE "%s" (%s)'
                    % (table, ", ".join('"%s"' % c for c in head)))
        data = [[r.get(c, "") for c in head] for r in rows(table)]
        if data:
            con.executemany('INSERT INTO "%s" VALUES (%s)'
                            % (table, ", ".join("?" * len(head))), data)

    for name, where in EXTRA_SQL_FILES.items():
        path = where()
        if path.exists():
            try:
                _load_csv(con, name, path)
            except sqlite3.Error:
                pass          # a malformed log must not break every query
    con.execute(
        "CREATE VIEW offers AS "
        "SELECT pr.date, pr.price_id, pr.product_id, p.name AS product, "
        "       p.brand, p.category, pr.supplier_id, s.name AS supplier, "
        "       s.type AS supplier_type, s.phone, "
        "       CAST(replace(pr.price, ',', '') AS REAL) AS price, "
        "       pr.currency, pr.qty_min, pr.in_stock, pr.lead_time_days, "
        "       pr.source, pr.source_ref, pr.confidence, pr.notes "
        "FROM prices pr "
        "LEFT JOIN products p ON p.product_id = pr.product_id "
        "LEFT JOIN suppliers s ON s.supplier_id = pr.supplier_id")
    con.commit()
    return con


def sql(statement: str, params: tuple = ()) -> list[dict]:
    con = connect()
    return [dict(r) for r in con.execute(statement, params).fetchall()]


def read_only_sql(statement: str) -> list[dict]:
    text = (statement or "").strip().rstrip(";")
    if not text:
        raise ValueError("Empty statement")
    if ";" in text:
        raise ValueError("One statement at a time, please")
    if not re.match(r"^(select|with)\b", text, re.I):
        raise ValueError("Only SELECT (or WITH ... SELECT) is allowed here. "
                         "Use the add/update tools to change data.")
    banned = re.search(r"\b(insert|update|delete|drop|alter|create|attach|"
                       r"pragma|replace|vacuum)\b", text, re.I)
    if banned:
        raise ValueError("'%s' is not allowed in a query" % banned.group(1))
    return sql(text)


def to_float(val) -> float | None:
    try:
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------- history
def write_sheet(name: str, columns: list[str], records: list[dict]) -> str:
    EXPORTS.mkdir(exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "sheet"
    out = EXPORTS / (safe + ".csv")
    with out.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in records:
            w.writerow(r)
    return str(out)


def _trend(points: list[tuple[str, float]]) -> str:
    """Describe how a price moved over time. One price per date, cheapest wins.

    A trend needs two different dates. Several quotes from the same day are a
    spread between suppliers or quantity tiers, not a movement, and calling
    that a trend would be inventing information.
    """
    if not points:
        return "no prices recorded"
    cheapest_by_date: dict[str, float] = {}
    for date, value in points:
        if date not in cheapest_by_date or value < cheapest_by_date[date]:
            cheapest_by_date[date] = value
    dates = sorted(cheapest_by_date)
    if len(dates) < 2:
        return ("one quote so far" if len(points) == 1
                else "%d quotes, all from %s" % (len(points), dates[0]))
    first, last = cheapest_by_date[dates[0]], cheapest_by_date[dates[-1]]
    if first == 0:
        return "unknown"
    change = (last - first) / first * 100
    word = "up" if change > 2 else "down" if change < -2 else "flat"
    return "%s %.0f%% (%s %s -> %s %s)" % (
        word, abs(change), dates[0], f"{first:g}", dates[-1], f"{last:g}")


def supplier_history(supplier_id: str) -> dict:
    sup = get("suppliers", supplier_id)
    if not sup:
        raise ValueError("No supplier with id %s" % supplier_id)
    sid = sup["supplier_id"]

    people = [r for r in rows("contacts") if r.get("supplier_id") == sid]
    calls = sorted((r for r in rows("calls") if r.get("supplier_id") == sid),
                   key=lambda r: r.get("datetime", ""))
    offers = sorted(sql("SELECT * FROM offers WHERE supplier_id = ?", (sid,)),
                    key=lambda r: (r.get("product") or "", r.get("date") or ""))

    # per-product movement for this supplier
    by_product: dict[str, list[dict]] = {}
    for o in offers:
        by_product.setdefault(o.get("product_id") or "?", []).append(o)

    timeline = []
    for pid, items in by_product.items():
        # a change only means something against the same quantity tier:
        # 790 for fifty pieces is not a drop from 850 for ten
        previous: dict[float, float] = {}
        for o in sorted(items, key=lambda r: (r.get("date") or "",
                                              min_qty(r))):
            price = to_float(o.get("price"))
            tier = min_qty(o)
            was = previous.get(tier)
            change = ""
            if was is not None and price is not None and was:
                diff = (price - was) / was * 100
                change = "%+.0f%%" % diff if abs(diff) >= 1 else "same"
            if price is not None:
                previous[tier] = price
            timeline.append({
                "date": o.get("date", ""), "product_id": pid,
                "product": o.get("product", ""), "price": o.get("price", ""),
                "currency": o.get("currency", ""),
                "change_vs_previous": change,
                "qty_min": o.get("qty_min", ""),
                "in_stock": o.get("in_stock", ""),
                "lead_time_days": o.get("lead_time_days", ""),
                "source": o.get("source", ""),
                "confidence": o.get("confidence", ""),
                "notes": o.get("notes", ""),
            })
    timeline.sort(key=lambda r: (r["date"], r["product"]))

    products = []
    for pid, items in by_product.items():
        priced = [i for i in items if to_float(i.get("price")) is not None]
        prices = sorted((i.get("date", ""), to_float(i.get("price")))
                        for i in priced)
        # report the base tier - the price available at the smallest order -
        # and trend that tier only, so tiers never masquerade as a change
        base = min((min_qty(i) for i in priced), default=1.0)
        base_rows = sorted(((i.get("date", ""), to_float(i.get("price")))
                            for i in priced if min_qty(i) == base))
        products.append({
            "product_id": pid,
            "product": items[0].get("product", ""),
            "quotes": len(items),
            "first_seen": prices[0][0] if prices else "",
            "last_seen": prices[-1][0] if prices else "",
            "base_min_qty": base,
            "latest_price": base_rows[-1][1] if base_rows else None,
            "lowest_price": min(p[1] for p in prices) if prices else None,
            "highest_price": max(p[1] for p in prices) if prices else None,
            "trend": _trend(base_rows),
        })
    products.sort(key=lambda r: r["product"])

    sheet = write_sheet(
        "supplier-%s-%s" % (sid, normalize(sup.get("name", "")).replace(" ", "-")),
        ["date", "product_id", "product", "price", "currency",
         "change_vs_previous", "qty_min", "in_stock", "lead_time_days",
         "source", "confidence", "notes"], timeline)

    return {
        "supplier": sup,
        "contacts": people,
        "products_quoted": products,
        "price_timeline": timeline,
        "calls": calls,
        "summary": {
            "products_quoted": len(products),
            "prices_recorded": len(timeline),
            "calls_logged": len(calls),
            "first_contact": sup.get("first_contact", ""),
            "last_price_date": timeline[-1]["date"] if timeline else "",
            "open_actions": [
                {"call_id": c.get("call_id", ""),
                 "next_action": c.get("next_action", ""),
                 "due": c.get("next_action_date", "")}
                for c in calls if c.get("next_action")],
        },
        "sheet": sheet,
    }


def item_history(product_id: str) -> dict:
    prod = get("products", product_id)
    if not prod:
        raise ValueError("No product with id %s" % product_id)
    pid = prod["product_id"]

    offers = sorted(sql("SELECT * FROM offers WHERE product_id = ?", (pid,)),
                    key=lambda r: (r.get("date") or "", r.get("price_id") or ""))

    rows_out, by_supplier = [], {}
    for o in offers:
        price = to_float(o.get("price"))
        rows_out.append({
            "date": o.get("date", ""), "supplier_id": o.get("supplier_id", ""),
            "supplier": o.get("supplier", ""),
            "supplier_type": o.get("supplier_type", ""),
            "price": o.get("price", ""), "currency": o.get("currency", ""),
            "qty_min": o.get("qty_min", ""), "in_stock": o.get("in_stock", ""),
            "lead_time_days": o.get("lead_time_days", ""),
            "source": o.get("source", ""),
            "confidence": o.get("confidence", ""),
            "notes": o.get("notes", ""),
        })
        if price is not None:
            by_supplier.setdefault(o.get("supplier") or "?", []).append(
                (o.get("date", ""), price, o))

    per_supplier = []
    for name, items in by_supplier.items():
        # newest first, and within one date the smallest minimum order first,
        # so `latest_price` is the price available at any quantity rather than
        # a bulk tier that needs fifty pieces
        items.sort(key=lambda i: (i[0], -min_qty(i[2])))
        latest = items[-1]
        tiers = [{"min_qty": min_qty(i[2]), "price": i[1], "date": i[0]}
                 for i in items if i[0] == latest[0]]
        tiers.sort(key=lambda t: t["min_qty"])
        per_supplier.append({
            "supplier": name,
            "supplier_id": latest[2].get("supplier_id", ""),
            "latest_price": latest[1],
            "latest_min_qty": min_qty(latest[2]),
            "latest_date": latest[0],
            "latest_tiers": tiers if len(tiers) > 1 else [],
            "lowest_price": min(i[1] for i in items),
            "quotes": len(items),
            "in_stock": latest[2].get("in_stock", ""),
            "qty_min": latest[2].get("qty_min", ""),
            "trend": _trend([(i[0], i[1]) for i in items
                             if min_qty(i[2]) == min_qty(latest[2])]),
        })
    per_supplier.sort(key=lambda r: r["latest_price"])

    all_points = sorted((d, p) for items in by_supplier.values()
                        for d, p, _ in items)
    cheapest_ever = min(((p, d, name) for name, items in by_supplier.items()
                         for d, p, _ in items), default=None)

    sheet = write_sheet(
        "item-%s-%s" % (pid, normalize(prod.get("name", "")).replace(" ", "-")),
        ["date", "supplier_id", "supplier", "supplier_type", "price",
         "currency", "qty_min", "in_stock", "lead_time_days", "source",
         "confidence", "notes"], rows_out)

    return {
        "product": prod,
        "price_timeline": rows_out,
        "by_supplier": per_supplier,
        "summary": {
            "suppliers_quoting": len(per_supplier),
            "prices_recorded": len(rows_out),
            "best_now": per_supplier[0] if per_supplier else None,
            "cheapest_ever": ({"price": cheapest_ever[0],
                               "date": cheapest_ever[1],
                               "supplier": cheapest_ever[2]}
                              if cheapest_ever else None),
            "market_trend": _trend(all_points),
        },
        "sheet": sheet,
    }


def min_qty(row: dict) -> float:
    """The smallest order this price applies to. Blank means any quantity."""
    need = to_float(row.get("qty_min"))
    return need if need and need > 0 else 1.0


def best_price(product_id: str, qty: float | None = None) -> list[dict]:
    """Current offers for one product, cheapest first.

    Quantity tiers are kept apart: a supplier who says 850 for ten pieces and
    790 for fifty has two live offers, not one. Passing `qty` drops the tiers
    you cannot reach, so the first row is a price you can actually get.
    """
    offers = sql("SELECT * FROM offers WHERE product_id = ?", (product_id,))
    latest: dict[tuple, dict] = {}
    for o in offers:
        if to_float(o.get("price")) is None:
            continue
        need = min_qty(o)
        if qty is not None and need > qty:
            continue
        key = (o.get("supplier_id") or o.get("supplier") or "?", need)
        if key not in latest or (o.get("date") or "") >= (latest[key].get("date") or ""):
            latest[key] = o
    out = sorted(latest.values(),
                 key=lambda o: (to_float(o.get("price")) or 0, min_qty(o)))
    return [{"supplier": o.get("supplier", ""),
             "supplier_id": o.get("supplier_id", ""),
             "price": to_float(o.get("price")),
             "currency": o.get("currency", ""),
             "min_qty": min_qty(o), "qty_min": o.get("qty_min", ""),
             "in_stock": o.get("in_stock", ""),
             "lead_time_days": o.get("lead_time_days", ""),
             "date": o.get("date", ""), "phone": o.get("phone", ""),
             "confidence": o.get("confidence", ""),
             "notes": o.get("notes", "")} for o in out]


# ------------------------------------------------------------------- website
# The only columns the public website may hold. A whitelist, so a column added
# to products.csv later stays private until someone puts it here on purpose.
# `aka` is out because it holds shop titles and other spellings, and `notes`
# because it may hold anything. The website's own schema refuses any other key
# (webSite/src/lib/schemas/product.ts), so change the two together.
WEB_COLUMNS = ("product_id", "name", "category", "subcategory", "brand",
               "model", "protocol", "power", "specs", "unit")


def web_products(ids: list[str]) -> list[dict]:
    """The public facts of these products, in id order.

    Reads products.csv and nothing else, so prices and suppliers have no way
    in. An id that is not there is an error and never a gap: the website would
    go on to build a page about nothing.
    """
    gone = [c for c in WEB_COLUMNS if c not in header("products")]
    if gone:
        raise ValueError("products.csv has no column %s, which the website "
                         "needs." % ", ".join(gone))
    wanted = {i.strip().upper() for i in ids if i.strip()}
    found = {r["product_id"].strip().upper(): r for r in rows("products")}
    missing = sorted(wanted - found.keys())
    if missing:
        raise ValueError("Not in products.csv: %s. Mistyped, or archived "
                         "since?" % ", ".join(missing))
    # Shortest first, so that PRD-1000 comes after PRD-999.
    return [{c: found[i][c].strip() for c in WEB_COLUMNS}
            for i in sorted(wanted, key=lambda i: (len(i), i))]


def write_web_products(ids: list[str], out: Path) -> int:
    """Write them as the website's products.json. Returns how many.

    The website commits this file, so the same products always give the same
    bytes, with LF endings on Windows too: a refresh then shows only what
    really changed.
    """
    records = web_products(ids)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_bytes((json.dumps(records, ensure_ascii=False, indent=2)
                     + "\n").encode("utf-8"))
    tmp.replace(out)
    return len(records)


def check_all() -> list[str]:
    problems = []
    ids: dict[str, set] = {}
    for table in TABLES:
        if not path_for(table).exists():
            problems.append(table + ".csv is missing")
            continue
        idcol = id_column(table)
        seen = set()
        for n, r in enumerate(rows(table), start=2):
            rid = r.get(idcol, "").strip()
            if not rid:
                problems.append("%s.csv line %d: empty %s" % (table, n, idcol))
            elif rid in seen:
                problems.append("%s.csv line %d: duplicate id %s"
                                % (table, n, rid))
            seen.add(rid)
            for p in validate(table, {k: v for k, v in r.items()
                                      if k != idcol and v}):
                problems.append("%s.csv line %d: %s" % (table, n, p))
        ids[table] = seen
    return problems


def overview() -> dict:
    counts = {t: len(rows(t)) for t in TABLES}
    return {
        "root": str(ROOT),
        "counts": counts,
        "total_records": sum(counts.values()),
        "tables": {t: header(t) for t in TABLES},
        "allowed_values": ENUMS,
        "notes": [
            "An online store is a supplier with type=online_store.",
            "prices.csv is append-only: a new price is a new row with a new "
            "date, never an edit of an old one.",
            "Names may be Arabic or Latin and spelled many ways - always "
            "search by name before adding, the search is spelling-tolerant.",
        ],
    }
