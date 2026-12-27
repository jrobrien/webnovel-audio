"""Text -> structured blocks + LitRPG-aware normalization.

Plain .txt splits on blank lines; HTML ingest (see `ingest.py`) produces the same
Block list but additionally carries `italic` character ranges so the segmenter can
route internal monologue to the `thought` voice.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

BlockKind = Literal["paragraph", "scene_break", "heading", "system", "chat"]

_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿"), None)

_CURLY = {
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"',
    "′": "'", "″": '"', "«": '"', "»": '"',
}

_SCENE_BREAK_LITERAL = {"***", "* * *", "---", "###", "• • •", "· · ·", "= = ="}
_SCENE_BREAK_RE = re.compile(r"^\s*(?:[*#~•·\-—–_=]\s*){3,}\s*$")

_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

_ORDINAL_SMALL = {
    "1": "first", "2": "second", "3": "third", "4": "fourth", "5": "fifth",
    "6": "sixth", "7": "seventh", "8": "eighth", "9": "ninth", "10": "tenth",
    "11": "eleventh", "12": "twelfth", "13": "thirteenth",
}

_INT_RE = re.compile(r"(?<![\w$.])(\d{1,4})(?![\w.])")
_ORD_RE = re.compile(r"(?<![\w])(\d{1,4})(st|nd|rd|th)\b", re.IGNORECASE)
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")
_LVL_RE = re.compile(r"\blvl\b\.?", re.IGNORECASE)
_WS_RE = re.compile(r"[ \t\n\r]+")
_SPACE_PUNCT_RE = re.compile(r" +([,.;:!?])")
_SPACED_ELLIPSIS_RE = re.compile(r"\.\s\.\s\.|\. \. \.")
_DECIMAL_RE = re.compile(r"(?<![\w.])(\d{1,4})\.(\d{1,4})(?![\w.])")
_HASHNUM_RE = re.compile(r"#\s?(\d{1,4})\b")
_PLUSMINUS_RE = re.compile(r"(?<=\d)\s*([+\-])\s*(?=\d)")
# 1-4, 10–15%, 2020-2021: written tight, a range far more often than arithmetic
_RANGE_RE = re.compile(r"(?<=\d)[-–](?=\d)")
# a leading sign (`Speed -1`, `+2 Strength`) is spoken, not dropped
_SIGN_RE = re.compile(r"(?<![\w.])([+\-])(?=\d)")

# Prose-level abbreviation / symbol expansions (applied before number-to-words).
_TEXT_SUBS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\be\.g\.", re.I), "for example"),
    (re.compile(r"\bi\.e\.", re.I), "that is"),
    (re.compile(r"\betc\.(?=\s|$)", re.I), "et cetera"),
    (re.compile(r"\bvs\.?(?=\s|$)", re.I), "versus"),
    (re.compile(r"\bw/o\b", re.I), "without"),
    (re.compile(r"\bw/\b", re.I), "with"),
    (re.compile(r"\ba\.m\.", re.I), " AM"),
    (re.compile(r"\bp\.m\.", re.I), " PM"),
    (re.compile(r"\s*&\s*"), " and "),
    (re.compile(r"(?<=\d)\s*%"), " percent"),
    (re.compile(r"(?<=\d)\s*°"), " degrees"),
]
# Star ratings in a stat box: `Offense: *****`, `a 1 * increase`, `Maximum 5* Rating`. The
# g2p says every asterisk, and the italic stripper below would swallow a lone one, so
# they become "N stars" first. A run glued to a word (`f***`, `**bold**`) is not a rating.
_STAR_RUN_RE = re.compile(r"(?<![\w*])\*{2,}(?![\w*])")
_STAR_COUNT_RE = re.compile(r"(?<![\w*])(\d+|one|two|three|four|five|six|seven|eight|nine|ten)(\s?)\*(?![\w*])", re.I)
_STAR_LONE_RE = re.compile(r"(?<=:)\s\*(?![\w*])")


def _stars(s: str) -> str:
    if "*" not in s:
        return s
    s = _STAR_RUN_RE.sub(lambda m: f" {len(m.group(0))} stars ", s)
    s = _STAR_COUNT_RE.sub(lambda m: f"{m.group(1)} " + ("star" if m.group(1).lower() in ("1", "one") else "stars"), s)
    return _STAR_LONE_RE.sub(" 1 star", s)


# Military rank abbreviations, spoken as the rank: `2LT` / `2nd Lt.` -> "second lieutenant",
# `Capt. Hale` -> "captain Hale". Case-sensitive, and a bare `Col`/`Gen`/`Lt` needs its
# period (or a name after it) so a word or acronym that merely looks like a rank is left alone.
_RANK_ORD = {"1": "first", "2": "second"}
_RANK_FULL = {
    "LTJG": "lieutenant junior grade", "LCDR": "lieutenant commander", "LCdr": "lieutenant commander",
    "LTC": "lieutenant colonel", "LtCol": "lieutenant colonel", "LTCOL": "lieutenant colonel",
    "MCPO": "master chief petty officer", "CPO": "chief petty officer",
    "RADM": "rear admiral", "VADM": "vice admiral",
    "SSgt": "staff sergeant", "SSG": "staff sergeant", "SFC": "sergeant first class",
    "MSG": "master sergeant", "SGM": "sergeant major", "PFC": "private first class",
    "SPC": "specialist", "CPT": "captain", "CAPT": "captain", "Capt": "captain",
    "SGT": "sergeant", "Sgt": "sergeant", "CDR": "commander", "Cdr": "commander",
    "Cpl": "corporal", "Pvt": "private", "Maj": "major", "Midn": "midshipman",
    "Ens": "ensign", "ENS": "ensign", "Adm": "admiral", "Col": "colonel", "Gen": "general",
    "Lt": "lieutenant",
}
_RANK_NEEDS_DOT = {"Col", "Gen", "Adm", "Ens"}    # words or names as well
_RANK_ORD_RE = re.compile(r"(?<![\w.])([12])(?:st|nd|d)?\s?(Lt|LT|Sgt|SGT|SG)\b\.?")
_RANK_PO_RE = re.compile(r"\bPO([123])\b")
_RANK_RE = re.compile(
    r"(?<![\w.])(Lt\.? ?Col|" + "|".join(sorted(_RANK_FULL, key=len, reverse=True))
    + r")(\.|(?=\s+[A-Z][a-z]))(?!\w)")
_RANK_LT_RE = re.compile(r"(?<![\w.])LT(?=\s+[A-Z][a-z])")


def _rank_word(m: re.Match[str]) -> str:
    key, dot = m.group(1), m.group(2)
    if re.fullmatch(r"Lt\.? ?Col", key):
        return "lieutenant colonel"
    if key in _RANK_NEEDS_DOT and dot != ".":
        return m.group(0)
    return _RANK_FULL[key]


def _ranks(s: str) -> str:
    s = _RANK_ORD_RE.sub(lambda m: _RANK_ORD[m.group(1)] + (
        " sergeant" if m.group(2).upper().startswith("S") else " lieutenant"), s)
    s = _RANK_PO_RE.sub(lambda m: "petty officer " + {"1": "first", "2": "second", "3": "third"}[m.group(1)] + " class", s)
    s = _RANK_LT_RE.sub("lieutenant", s)
    return _RANK_RE.sub(_rank_word, s)


_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10}


def _roman_value(r: str) -> int:
    """Value of a canonical I/V/X roman numeral (1-39), else 0 (not a numeral)."""
    total = 0
    for i, ch in enumerate(r):
        v = _ROMAN_VALUES[ch]
        total += -v if i + 1 < len(r) and _ROMAN_VALUES[r[i + 1]] > v else v
    if not 0 < total < 40:
        return 0
    # Reject non-canonical runs ("IIII", "VX", "IXI"): rebuild and compare.
    out = "X" * (total // 10)
    d = total % 10
    out += ("", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX")[d]
    return total if out == r else 0


_ROMAN_BODY = r"[IVX]{1,6}"
# A numeral after a label: "Class II", "Mark IV", "Model III-D", "level V".
# "II" and up take the label in any case; a bare "I" is also the pronoun, so it needs
# a capitalised label ("Class I", not "the class I joined") and may not be a contraction.
# Also the structural labels of a book: "Epilogue II", "Part III", "Book IV".
_ROMAN_LABELS = ("Mark", "Model", "Class", "Level", "Chapter", "Epilogue", "Prologue",
                 "Interlude", "Part", "Book", "Volume", "Act", "Arc")
_LABEL_ROMAN_RE = re.compile(
    r"\b((?:" + "|".join(f"[{w[0]}{w[0].lower()}]{w[1:]}|{w.upper()}" for w in _ROMAN_LABELS)
    + rf")\s+)({_ROMAN_BODY})(?:-(?=[A-Z]\b)|(?![\w'’]))")
_LABEL_CAP_RE = re.compile(
    r"(?:" + "|".join(f"{w}|{w.upper()}" for w in _ROMAN_LABELS) + r")\s+\Z")
# A numeral standing alone in parentheses, as chapter titles part-number: "(VII)".
_PAREN_ROMAN_RE = re.compile(rf"\(({_ROMAN_BODY})\)")


def _roman_label(m: re.Match[str]) -> str:
    n = _roman_value(m.group(2))
    if not n or (n == 1 and not _LABEL_CAP_RE.match(m.group(1))):
        return m.group(0)
    # "Mark I-D": the variant letter is its own word, not hyphenated onto the number
    return m.group(1) + int_to_words(n) + (" " if m.group(0).endswith("-") else "")


def _roman_paren(m: re.Match[str]) -> str:
    n = _roman_value(m.group(1))
    return f"({int_to_words(n)})" if n else m.group(0)


# "plastic-y", "same-y": a hyphenated -y suffix is read as the letter "why"
# (plastic-w-y). Join it; a stem ending in c takes a k so it stays a hard c.
_Y_SUFFIX_RE = re.compile(r"\b([A-Za-z]{3,}?)(c?)-y\b(?!-)")


def _y_suffix(m: re.Match[str]) -> str:
    return m.group(1) + m.group(2) + ("ky" if m.group(2) else "y")


def _romans(s: str) -> str:
    s = _LABEL_ROMAN_RE.sub(_roman_label, s)
    return _PAREN_ROMAN_RE.sub(_roman_paren, s)


_MD_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)([^*\n]+?)\*(?!\*)")
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF←-⇿"
    "⌀-⏿⬀-⯿️‍]+"
)
_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")
_LETNUM_RE = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")
_ALLCAPS_RE = re.compile(r"\b([A-Z][A-Z'’]{3,})\b")

_CAPS_WORD_RE = re.compile(r"[A-Z][A-Z'’\-]*[A-Z]")   # 2+ all-caps letters
_ROMAN_RE = re.compile(r"[IVXLCDM]+\Z")
_CAPS_STRIP = "\"'’“”‘()[].,!?;:…—–*"

# Inverted Spanish punctuation — the trailing ? / ! already carries the intonation,
# and a leading ¿ can nudge espeak toward a Spanish reading of the clause.
_INVERTED_PUNCT = dict.fromkeys(map(ord, "¿¡"), None)


def _fold_latin_additional(s: str) -> str:
    """Latin Extended Additional (U+1E00-1EFF: ṃ ṛ ṣ ṇ ḥ, Vietnamese ẵ ế ệ…) -> its base letters.

    The g2p handles ā, ś, ë and the like, but spells these out by Unicode name ("Latin
    small letter m with dot below"), so Sanskrit terms (Saṃsāra, Kṛṣṇa) and Vietnamese
    names (Đà Nẵng) came out as a string of letter names. Dropping the marks leaves a
    word it can say; the rest of the text, including Latin-1 and Extended-A accents,
    is untouched."""
    if s.isascii():
        return s
    out = []
    for ch in s:
        if 0x1E00 <= ord(ch) <= 0x1EFF:
            base = "".join(c for c in unicodedata.normalize("NFD", ch)
                           if not unicodedata.combining(c))
            out.append({"\u1e9e": "SS", "\u1e9b": "s"}.get(ch, base))
        else:
            out.append(ch)
    return "".join(out)


def _strip_combining_marks(s: str) -> str:
    """Letters smothered in combining marks ("Zalgo" glitch text) -> the plain letters.

    An author's corrupted-voice effect stacks marks on every letter (“̴̨̡̎W̴͓̭̝͛͋h̷̩̹̆̽̑ḁ̴̗̌t̷̬̗͑̋̅”). The g2p cannot say a
    bare mark, a quote that held only marks became an empty segment that failed the whole chapter,
    and letters the marks happened to compose with came out as ä, è, ÿ ("ärè ÿou"). So each letter
    is taken with its marks: if together they compose into one real character (é, ā, ü, ế) it is
    an ordinary accent and stays; anything left over means decoration, and the letter loses all of
    its marks. Marks with no letter to sit on are dropped."""
    if s.isascii():
        return s
    out: list[str] = []
    cluster = ""
    for ch in unicodedata.normalize("NFD", s) + "\0":
        if cluster and unicodedata.combining(ch):
            cluster += ch
            continue
        if cluster:
            comp = unicodedata.normalize("NFC", cluster)
            out.append(comp if len(comp) == 1 else cluster[0])
        cluster = "" if ch == "\0" else ch
        if cluster and unicodedata.combining(cluster):
            cluster = ""                          # a mark with nothing under it
    return "".join(out)


def _strip_foreign_scripts(s: str) -> str:
    """Drop letters from non-Latin scripts (Han, Kana, Hangul, Cyrillic, Arabic…).

    The g2p can't speak them — it emits "chinese letter chinese letter" or spells
    Cyrillic out letter-name by letter-name. A translated work that leaves a stray
    glyph in should just skip it, not narrate a placeholder. Accented Latin
    (é, ñ, ü, ā, ǐ) is kept — espeak handles it; the Latin Extended Additional block
    it cannot (ṃ, ẵ…) is folded to base letters first, by `_fold_latin_additional`.
    """
    if s.isascii():
        return s
    out = []
    for ch in s:
        o = ord(ch)
        if unicodedata.category(ch)[0] == "L" and not (
            o < 0x0250                       # Latin + Latin-1 + Extended-A/B
            or 0x1E00 <= o <= 0x1EFF         # Latin Extended Additional
            or 0x0250 <= o <= 0x02AF         # IPA extensions
        ):
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def _dampen_caps(s: str) -> str:
    """Fold shouted ALL-CAPS to normal case so the g2p doesn't spell it out.

    ("DAMN IT!" -> "damn it!"; espeak reads a short all-caps token as letters:
    IT -> "eye-tee", US -> "you-ess".)  A lone all-caps word is left alone unless
    it is <=2 letters or sits next to another all-caps word (a shouting run), so
    real acronyms ("the FBI", "a USB port", "Chapter IV") survive.
    """
    parts = re.split(r"(\s+)", s)
    words = parts[::2]
    core = [w.strip(_CAPS_STRIP) for w in words]
    isc = [bool(c) and _CAPS_WORD_RE.fullmatch(c) is not None
           and _ROMAN_RE.match(c) is None for c in core]
    for i, w in enumerate(words):
        if not isc[i]:
            continue
        run = (i and isc[i - 1]) or (i + 1 < len(isc) and isc[i + 1])
        if run or len(core[i]) <= 2:
            parts[i * 2] = w.lower()
    return "".join(parts)


@dataclass
class Block:
    kind: BlockKind
    text: str = ""
    italic: list[tuple[int, int]] = field(default_factory=list)
    meta: dict = field(default_factory=dict)   # kind-specific: chat -> {user, location}


def _under_1000(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        tens, ones = divmod(n, 10)
        return _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")
    hundreds, rest = divmod(n, 100)
    return f"{_ONES[hundreds]} hundred" + (f" {_under_1000(rest)}" if rest else "")


def int_to_words(n: int) -> str:
    if n < 0:
        return "minus " + int_to_words(-n)
    if n == 0:
        return "zero"
    parts: list[str] = []
    for unit, name in ((1_000_000, "million"), (1000, "thousand"), (1, "")):
        if n >= unit:
            q, n = divmod(n, unit)
            parts.append(_under_1000(q) + (f" {name}" if name else ""))
    return " ".join(parts)


def _ordinal_words(num: str) -> str:
    if num in _ORDINAL_SMALL:
        return _ORDINAL_SMALL[num]
    words = int_to_words(int(num))
    if words.endswith("y"):
        return words[:-1] + "ieth"
    tail = {
        "one": "first", "two": "second", "three": "third", "five": "fifth",
        "eight": "eighth", "nine": "ninth", "twelve": "twelfth",
    }
    for k, v in tail.items():
        if words.endswith(k):
            return words[: -len(k)] + v
    return words + "th"


def _strip_zero_width(s: str) -> str:
    return s.translate(_ZERO_WIDTH)


_DEQUOTE_TABLE = {ord(k): v for k, v in _CURLY.items()}


def dequote_preserving(s: str) -> str:
    """Curly -> ASCII quotes, one char for one char (offsets stay valid)."""
    return s.translate(_DEQUOTE_TABLE)


def _dequote(s: str) -> str:
    return s.translate(_DEQUOTE_TABLE)


def _decimal_words(m: re.Match[str]) -> str:
    whole, frac = m.group(1), m.group(2)
    digits = " ".join(_ONES[int(d)] for d in frac)
    return f"{int_to_words(int(whole))} point {digits}"


# `~` as an author's sing-song / drawn-out marker ("Oh, Disciple~", "Ah~ no", "go~~"),
# not a symbol to read out: a short pause when a word follows, otherwise nothing.
# Between numbers it is a range ("5~10"), before one "about" ("~100").
_TILDE_RANGE_RE = re.compile(r"(?<=\d)\s*~\s*(?=\d)")
_TILDE_ABOUT_RE = re.compile(r"(?<![\w~])~\s*(?=\d)")
_TILDE_PAUSE_RE = re.compile(r"(?<=\w)~+(?=\s+\w)")
_TILDE_RE = re.compile(r"\s*~+")
_ONLY_QUESTIONS_RE = re.compile(r"\?{2,}")
_ARROW_RE = re.compile(r"\s*(?:->|=>|→|➔|➜)\s*")
_TRAILING_ARROW_RE = re.compile(r"\s*(?:->|=>|→|➔|➜)\s*$")
# `???` standing alone as a stat value ("Jade -> ???", "Legendary, ???", "(???)"),
# not "What???"; in a stat readout it means "not known yet"
_UNKNOWN_RE = re.compile(r"\s*(?<![\w?])\?{3,}(?![\w?])")
_PAREN_SIGN_RE = re.compile(r"\(([+-])\)")
_EQUALS_RE = re.compile(r"\s=\s")

def normalize_text(s: str, *, dampen_caps: bool = True) -> str:
    """Spoken-form normalization. Keeps `…` (TTS renders the trailing pause well)."""
    s = unicodedata.normalize("NFC", s)
    s = _strip_zero_width(s)
    s = _fold_latin_additional(s)
    s = _strip_combining_marks(s)
    if "~" in s:
        s = _TILDE_RANGE_RE.sub(" to ", s)
        s = _TILDE_ABOUT_RE.sub("about ", s)
        s = _TILDE_PAUSE_RE.sub(",", s)
        s = _TILDE_RE.sub("", s)
    s = _ARROW_RE.sub(" to ", _TRAILING_ARROW_RE.sub("", s))
    s = _EMOJI_RE.sub(" ", s)
    s = s.translate(_INVERTED_PUNCT)
    s = _strip_foreign_scripts(s)
    s = _dequote(s)
    s = _stars(s)
    s = _ranks(s)
    s = _romans(s)
    s = _Y_SUFFIX_RE.sub(_y_suffix, s)
    s = _MD_ITALIC_RE.sub(r"\1", s)
    if dampen_caps:
        s = _dampen_caps(s)
    s = _SPACED_ELLIPSIS_RE.sub("…", s)
    s = s.replace("...", "…")
    s = _THOUSANDS_RE.sub("", s)
    s = _RANGE_RE.sub(" to ", s)
    s = s.replace("—", " — ").replace("–", " – ").replace("--", " — ")
    for pattern, repl in _TEXT_SUBS:
        s = pattern.sub(repl, s)
    s = _HASHNUM_RE.sub(lambda m: f"number {int_to_words(int(m.group(1)))}", s)
    s = _PLUSMINUS_RE.sub(lambda m: " plus " if m.group(1) == "+" else " minus ", s)
    s = _SIGN_RE.sub(lambda m: "plus " if m.group(1) == "+" else "minus ", s)
    s = _LVL_RE.sub("level", s)
    s = _DECIMAL_RE.sub(_decimal_words, s)
    s = _ORD_RE.sub(lambda m: _ordinal_words(m.group(1)), s)
    s = _INT_RE.sub(lambda m: int_to_words(int(m.group(1))), s)
    s = _WS_RE.sub(" ", s)
    s = _SPACE_PUNCT_RE.sub(r"\1", s)
    return s.strip()


_ANNOUNCE_RE = re.compile(r"\s*(?:\[[^\]]*\]|\([^)]*\))")


def short_title(title: str) -> str:
    """A series title as it is said aloud: the `[...]` and `(...)` chunks removed.

    Authors use them for announcements ("[Book 1 & 2 Completed]", "(LitRPG / OP MC)"),
    which are noise read aloud before every chapter. A title that is nothing but
    brackets is returned unchanged."""
    out = _WS_RE.sub(" ", _ANNOUNCE_RE.sub("", title or "")).strip(" -–—:,;")
    return out or (title or "").strip()


_CHAPTER_HEAD_RE = re.compile(r"^\s*(?:chapter\s+|ch\.?\s*)?(\d{1,4})\s*[.\-:)\]]*\s*(.*)$", re.I)


def normalize_heading(s: str) -> str:
    """Speak a chapter heading naturally: '1- Blade Of Old' -> 'Chapter One. Blade Of Old'."""
    m = _CHAPTER_HEAD_RE.match(s)
    if m:
        num = int_to_words(int(m.group(1))).capitalize()
        rest = m.group(2).strip(" .:-–—")
        return normalize_text(f"Chapter {num}" + (f". {rest}" if rest else ""))
    return normalize_text(s)


def normalize_username(handle: str) -> str:
    """A stream handle -> something speakable: 'Forever1stCommenter' -> 'Forever first Commenter'."""
    h = handle.strip().lstrip("@[").rstrip("]:").strip()
    if _ONLY_QUESTIONS_RE.fullmatch(h):
        return "unknown"                    # a viewer shown as `???`
    h = _CAMEL_RE.sub(" ", h)
    h = _LETNUM_RE.sub(" ", h)
    h = re.sub(r"[_\-.]+", " ", h)
    h = re.sub(r"\b(\d{1,4}) (st|nd|rd|th)\b", r"\1\2", h, flags=re.I)  # "1 st" -> "1st"
    return normalize_text(h) or handle.strip()


def normalize_chat_message(s: str, *, dampen_caps: bool = True) -> str:
    s = s.lstrip("[").rstrip("]").strip()
    s = re.sub(r"(?<!\w)@(\w)", r"\1", s)          # drop @ from mentions
    if dampen_caps:
        s = _ALLCAPS_RE.sub(lambda m: m.group(1).capitalize(), s)   # lone long shouts
    return normalize_text(s, dampen_caps=dampen_caps)


_SYSTEM_SUBS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bHP\b"), "hit points"),
    (re.compile(r"\bMP\b"), "mana points"),
    (re.compile(r"\b(SP|EP)\b"), "stamina points"),
    (re.compile(r"\b(XP|EXP)\b"), "experience"),
    (re.compile(r"\bLv\.?\b|\bLvl\.?\b", re.I), "Level"),
    (re.compile(r"\bSTR\b"), "Strength"),
    (re.compile(r"\bDEX\b"), "Dexterity"),
    (re.compile(r"\bCON\b"), "Constitution"),
    (re.compile(r"\bINT\b"), "Intelligence"),
    (re.compile(r"\bWIS\b"), "Wisdom"),
    (re.compile(r"\bCHA\b"), "Charisma"),
    (re.compile(r"\bVIT\b"), "Vitality"),
    (re.compile(r"\bAGI\b"), "Agility"),
]
_RATIO_RE = re.compile(r"\b(\d{1,5})\s*/\s*(\d{1,5})\b")
_PIPE_PAIR_RE = re.compile(r"(\d)\s*\|\s*(?=\d)")


def normalize_system(s: str) -> str:
    """Extra spoken-form rules for LitRPG status boxes / stat lines."""
    s = _TRAILING_ARROW_RE.sub("", s)       # `Level 1 ->` with nothing after it: not "level one to"
    s = _ARROW_RE.sub(" to ", s)
    s = _PIPE_PAIR_RE.sub(r"\1, ", s)       # `6|30`: two numbers, not a time
    s = s.replace("[", " ").replace("]", " ")
    s = _UNKNOWN_RE.sub(
        lambda m: "unknown" if m.start() == 0 or s[m.start() - 1] in "([" else " unknown", s)
    s = _PAREN_SIGN_RE.sub(lambda m: " plus" if m.group(1) == "+" else " minus", s)   # `Jade(+)`
    s = _EQUALS_RE.sub(" equals ", s)
    for pattern, repl in _SYSTEM_SUBS:
        s = pattern.sub(repl, s)
    s = _RATIO_RE.sub(
        lambda m: f"{int_to_words(int(m.group(1)))} out of {int_to_words(int(m.group(2)))}", s
    )
    s = re.sub(r"(?<=[a-z])%", " percent", s)       # `1/100%` once the ratio is words
    return normalize_text(s, dampen_caps=False)   # keep stat-box acronyms (AC, DR, …)


def is_scene_break(line: str) -> bool:
    compact = line.strip()
    if compact in _SCENE_BREAK_LITERAL:
        return True
    return len(compact) <= 12 and bool(_SCENE_BREAK_RE.match(compact))


def load_blocks_from_text(raw: str) -> list[Block]:
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[Block] = []
    for chunk in re.split(r"\n\s*\n", raw):
        stripped = chunk.strip()
        if not stripped:
            continue
        if is_scene_break(stripped):
            blocks.append(Block("scene_break"))
            continue
        text = " ".join(line.strip() for line in stripped.splitlines() if line.strip())
        blocks.append(Block("paragraph", text))
    return blocks
