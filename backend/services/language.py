"""
services/language.py
────────────────────
Which language a customer is writing, and which language to answer them in.

Why this is one module
  Detection used to live in chat_service and the display names in ai_service, and
  they drifted: Telugu was detected as nothing, fell through to English, and a
  Telugu customer was answered in Hinglish. A code with no name silently drops the
  whole language instruction, which is invisible from either file alone. Both
  halves now sit together, and `verify()` asserts they agree.

Three tiers of certainty, in order
  1. UNIQUE SCRIPT — Tamil, Telugu, Gujarati, Odia, Kannada, Malayalam, Gurmukhi,
     Perso-Arabic, Ol Chiki, Meetei Mayek. Unambiguous: one script, one language.
  2. SHARED SCRIPT — Devanagari carries Hindi, Marathi, Nepali, Konkani, Maithili,
     Dogri, Bodo and Sanskrit; Bengali script carries Bangla, Assamese and
     Manipuri. Separated by high-frequency function words that differ between
     them ("आहे" is Marathi, "छ" is Nepali, "মোৰ" is Assamese), falling back to
     the majority language of the script.
  3. ROMANISED — "mala pahije" (Marathi) and "mujhe chahiye" (Hindi) are both
     plain Latin text. Script tells us nothing, so these stay English/Hinglish,
     which is what those customers are already used to reading. This is the real
     ceiling of the approach, not an oversight.

Answering vs. detecting are separate decisions
  Detecting Santali is easy; writing good Santali is not, and a reply in broken
  Santali serves a customer worse than a clear reply in Hindi. REPLY_IN therefore
  maps the languages whose written output we have NOT verified onto a language
  that customer almost certainly also reads. Move an entry out of REPLY_IN the
  moment you are happy with the model's output in it — that is the only change
  needed.
"""

from __future__ import annotations

import re

# ── Tier 1 + the two shared scripts, in match order ───────────────────────────
# Devanagari and Bengali are checked LAST: they are ambiguous, so a more specific
# script must win first. (No overlap in practice, but order documents intent.)
_SCRIPTS: tuple[tuple[str, str], ...] = (
    (r"[਀-੿]", "pa"),                    # Gurmukhi — Punjabi
    (r"[઀-૿]", "gu"),                    # Gujarati
    (r"[଀-୿]", "or"),                    # Odia
    (r"[஀-௿]", "ta"),                    # Tamil
    (r"[ఀ-౿]", "te"),                    # Telugu
    (r"[ಀ-೿]", "kn"),                    # Kannada
    (r"[ഀ-ൿ]", "ml"),                    # Malayalam
    (r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]", "ur"),  # Perso-Arabic
    (r"[᱐-᱿]", "sat"),                   # Ol Chiki — Santali
    (r"[ꯀ-꯿ꫠ-꫿]", "mni"),      # Meetei Mayek — Manipuri
    (r"[ঀ-৿]", "bn"),                    # Bengali script (shared)
    (r"[ऀ-ॿ]", "hi"),                    # Devanagari (shared)
)

# ── Tier 2: telling apart the languages that share a script ───────────────────
# WHOLE-WORD function words only — pronouns, copulas, "want", "how much". Two
# rules learned the hard way while writing this table:
#   • Match whole tokens, never substrings. Marathi "मला" is a substring of Nepali
#     "मलाई", so substring matching scores both languages on one Nepali word.
#   • Only list a language when detecting it CHANGES the reply. Maithili, Dogri
#     and Sanskrit all answer in Hindi (see REPLY_IN), which is also the
#     Devanagari default — so markers for them could only ever misfire. An early
#     draft had "कितना" under Dogri, which is plain Hindi and would have
#     misrouted ordinary Hindi chats.
_DEVANAGARI_MARKERS: dict[str, tuple[str, ...]] = {
    "mr": ("आहे", "आहेत", "नाही", "मला", "तुम्ही", "पाहिजे", "किंमत", "काय",
           "आणि", "माझ्या", "करा", "मिळेल", "कसे", "कुठे"),
    "ne": ("छ", "छु", "छन्", "तपाईं", "मलाई", "गर्न", "गर्नु", "हुन्छ", "कति",
           "राम्रो", "चाहिन्छ", "कस्तो"),
    "kok": ("आसा", "म्हाका", "तुमी", "जाय", "कितलो"),
}

# Assamese-only LETTERS. Unlike the tables above these are matched as substrings,
# because they live inside words rather than being words — and their presence is
# the single strongest signal that Bengali script is actually Assamese.
_ASSAMESE_LETTERS = ("ৰ", "ৱ")   # ৰ (RA with middle diagonal), ৱ (WA)
_BENGALI_MARKERS: dict[str, tuple[str, ...]] = {
    "as": ("মোৰ", "আপোনাৰ", "কিমান", "নাই", "লাগিব"),
}

