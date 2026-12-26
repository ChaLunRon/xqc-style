"""Pure-Python port of the xQcify rule engine.

Ported function-by-function from xQcify-for-dsh ``engine.js``, itself a port of
xQcify-for-Codex (https://github.com/wishlessable/xQcify-for-Codex).

MIT License -- Copyright (c) 2026 wishlessable and contributors.
The full upstream license text is kept in ``corpus/NOTICE.txt``.

Only the Python standard library and the JSON corpus in ``corpus/`` are used.
Public API: ``rewrite(raw: str) -> str``.  Variation state (recent outputs and
the phrase sets) is process-global, exactly like the JS module statics.
"""

from __future__ import annotations

import json
import math
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = ["rewrite"]

_CORPUS_DIR = Path(__file__).resolve().parent / "corpus"


def _load_corpus(name: str, key: str) -> Any:
    with (_CORPUS_DIR / name).open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    return data[key]


_LIT = _load_corpus("literals.json", "literals")
_SCENE_DEFS = _load_corpus("scenes.json", "scenes")
_VOICE = _load_corpus("voice.json", "voice")


def L(line: int, idx: int = 0) -> str:
    """Fetch one extracted literal; raise loudly if a key goes missing."""
    key = f"{line}:{idx}"
    value = _LIT.get(key)
    if value is None:
        raise KeyError(f"xqcfify engine: missing literal {key}")
    return value


# ---------------------------------------------------------------------------
# JS -> Python regex bridge
# ---------------------------------------------------------------------------

