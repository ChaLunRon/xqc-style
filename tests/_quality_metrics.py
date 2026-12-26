"""xqc-style 改写质量验收的客观指标（仅测试使用，不参与运行时）。

设计原则
--------
* 纯函数、无第三方依赖、无全局状态：同一输入永远得到同一结果。
* “归一化”只抹平大小写、空白、标点差异，不改变文字顺序；避免把标点微调当成新输出。
* 受保护字面量（URL、反引号代码、引号内文字）按契约必须原样保留，因此做
  “不复读原文”检查时先把它们替换成私用区哨兵：字面量内部片段不能同时被要求
  “不得原样出现”。字面量本身另有“原样出现且只出现一次”的独立断言。
* 数字、受保护字面量里的片段不算“固定模板短语”：它们本来就该每次出现。
"""
from __future__ import annotations

import re
import sys
import unicodedata
from collections import Counter

SENTINEL_OPEN = "\ue000"
SENTINEL_CLOSE = "\ue001"
_DIGIT_COMMA = "\ue100"
_ANCHOR_MASK = "\ue010"
_KEEP_EXTRA = frozenset((SENTINEL_OPEN, SENTINEL_CLOSE, _ANCHOR_MASK))

# 句末标点：与验收契约一致（。！？!?.\n）。
_SENT_END_RE = re.compile(r"[。！？!?.\n]+")
# 子句分隔符：与验收契约一致（，,。；;！？!? 换行）。
_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！？!?\r\n]+")
# 句尾语气词（只用于生成“去掉语气尾巴”的更严格禁止变体）。
_TAIL_PARTICLE_RE = re.compile(
    r"(?:吧|啊|呀|哦|噢|喔|哈|呐|嘛|啦|咯|喽|呗|吗|呢|了|的|么|哇|哟|呦|哒|噻|咧|嘞|罢)+$"
)
# 千分位逗号（3,000）不是子句分隔符：切分前临时保护，切完还原。
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")


# --------------------------------------------------------------------------- 基础


def has_control(text: str) -> bool:
    """是否含 Unicode 控制字符（Cc：C0、DEL、C1）。

    契约要求“输出不得含控制字符”；用 unicodedata 分类而不是只查 \\x00-\\x1f，
    因为 DEL(0x7f) 与 C1(0x80-0x9f) 同样属于控制字符。
    """
    return any(unicodedata.category(ch) == "Cc" for ch in text)


def mask_literals(text: str, protected=()) -> str:
    """把受保护字面量替换成带编号的私用区哨兵（仅用于比较的副本）。"""
    masked = text
    for i, lit in enumerate(protected):
        if lit:
            masked = masked.replace(lit, f"{SENTINEL_OPEN}{i}{SENTINEL_CLOSE}")
    return masked