# ── Display names. EVERY code above must appear here (see verify()) ───────────
NAMES: dict[str, str] = {
    "en": "English",
    "hi": "Hindi",
    "bn": "Bangla (Bengali)",
    "mr": "Marathi",
    "te": "Telugu",
    "ta": "Tamil",
    "gu": "Gujarati",
    "ur": "Urdu",
    "kn": "Kannada",
    "or": "Odia",
    "ml": "Malayalam",
    "pa": "Punjabi",
    "as": "Assamese",
    "ne": "Nepali",
    "sa": "Sanskrit",
    "mai": "Maithili",
    "sat": "Santali",
    "mni": "Manipuri (Meiteilon)",
    "kok": "Konkani",
    "ks": "Kashmiri",
    "sd": "Sindhi",
    "doi": "Dogri",
    "brx": "Bodo",
}

# ── Detected, but answered in something else ──────────────────────────────────
# The model's written output in these has NOT been verified, and a bad reply in
# the customer's own language is worse than a good one in a language they also
# read. Each target is the regional lingua franca. Delete an entry to start
# replying in that language directly.
#
# NOTE on the entries that cannot currently fire — ks, sd, brx, mai, doi, sa are
# named and mapped here but are NOT separately detectable: they share a script
# with a much larger language (Perso-Arabic with Urdu, Devanagari with Hindi) and
# have no marker table, so a message in them is detected as that larger language.
# The outcome is the same answer this table specifies, so nothing is lost. They
# stay listed so the intent is recorded if marker words are ever added — and so
# the choice is a decision on the page rather than an accident.
REPLY_IN: dict[str, str] = {
    "sat": "hi",     # Santali    — Jharkhand/WB/Odisha belt
    "mai": "hi",     # Maithili   — Bihar
    "doi": "hi",     # Dogri      — Jammu
    "brx": "hi",     # Bodo       — Assam
    "sd": "hi",      # Sindhi     — Gujarat/Maharashtra diaspora
    "ks": "ur",      # Kashmiri   — shares the Perso-Arabic script with Urdu
    "kok": "mr",     # Konkani    — Goa/coastal Maharashtra
    "mni": "en",     # Manipuri   — high English literacy in Manipur
    "sa": "hi",      # Sanskrit   — nobody transacts in it; answer in Hindi
}


_TOKEN_SPLIT = re.compile(r"[^\wऀ-ॿঀ-৿]+", re.UNICODE)


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_SPLIT.split(text or "") if t}


def _score_markers(text: str, table: dict[str, tuple[str, ...]]) -> str:
    """The language whose function words appear most often, or "" for none.

    Whole-token comparison, so "मला" (Marathi) is not found inside "मलाई"
    (Nepali). Counting rather than first-match-wins: one shared word shouldn't
    decide a language when another has five hits. Ties resolve to "" — better to
    fall back to the script's majority language than to guess between two."""
    words = _tokens(text)
    scores = {code: len(words & set(markers)) for code, markers in table.items()}
    best_hits = max(scores.values(), default=0)
    if not best_hits:
        return ""
    winners = [code for code, hits in scores.items() if hits == best_hits]
    return winners[0] if len(winners) == 1 else ""


def detect(message: str, fallback: str = "en") -> str:
    """The language code for a customer message.

    Never raises and never returns a code that has no name — callers rely on
    NAMES[detect(...)] being safe."""
    text_value = message or ""
    if not text_value.strip():
        return fallback or "en"

    for pattern, code in _SCRIPTS:
        if not re.search(pattern, text_value):
            continue
        if code == "hi":
            return _score_markers(text_value, _DEVANAGARI_MARKERS) or "hi"
        if code == "bn":
            if any(ch in text_value for ch in _ASSAMESE_LETTERS):
                return "as"
            return _score_markers(text_value, _BENGALI_MARKERS) or "bn"
        return code
    return fallback or "en"


def reply_language(code: str) -> str:
    """The code to actually answer in — usually the same one (see REPLY_IN)."""
    code = (code or "").lower()
    return REPLY_IN.get(code, code)


def reply_language_name(code: str) -> str:
    """The display name to put in Aria's language instruction, or "" when the
    answer should just be English/Hinglish."""
    resolved = reply_language(code)
    name = NAMES.get(resolved, "")
    return "" if name == "English" else name


def verify() -> list[str]:
    """Problems with this module's own tables. Empty list means consistent.

    Exists because the Telugu bug was precisely an inconsistency BETWEEN tables
    that neither table could reveal on its own; tests/test_brain_blocks.py asserts
    this returns nothing."""
    problems = []
    detectable = {code for _, code in _SCRIPTS}
    detectable |= set(_DEVANAGARI_MARKERS) | set(_BENGALI_MARKERS)
    for code in sorted(detectable):
        if code not in NAMES:
            problems.append(f"{code} is detectable but has no display name")
    for code, target in REPLY_IN.items():
        if code not in NAMES:
            problems.append(f"REPLY_IN has unknown source language {code}")
        if target not in NAMES:
            problems.append(f"REPLY_IN[{code}] points at unknown language {target}")
        if target in REPLY_IN:
            problems.append(f"REPLY_IN[{code}] -> {target}, which is itself redirected")
    for pattern, _ in _SCRIPTS:
        try:
            re.compile(pattern)
        except re.error as exc:
            problems.append(f"bad script pattern {pattern!r}: {exc}")
    return problems