# ECMAScript WhiteSpace + LineTerminator (what JS \s and String.prototype.trim
# use).  Python's re.ASCII \s is only [ \t\n\r\f\v], so \s in the corpus regexes
# is rewritten to this explicit set below instead of relying on ASCII \s.
_JS_SPACE_BODY = (
    r" \t\n\r\f\v\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_JS_SPACE = frozenset(
    "\t\n\v\f\r \u00a0\u1680"
    + "".join(chr(cp) for cp in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_JS_SPACE_RE = re.compile("[" + _JS_SPACE_BODY + "]")
# JS `.` (no s flag) does not match any LineTerminator; Python's only excludes \n.
_JS_DOT = r"[^\n\r\u2028\u2029]"


def _translate_js_pattern(pattern: str) -> str:
    """Translate the few JS-only regex constructs the corpus relies on.

    * ``\\s`` outside a class -> explicit JS whitespace class; inside a class ->
      the explicit class body.
    * ``.`` outside a class -> excludes all four JS line terminators.
    * ``$`` outside a class -> ``\\Z`` (JS ``$`` without m means end of input;
      Python ``$`` also matches before a trailing newline).
    Everything else (including ``\\w \\d \\b``, handled by re.ASCII, and fixed
    width lookbehinds) is passed through untouched.
    """
    out: list[str] = []
    in_class = False
    i = 0
    n = len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            if i + 1 < n:
                nxt = pattern[i + 1]
                if nxt == "s":
                    out.append(_JS_SPACE_BODY if in_class else "[" + _JS_SPACE_BODY + "]")
                elif nxt == "S" and not in_class:
                    out.append("[^" + _JS_SPACE_BODY + "]")
                else:
                    out.append(c + nxt)
                i += 2
                continue
            out.append(c)
            i += 1
            continue
        if c == "[" and not in_class:
            in_class = True
            out.append(c)
        elif c == "]" and in_class:
            in_class = False
            out.append(c)
        elif not in_class and c == ".":
            out.append(_JS_DOT)
        elif not in_class and c == "$":
            out.append(r"\Z")
        else:
            out.append(c)
        i += 1
    return "".join(out)


def R(pattern: str, flags: str = "") -> re.Pattern[str]:
    """Compile a regex with the same options the JS engine used.

    The JS engine never uses the ``u`` flag, so ``\\w \\d \\b`` are ASCII; every
    compiled pattern therefore carries ``re.ASCII``.  ``i`` becomes
    ``re.IGNORECASE`` (with re.ASCII this is ASCII-only case folding, matching
    JS non-Unicode ignoreCase).  ``g`` is expressed at the call site through
    finditer/sub, since Python pattern objects are stateless.
    """
    compiled_flags = re.ASCII
    if "i" in flags:
        compiled_flags |= re.IGNORECASE
    return re.compile(_translate_js_pattern(pattern), compiled_flags)


def _to_code_units(text: str) -> str:
    """Represent a Python str the way JS sees it: one char per UTF-16 unit.

    Astral characters (emoji etc.) become a surrogate pair so ``len``, slicing
    and regex indices match JS ``String`` semantics.  BMP-only strings take the
    fast path unchanged.
    """
    if all(ord(ch) <= 0xFFFF for ch in text):
        return text
    raw = text.encode("utf-16-le", "surrogatepass")
    return "".join(chr(raw[i] | (raw[i + 1] << 8)) for i in range(0, len(raw), 2))


def _from_code_units(text: str) -> str:
    """Inverse of _to_code_units: recombine valid surrogate pairs."""
    if all(ord(ch) <= 0xFFFF for ch in text):
        # Still may contain valid pairs spelled as two surrogates.
        if not any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
            return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def _trim(text: str) -> str:
    """JS String.prototype.trim (ECMAScript WhiteSpace + LineTerminator)."""
    start = 0
    end = len(text)
    while start < end and text[start] in _JS_SPACE:
        start += 1
    while end > start and text[end - 1] in _JS_SPACE:
        end -= 1
    return text[start:end]


def escapeRegExp(text: str) -> str:
    """Escape a literal string for interpolation into a regex (Regex.Escape)."""
    return re.sub(r"([.*+?^${}()|[\]\\])", r"\\\1", text)


def trimChars(text: str, chars: str) -> str:
    """Trim the exact character set the C# Trim(' ','：',':','。','.') used."""
    start = 0
    end = len(text)
    while start < end and chars.find(text[start]) != -1:
        start += 1
    while end > start and chars.find(text[end - 1]) != -1:
        end -= 1
    return text[start:end]


@dataclass(slots=True, frozen=True)
class _Scene:
    cue: re.Pattern[str]
    reactions: tuple[str, ...]
    callbacks: tuple[str, ...]


@dataclass(slots=True)
class _Topic:
    offset: int
    label: str
    phrase: str
    scene: int | None


# 23 scene templates (Scenes.cs). Cues are case-insensitive, as in the C# source.
_SCENES: tuple[_Scene, ...] = tuple(
    _Scene(
        cue=R(scene["cue"], "i"),
        reactions=tuple(scene["reactions"].split("|")),
        callbacks=tuple(scene["callbacks"].split("|")),
    )
    for scene in _SCENE_DEFS
)

# Process-global variation state, mirroring FullRewrite's statics:
# `recent` remembers the last outputs, `lastPhrases` the phrases used in the
# previous round, and `thisRound` the phrases used in the current round.
_recent: list[str] = []
_last_phrases: set[str] = set()
_this_round: set[str] = set()


def pick(*items: str) -> str:
    """Pick a phrase not used in this round, avoiding the previous round's phrases when possible."""
    start = math.floor(random.random() * len(items))
    for pass_no in range(2):
        for i in range(len(items)):
            phrase = items[(start + i) % len(items)]
            if pass_no == 0 and phrase in _last_phrases:
                continue
            if phrase in _this_round:
                continue
            _this_round.add(phrase)
            return phrase
    return items[start]


_PROTECTED_SPANS = R(L(24), "g")
_COND_BEFORE = R(L(39), "i")
_BOUNDARY = R(L(44), "i")
_CLAUSES = R(L(45), "g")
_VERB = R(L(46))
_QUANTITY = R(L(47), "i")
_SPLIT_WORDS = R(L(57))
_ENGLISH_PREFIX = R(L(58), "i")
_FEEL_PREFIX = R(L(59))
_LABEL_CHECK = R(L(60))
_LABEL_HIT_BAD = R(L(62))
_WORD_CN = R(L(63, 0))
_WORD_EN = R(L(63, 1))
_LIMIT_BAD = R(L(76))
_SKIP_START = R(L(79), "i")
_NUMBER_BAD = R(L(81))
_FALLBACK_BAD = R(L(82), "i")
_SCENE_NEG = R(L(90))
_SITUATION_GUARD = R(L(113))
_SYMPTOM = R(L(114))
_CHANGE = R(L(119))
_END_CHANGE = R(L(128))
_WHY = R(L(135))
_BAG = R(L(137, 0))
_ANIM = R(L(139, 0))
_BUTTON = R(L(139, 1))
_SLOW = R(L(141))
_TEMPLATE = R(L(143))
_EXPLAIN = R(L(149))
_CHANGE_MAIN = R(L(159))
_PUNCT_BEFORE = R(L(171, 0))
_NEXT_START = R(L(177, 0))
_END_PUNCT = R(L(181, 0))
_RECONNECT_SUFFIX = L(183, 0)
_LIMIT_API_A = R(L(186, 0))
_LIMIT_API_B = R(L(186, 1), "i")
_LIMIT_READ = R(L(187, 0))
_CONTROL_CHARS = R(L(195), "g")
_CJK = R(L(197, 0))
_LATIN = R(L(197, 1))

# Inline regexes in engine.js that are not bound to named constants.
_EN_LOAD = R(L(102), "i")
_EN_ANIM = R(L(104), "i")
_EN_BUG = R(L(106), "i")
_TRAILING_DOTS = re.compile(r"\.+\Z")


def cuts(mask: str, cn: bool) -> list[int]:
    """Sentence cut points on the same-length mask (FullRewrite.Cuts).

    Returns the indices just after each usable pause, respecting bracket depth,
    minimum distances, and conditional clauses.
    """
    result: list[int] = []
    open_chars = L(31)
    close_chars = L(32)
    strong_set = L(34)
    comma_set = L(35)
    next_set = L(37)
    depth = 0
    last = 0
    for i in range(len(mask) - 1):
        c = mask[i]
        if c in open_chars:
            depth += 1
        if c in close_chars and depth > 0:
            depth -= 1
        if depth > 0:
            continue
        strong = (c in strong_set) or (c == "." and _JS_SPACE_RE.search(mask[i + 1]) is not None)
        if not strong and c not in comma_set:
            continue
        if i - last < (5 if cn else 15) or len(mask) - i < (6 if cn else 14):
            continue
        if mask[i + 1] in next_set:
            continue
        before = mask[last:i]
        if not strong and _COND_BEFORE.search(before):
            continue
        result.append(i + 1)
        last = i + 1
    return result


def label(clause: str, hit: re.Match[str] | None, cn: bool) -> str:
    """Derive a short spoken label for one clause (FullRewrite.Label)."""
    part = trimChars(clause, " ：:。.")
    if cn:
        part = _VERB.sub("", part, count=1)
        part = _SPLIT_WORDS.split(part)[0]
    else:
        part = _ENGLISH_PREFIX.sub("", part, count=1)
    part = _FEEL_PREFIX.sub("", part, count=1)
    if _LABEL_CHECK.search(part):
        part = ""
    hit_text = hit.group(0) if hit is not None else None
    if (
        2 <= len(part) <= (16 if cn else 32)
        and "__" not in part
        and (hit_text is None or hit_text in part)
    ):
        return part
    if hit_text is not None and not _LABEL_HIT_BAD.search(hit_text):
        return hit_text
    word = (_WORD_CN if cn else _WORD_EN).search(part)
    return word.group(0) if word is not None else L(64, 0 if cn else 1)


def analyze(mask: str, cn: bool) -> tuple[list[_Topic], str | None, str | None]:
    """Analyze the mask into topics, plus the extracted restriction and number (FullRewrite.Analyze).

    Scenes are matched only for Chinese input, at most 4.
    """
    topics: list[_Topic] = []
    limit: str | None = None
    number: str | None = None
    seen: set[int] = set()
    fallback: _Topic | None = None
    skip = False
    for m in _CLAUSES.finditer(mask):
        c = _trim(m.group(0))
        if len(c) == 0:
            continue
        if _BOUNDARY.search(c):
            if limit is None and not _LIMIT_BAD.search(c) and len(c) <= 32:
                limit = _TRAILING_DOTS.sub("", c)
            skip = True
            continue
        if skip and _SKIP_START.search(c):
            continue
        skip = False
        if number is None and _QUANTITY.search(c) and not _NUMBER_BAD.search(c):
            quantity_match = _QUANTITY.search(c)
            assert quantity_match is not None
            number = quantity_match.group(0)
        if fallback is None and len(c) > 1 and not _FALLBACK_BAD.search(c):
            fallback = _Topic(offset=m.start(), label=label(c, None, cn), phrase=c, scene=None)
        if not cn or len(topics) >= 4:
            continue
        best: re.Match[str] | None = None
        chosen: int | None = None
        for sc_idx, sc in enumerate(_SCENES):
            h = sc.cue.search(c)
            if not h:
                continue
            if sc_idx in seen:
                break
            if _SCENE_NEG.search(c[: h.start()]):
                continue
            best = h
            chosen = sc_idx
            break
        if best is None:
            continue
        assert chosen is not None
        topics.append(
            _Topic(
                offset=m.start() + best.start(),
                label=label(c, best, True),
                phrase=c,
                scene=chosen,
            )
        )
        seen.add(chosen)
    if len(topics) == 0:
        topics.append(
            fallback
            if fallback is not None
            else _Topic(offset=0, label=L(97, 0 if cn else 1), phrase="", scene=None)
        )
    return topics, limit, number


def english(d: _Topic, end: bool) -> str:
    """English reactions (FullRewrite.English)."""
    s = d.phrase
    who = d.label
    if _EN_LOAD.search(s):
        return L(103, 0 if end else 1)
    if _EN_ANIM.search(s):
        return L(105, 0 if end else 1)
    if _EN_BUG.search(s):
        return L(107, 0 if end else 1)
    if end:
        return pick(L(108, 0), L(108, 1))
    return pick(L(109, 0) + who + L(109, 1), L(109, 2) + who + L(109, 3))


def situation(clause: str) -> str | None:
    """Recombine trigger/symptom or before/after change when the clause supplies both (FullRewrite.Situation)."""
    if _SITUATION_GUARD.search(clause):
        return None
    symptom = _SYMPTOM.search(clause)
    if symptom:
        cause = symptom.group(1)
        effect = symptom.group(2)
        return pick(
            L(117, 0) + cause + L(117, 1) + effect + L(117, 2),
            L(117, 3) + cause + L(117, 4) + effect + L(117, 5),
            L(117, 6) + cause + L(117, 7) + effect + L(117, 8),
        )
    change = _CHANGE.search(clause)
    if change:
        a = change.group(1)
        b = change.group(3)
        return pick(
            L(122, 0) + a + L(122, 1) + b + L(122, 2),
            L(122, 3) + a + L(122, 4) + b + L(122, 5),
        )
    return None


def reaction(d: _Topic, cn: bool, end: bool) -> str:
    """One spoken reaction for one topic (FullRewrite.Reaction)."""
    if not cn:
        return english(d, end)
    if end and d.scene is None and _END_CHANGE.search(d.phrase):
        return pick(L(128, 1), L(128, 2), L(128, 3))
    if not end:
        specific = situation(d.phrase)
        if specific is not None and (d.scene is None or random.random() < 0.25):
            return specific
    if len(d.phrase) == 0:
        return pick(L(130, 0), L(130, 1))
    if d.scene is not None:
        scene = _SCENES[d.scene]
        chosen = scene.callbacks if end else scene.reactions
        line = pick(*chosen).replace("$", d.label)
        if end:
            return line
        if _WHY.search(d.phrase) and random.random() < 0.5:
            return pick(L(136, 0), L(136, 1), L(136, 2)) + line
        if _BAG.search(d.phrase) and L(137, 1) in d.phrase:
            return pick(L(138, 0), L(138, 1))
        if _ANIM.search(d.phrase) and _BUTTON.search(d.phrase):
            return pick(line, L(140, 0))
        if _SLOW.search(d.phrase) and random.random() < 0.5:
            return pick(L(142, 0), line)
        if _TEMPLATE.search(d.phrase) and random.random() < 0.5:
            return pick(L(144, 0), L(144, 1))
        return line
    w = d.label
    if end:
        return pick(
            L(148, 0) + w + L(148, 1),
            L(148, 2) + w + L(148, 3),
            L(148, 4) + w + L(148, 5),
        )
    if _EXPLAIN.search(d.phrase):
        return pick(L(150, 0) + w + L(150, 1), L(150, 2) + w + L(150, 3))
    return pick(
        L(151, 0) + w + L(151, 1),
        L(151, 2) + w + L(151, 3),
        L(151, 4) + w + L(151, 5),
    )


def render(input: str, mask: str, cn: bool, cut_list: list[int]) -> str:
    """Full spoken rendering of one input (FullRewrite.Render)."""
    topics, limit, number = analyze(mask, cn)
    main = topics[0]
    parts: list[str] = []
    call = pick(*_VOICE["calm"])
    if cn and _CHANGE_MAIN.search(main.phrase):
        parts.append(pick(L(159, 1), L(159, 2), L(159, 3), L(159, 4)))
    elif cn and len(main.phrase) == 0:
        parts.append(pick(L(160, 0), L(160, 1), L(160, 2), L(160, 3)))
    elif cn:
        parts.append(
            pick(
                call + L(161, 0) + main.label + L(161, 1),
                L(161, 2) + main.label + L(161, 3),
                L(161, 4),
                L(161, 5),
                L(161, 6) + main.label + L(161, 7),
                L(161, 8),
            )
        )
    else:
        parts.append(
            pick(
                call + L(162, 0),
                L(162, 1),
                L(162, 2),
                L(162, 3),
                L(162, 4),
            )
        )
    pos = 0
    for i, d in enumerate(topics):
        cut = next((x for x in cut_list if x > d.offset and x > pos), 0)
        if i + 1 < len(topics) and cut > topics[i + 1].offset:
            cut = 0
        if cut <= 0 or d.scene is None or not cn:
            cut = len(input)
        parts.append(input[pos:cut])
        pos = cut
        if cut > 0 and not _PUNCT_BEFORE.search(input[cut - 1]):
            parts.append(L(171, 1) if cn else L(171, 2))
        if not cn:
            parts.append(L(172))
        parts.append(reaction(d, cn, False))
        if pos == len(input):
            break
        next_text = mask[pos : pos + min(60, len(mask) - pos)]
        if _BOUNDARY.search(next_text):
            parts.append(pick(L(176, 0), L(176, 1), L(176, 2), L(176, 3)))
        elif not _NEXT_START.search(next_text):
            parts.append(pick(L(177, 1), L(177, 2), L(177, 3), L(177, 4)))
    if pos < len(input):
        parts.append(input[pos:])
        if not _END_PUNCT.search(input):
            parts.append(L(181, 1))
    if (
        number is not None
        and cn
        and R(escapeRegExp(number) + _RECONNECT_SUFFIX).search(mask)
        and L(183, 1) in number
    ):
        parts.append(pick(L(184, 0) + number + L(184, 1), L(184, 2) + number + L(184, 3)))
    elif number is not None and cn:
        parts.append(pick(L(185, 0) + number + L(185, 1), L(185, 2) + number + L(185, 3)))
    if cn and limit is not None and _LIMIT_API_A.search(limit) and _LIMIT_API_B.search(limit):
        parts.append(pick(L(186, 2), L(186, 3) + limit + L(186, 4)))
    elif cn and limit is not None and _LIMIT_READ.search(limit):
        parts.append(pick(L(187, 1) + limit + L(187, 2), L(187, 3) + limit + L(187, 4)))
    elif cn and limit is not None:
        parts.append(
            pick(
                L(188, 0) + limit + L(188, 1),
                L(188, 2) + limit + L(188, 3),
                L(188, 4) + limit + L(188, 5),
            )
        )
    elif cn:
        parts.append(reaction(main, True, True))
    else:
        parts.append(L(190) + reaction(main, False, True))
    parts.append(
        pick(L(191, 0), L(191, 1), L(191, 2), L(191, 3), L(191, 4))
        if cn
        else pick(L(191, 5), L(191, 6), L(191, 7), L(191, 8), L(191, 9))
    )
    return "".join(parts)


def rewrite(raw: str) -> str:
    """Rewrite one plain-text requirement into an xQc-style monologue.

    2026-12-17 起委托给自然化改写层 xqc_flavor（句池拼装、不复读原文整句、近期去重）。
    上游规则引擎（Render/Analyze/...）保留在本文件仅供参照，不再作为默认输出。
    """
    if not isinstance(raw, str):
        raise TypeError("rewrite() expects a str")
    try:
        import xqc_flavor
        output = xqc_flavor.rewrite(raw)
        if output:
            _recent.append(output)
            if len(_recent) > 6:
                _recent.pop(0)
            return output
    except Exception:
        pass
    return _legacy_rewrite(raw)


def _legacy_rewrite(raw: str) -> str:
    """旧版规则引擎（上游移植，保留作兜底）：[开场]+原文整句+模板反应+标签。"""
    global _this_round, _last_phrases
    if not isinstance(raw, str):
        raise TypeError("rewrite() expects a str")
    # Work in UTF-16 code units so len/slice/regex indices match JS exactly.
    input_text = _trim(_to_code_units(raw))
    input_text = _CONTROL_CHARS.sub(lambda _m: L(195, 1), input_text)
    mask = _PROTECTED_SPANS.sub(lambda m: "_" * len(m.group(0)), input_text)
    cn = bool(_CJK.search(mask)) or (not _LATIN.search(mask) and bool(_CJK.search(input_text)))
    cut_list = cuts(mask, cn)
    tries = 0
    while True:
        _this_round = set()
        output = render(input_text, mask, cn, cut_list)
        if output in _recent:
            tries += 1
            if tries < 12:
                continue
        break
    _last_phrases = set(_this_round)
    _recent.append(output)
    if len(_recent) > 6:
        _recent.pop(0)
    return _from_code_units(output)