def normalize(text: str) -> str:
    """小写化，非字母数字变空格并压缩；私用区哨兵原样保留。

    保留词间空格：英文短句（bro / lock in）在整段里用词边界判断是否重复时，
    不会把 brother 里的 bro 误当成重复口语；中文没有空格，行为等同连写。
    """
    chars: list[str] = []
    for ch in text.lower():
        if ch.isalnum() or ch in _KEEP_EXTRA:
            chars.append(ch)
        else:
            chars.append(" ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def compact(text: str) -> str:
    """归一化后再去掉所有空格：用于“连续子串/固定短语”统计。"""
    return normalize(text).replace(" ", "")


def _mask_anchors(text: str, exclude_terms=()) -> str:
    """把锚点词从归一化文本里整体替换成掩码字符。

    锚点本来就该每次出现（契约 A2），不是“固定模板短语”；而且必须整体替换，
    否则与锚点部分重叠的 n-gram（如 websocket 的尾窗 "ebsock"）会被误统计成
    高频固定短语。
    """
    masked = text
    for term in sorted({compact(t) for t in exclude_terms if compact(t)}, key=len, reverse=True):
        masked = masked.replace(term, _ANCHOR_MASK)
    return masked


def reset_engine_state(engine_module) -> None:
    """清空引擎模块级变化记忆（测试隔离用）。

    契约点名的三个状态必须存在且可变；若最终引擎另挂了自然化层的近期记忆，
    也通过其 reset_memory() 复位，保证每个测试从同一初始状态出发、可重复。
    """
    for name in ("_recent", "_last_phrases", "_this_round"):
        state = getattr(engine_module, name, None)
        if state is not None and hasattr(state, "clear"):
            state.clear()
    own_reset = getattr(engine_module, "reset_memory", None)
    if callable(own_reset):
        own_reset()
    flavor = sys.modules.get("xqc_flavor")
    if flavor is not None:
        reset = getattr(flavor, "reset_memory", None)
        if callable(reset):
            reset()


# --------------------------------------------------------------------------- 复读检测


def forbidden_clauses(raw: str, protected=(), min_len: int = 5, split_period: bool = False) -> list[str]:
    """输入里不得在输出中原样出现的原始子句。

    契约：按 ，,。；;！？!? 换行切分，去首尾空白和语气尾巴后长度 >= min_len 的
    子句都不得原样出现。规则细节：
    * 先屏蔽受保护字面量；与受保护字面量重叠的子句整条豁免（字面量本身必须原样
      保留，不能同时又要求它内部片段消失）。字面量之外的子句照常检查。
    * 千分位逗号（3,000）属于数字而非子句分隔，切分时保护，切完还原。
    * split_period=True 供英文使用：英文句点也是句末。
    """
    masked = mask_literals(raw, protected)
    masked = _THOUSANDS_RE.sub(_DIGIT_COMMA, masked)
    pattern = r"[，,。；;！？!?.\r\n]+" if split_period else _CLAUSE_SPLIT_RE
    result: list[str] = []
    for part in re.split(pattern, masked):
        part = part.replace(_DIGIT_COMMA, ",").strip()
        if not part or SENTINEL_OPEN in part or SENTINEL_CLOSE in part:
            continue
        if len(part) >= min_len and part not in result:
            result.append(part)
        trimmed = part
        while True:
            nxt = _TAIL_PARTICLE_RE.sub("", trimmed).strip()
            if nxt == trimmed:
                break
            trimmed = nxt
        if len(trimmed) >= min_len and trimmed not in result:
            result.append(trimmed)
    return result


def split_sentence_keys(text: str, protected=()) -> list[str]:
    """按句末标点（。！？!?.\n）切分，返回非空分句的归一化键。"""
    masked = mask_literals(text, protected)
    keys: list[str] = []
    for part in _SENT_END_RE.split(masked):
        key = normalize(part)
        if key:
            keys.append(key)
    return keys


def opener_closer_keys(out: str, protected=()) -> tuple[str, str]:
    """第一条分句（opener）与最后一条分句（closer）的归一化键。"""
    keys = split_sentence_keys(out, protected)
    if not keys:
        return "", ""
    return keys[0], keys[-1]


def _occurrences(haystack: str, needle: str) -> int:
    """needle 在 haystack 中的出现次数；英文/数字边界用 ASCII 词边界。"""
    if not needle:
        return 0
    prefix = r"(?<![a-z0-9])" if needle[0].isascii() and needle[0].isalnum() else ""
    suffix = r"(?![a-z0-9])" if needle[-1].isascii() and needle[-1].isalnum() else ""
    return len(re.findall(prefix + re.escape(needle) + suffix, haystack))


def intra_output_issues(out: str, protected=()) -> dict:
    """单条输出内的重复问题（B1）。

    返回：
    * keys：切分后的归一化非空分句列表；
    * duplicate_keys：在切分结果里出现 >=2 次的归一化分句（含不相邻的重复）；
    * adjacent：相邻完全相同的归一化分句；
    * repeated_in_whole：某条“完整口语分句”（归一化连写长度 >=5）在整段归一化
      文本里出现 >=2 次——即整段里同一句口语又出现了一遍（可能是作为另一句的
      子串）。

    为什么 repeated_in_whole 的门槛是 5 字而不是 3 字：
    * 契约要求的是“不得整段出现两次同一句口语”，检查对象应是完整的一句，而不是
      指代词。引擎为了不复读锚点，后文会刻意用 anaphor 回指（这东西/那家伙/
      这一块/这玩意/这事儿…），这些 2~3 字短指代既可能出现在长句内部，也可能
      单独构成一个短问句（如“这东西？我瞄一眼就知道今天这局不简单。”）；把
      3 字指代当“整句口语”会把它和正常的回指用法混为一谈，判定不稳定。
    * 5 字以上的归一化分句才具备“一句口语”的完整长度；重复它才是真正的复读。
      短指代残留另有观察记录（见测试报告），不在 B1 硬断言里误伤。
    """
    keys = split_sentence_keys(out, protected)
    counts = Counter(keys)
    duplicate_keys = sorted(k for k, c in counts.items() if c > 1)
    adjacent = [keys[i] for i in range(1, len(keys)) if keys[i] == keys[i - 1]]
    whole = normalize(mask_literals(out, protected))
    repeated_in_whole: list[str] = []
    for key in counts:
        if len(key.replace(" ", "")) >= 5 and _occurrences(whole, key) >= 2:
            repeated_in_whole.append(key)
    return {
        "keys": keys,
        "duplicate_keys": duplicate_keys,
        "adjacent": adjacent,
        "repeated_in_whole": repeated_in_whole,
    }


def _is_template_gram(gram: str, exclude_compact) -> bool:
    """含锚点/数字/受保护字面量哨兵的片段不算“固定模板短语”。"""
    if not gram:
        return True
    if any(ch.isdigit() for ch in gram):
        return True
    # 私用区哨兵（受保护字面量 / 锚点掩码）出现在窗口里都说明该窗口不是纯模板文本。
    if any(0xE000 <= ord(ch) <= 0xF8FF for ch in gram):
        return True
    return False


def repeated_ngram_kinds(out: str, exclude_terms=(), n: int = 6, protected=()) -> set[str]:
    """单条输出内出现 >=2 次的非锚点 n 字短语（归一化连写文本上的 n-gram）。

    若某个 >=n 字的短语重复出现，其每个 n 字窗口都会重复；所以检查重复 n-gram
    是“重复短语”的必要且充分信号（对固定 n 而言）。数字/锚点/受保护字面量豁免。
    """
    text = _mask_anchors(compact(mask_literals(out, protected)), exclude_terms)
    counts = Counter(
        text[i : i + n]
        for i in range(len(text) - n + 1)
        if not _is_template_gram(text[i : i + n], ())
    )
    return {gram for gram, count in counts.items() if count >= 2}


def fixed_phrase_counts(outputs, exclude_terms=(), min_len: int = 6, max_len: int = 16, protected=()) -> Counter:
    """跨输出统计：每个长度 min_len..max_len 的非锚点连续片段出现在多少条输出里。

    归一化连写文本上的连续子串；含锚点词、数字、受保护字面量哨兵的片段不算。
    返回 Counter：短语 -> 包含它的输出条数（同一输出里重复只计一次）。
    """
    counts: Counter = Counter()
    for out in outputs:
        text = _mask_anchors(compact(mask_literals(out, protected)), exclude_terms)
        seen: set[str] = set()
        limit = min(max_len, len(text))
        for length in range(min_len, limit + 1):
            for i in range(len(text) - length + 1):
                gram = text[i : i + length]
                if gram in seen or _is_template_gram(gram, ()):
                    continue
                seen.add(gram)
        counts.update(seen)
    return counts


def shared_substring_stats(outputs, labels=None, length: int = 12, protected=()) -> dict:
    """任意两条输出是否共享长度 >= length 的连续子串（归一化连写文本）。

    两条输出共享 >=length 连续子串 <=> 它们的 length-gram 集合有交集。
    labels 给出每条输出对应的输入编号；cross_* 只统计不同输入之间的输出对。
    """
    grams: list[set[str]] = []
    for out in outputs:
        text = compact(mask_literals(out, protected))
        grams.append({text[i : i + length] for i in range(len(text) - length + 1)})
    n = len(outputs)
    total = shared = cross_total = cross_shared = 0
    for i in range(n):
        for j in range(i + 1, n):
            total += 1
            hit = bool(grams[i] & grams[j])
            if hit:
                shared += 1
            if labels is not None and labels[i] != labels[j]:
                cross_total += 1
                if hit:
                    cross_shared += 1
    return {
        "pairs": total,
        "shared_pairs": shared,
        "ratio": (shared / total) if total else 0.0,
        "cross_pairs": cross_total,
        "cross_shared": cross_shared,
        "cross_ratio": (cross_shared / cross_total) if cross_total else 0.0,
    }


def bracket_counts(text: str) -> dict[str, int]:
    """中英文圆括号计数（用于“不主动增加成对括号”的断言）。"""
    return {mark: text.count(mark) for mark in ("（", "）", "(", ")")}
