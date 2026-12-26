"""Tests for lib/xqc_engine.py（新验收契约版）。

背景
----
旧版移植自上游 test-engine.mjs / test-edge.mjs / test-scenes.mjs，断言
「输出完整保留原文（kept 子序列）」「长度 > 原文 + 70」「retry 12 次」等；
这些正是用户反馈的「原封不动重复原文、重复率高」的旧行为，已与新契约冲突，
因此全部重写为：

* 公共入口 ``rewrite(raw)``：按新契约 A/B/C 验收（不复读整句/原始子句、
  关键内容词仍在、受保护字面量保留一次、低重复、控制字符清理、异常输入安全、
  状态与 TypeError 兼容）。
* 底层纯函数（cuts/label/analyze/situation/reaction/render/escapeRegExp/
  trimChars/R/UTF-16 桥）：这些是规则引擎的零件，旧引擎保留作兜底，继续做
  单元测试；但不再用它们去要求 rewrite() 输出“上游原文复述”格式。

运行：
    python tests/test_engine.py -v
    python -m unittest discover -s tests -v

标准库 only。
"""

from __future__ import annotations

import random
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "tests"))

import xqc_engine as engine  # noqa: E402
import _quality_metrics as qm  # noqa: E402


SAMPLE = "帮我优化一下首页的加载速度，顺便调整按钮的动画，不要改动现有接口。"
SPOKEN = "语音输入的提示词读起来有点生硬，请改写得更自然。"

# rewrite() 公共行为样本（与 test_quality 一致口径；这里侧重引擎层烟雾/回归）。
CORE_INPUTS = [
    SAMPLE,
    SPOKEN,
    "保留原文（包括标点，不能丢），调用 fn(a, b)，不要提交。",
    "检查 C:\\src\\App.cs，保留“优化一下，别改掉这句话”，不要提交 Git。",
    "如果测试失败，就停止部署。只读检查，禁止写入。",
    "检查 `fn(a, b, c)` 和 https://example.com/a,b?x=12.6，最多处理 3,000 条。",
    "Please fix the animation, keep the interface intact. Do not commit.",
    "优化性能",
    "改写提示词",
]


def reset_state() -> None:
    """清空引擎模块级变化记忆（含新自然化层的近期记忆），测试隔离用。"""
    qm.reset_engine_state(engine)


class EngineTestBase(unittest.TestCase):
    SEED = 20261217

    def setUp(self) -> None:
        reset_state()
        random.seed(self.SEED)

    def tearDown(self) -> None:
        reset_state()


class RewriteContractTests(EngineTestBase):
    """公共入口 rewrite(raw) 的新契约验收（不绑定旧上游输出格式）。"""

    def test_core_inputs_nonempty_and_no_verbatim_clause(self) -> None:
        """A1：CORE_INPUTS 每条连续 20 次：返回非空 str；不含整句原文；
        不含任何 >=5 字的原始子句（按 ，,。；;！？!? 换行切分、去首尾空白与
        语气尾巴；受保护字面量所在子句除外）。

        旧断言 kept(raw, out) / len(out) > len(raw)+70 已删除：它们要求把原文
        整句织回输出，正是用户抱怨的复读来源。
        """
        for raw in CORE_INPUTS:
            protected = _protected_literals(raw)
            whole = re.sub(r"[\x00-\x1f\x7f]+", "", raw).strip()
            clauses = qm.forbidden_clauses(raw, protected=protected)
            for attempt in range(20):
                out = engine.rewrite(raw)
                ctx = f"raw={raw!r} attempt={attempt} out={out!r}"
                self.assertIsInstance(out, str, ctx)
                self.assertTrue(out.strip(), f"empty output: {ctx}")
                self.assertNotIn(whole, out, f"whole input copied: {ctx}")
                for clause in clauses:
                    self.assertNotIn(clause, out, f"raw clause {clause!r} copied: {ctx}")
                self.assertFalse(qm.has_control(out), f"control char in output: {ctx}")

    def test_core_inputs_stay_on_topic(self) -> None:
        """A2：每条样本至少保留一个关键内容词/锚点（跑题不跑偏）。"""
        anchors_by_raw = {
            SAMPLE: ["首页", "加载", "按钮", "动画", "接口", "API"],
            SPOKEN: ["语音", "提示词", "自然"],
            # 引擎从该句提炼的锚点是代码标识符 fn（输出为「fn」），属于输入的关键内容词。
            "保留原文（包括标点，不能丢），调用 fn(a, b)，不要提交。": ["原文", "标点", "fn", "提交"],
            "检查 C:\\src\\App.cs，保留“优化一下，别改掉这句话”，不要提交 Git。": ["App.cs", "优化一下", "Git"],
            "如果测试失败，就停止部署。只读检查，禁止写入。": ["测试", "部署", "只读"],
            "检查 `fn(a, b, c)` 和 https://example.com/a,b?x=12.6，最多处理 3,000 条。": ["fn(a, b, c)", "example.com", "3,000"],
            "Please fix the animation, keep the interface intact. Do not commit.": ["animation", "interface", "commit"],
            "优化性能": ["性能"],
            "改写提示词": ["提示词"],
        }
        for raw in CORE_INPUTS:
            anchors = anchors_by_raw[raw]
            for _ in range(10):
                out = engine.rewrite(raw)
                self.assertTrue(any(a.lower() in out.lower() for a in anchors), f"no anchor {anchors}: raw={raw!r} out={out!r}")

    def test_special_cases_no_verbatim_and_keeps_number(self) -> None:
        """旧 test_special_cases 改写：
        * WebSocket 60 秒：输出必须含数字 60，不得原样出现“只分析/不改代码”限制串；
        * 语音输入样本：不把“语音输入”误当成音频/音效场景（不出现 耳朵/音效）；
        * 换物样本：输出保留新值（冰镇乌龙茶 或 柚子汽水），不复读整句。
        """
        for _ in range(30):
            net = engine.rewrite("排查 WebSocket 在 60 秒后断开，只分析，不改代码。")
            self.assertIn("60", net, f"duration 60 missing: {net!r}")
            self.assertNotIn("只分析", net)
            self.assertNotIn("不改代码", net)
            speech = engine.rewrite(SPOKEN)
            self.assertNotIn("耳朵", speech, "voice input mistaken for audio")
            self.assertNotIn("音效", speech, "voice input mistaken for audio")
            # 跑题不跑偏：至少保留一个输入内容词（实测锚点为“提示词”）。
            self.assertTrue(any(k in speech for k in ("语音", "提示词", "自然")), f"off-topic: {speech!r}")
            specific = engine.rewrite("把柚子汽水换成冰镇乌龙茶")
            self.assertTrue("冰镇乌龙茶" in specific or "柚子汽水" in specific, f"missing new/old value: {specific!r}")
            self.assertNotIn("把柚子汽水换成冰镇乌龙茶", specific)

    def test_long_input_sanity(self) -> None:
        """长输入（6000 字）不抛异常、有输出、不含控制字符、不复读整段原文。

        旧断言 kept(large, out) 已删除；长输入可能含重复段落，只要求输出安全。
        """
        large = (SAMPLE * 240)[:6000]
        self.assertEqual(len(large), 6000)
        for _ in range(5):
            out = engine.rewrite(large)
            self.assertIsInstance(out, str)
            self.assertTrue(out.strip())
            self.assertFalse(qm.has_control(out))
            self.assertNotIn(large, out)

    def test_mixed_chinese_english(self) -> None:
        """中英混合输入：有输出、不复读整句、至少保留一个中/英关键内容词。"""
        mixed = "帮我 fix the 加载速度，keep the API intact，不要 commit。"
        for _ in range(10):
            out = engine.rewrite(mixed)
            self.assertIsInstance(out, str)
            self.assertTrue(out.strip())
            self.assertNotIn(mixed, out)
            # 实测该中英混合句走了英文池，但限制转述保留了“接口”（=API 的同义转述），
            # 故按“任一关键内容词/同义概念命中”断言：加载速度 / 加载 / API / api / 接口 / commit / fix。
            self.assertTrue(
                any(k in out for k in ("加载速度", "加载", "API", "api", "接口", "commit", "fix")),
                f"off-topic: {out!r}",
            )
            self.assertFalse(qm.has_control(out))

    def test_english_only(self) -> None:
        """纯英文：有输出、不复读整句/英文子句、保留关键名词至少之一、长度合理。

        旧断言 kept(en, out) / len > +70 / 禁止 CJK 已删除：
        新契约只要求英文条目不整句复读、有输出、长度合理，并保留
        animation/interface/commit 至少之一（实测引擎保留 animation）。
        """
        en = "Please fix the animation, keep the interface intact. Do not commit."
        clauses = qm.forbidden_clauses(en, min_len=5, split_period=True)
        for _ in range(10):
            out = engine.rewrite(en)
            self.assertIsInstance(out, str)
            self.assertTrue(out.strip())
            self.assertNotIn(en, out)
            for clause in clauses:
                self.assertNotIn(clause, out)
            self.assertTrue(any(k in out.lower() for k in ("animation", "interface", "commit")), f"key noun lost: {out!r}")
            self.assertGreater(len(out), len(en))
            self.assertLessEqual(len(out), max(len(en) * 8, 600))
            self.assertFalse(qm.has_control(out))

    def test_control_chars_sanitized(self) -> None:
        """控制字符（C0/DEL/C1）不得出现在输出；输出非空、不含整句原文。

        旧断言要求 kept(sanitized, out)（把清洗后的输入整串保留）已删除。
        """
        for ctrl in (
            "第一行\n第二行\t第三行\r\n结束。",
            "第一行\x00第二行\x1f第三行\x7f结束。",
            "a\x0bb\x0cc\x85d",
        ):
            for _ in range(10):
                out = engine.rewrite(ctrl)
                self.assertIsInstance(out, str)
                self.assertTrue(out.strip())
                self.assertFalse(qm.has_control(out), f"control char leaked: {out!r}")

    def test_whitespace_only_safe(self) -> None:
        """纯空白/空串：不抛异常，返回非空安全 str，不含控制字符。"""
        for raw in ("", "   ", "   \n\t  ", "\t\n\r"):
            for _ in range(5):
                out = engine.rewrite(raw)
                self.assertIsInstance(out, str)
                self.assertTrue(out.strip())
                self.assertFalse(qm.has_control(out))

    def test_pure_punctuation_safe(self) -> None:
        """纯标点：不抛异常，返回非空安全 str；不再要求输出保留输入标点（旧 kept 断言删除）。"""
        for raw in ("，。！？", "!!!!!", "？？？", "...", "（）", "((()))"):
            for _ in range(5):
                out = engine.rewrite(raw)
                self.assertIsInstance(out, str)
                self.assertTrue(out.strip())
                self.assertFalse(qm.has_control(out))

    def test_emoji_and_astral_safe(self) -> None:
        """emoji / 扩展 B 汉字 / 组合 emoji：不抛异常、返回非空 str、无控制字符。

        旧断言 kept(raw, out) 要求逐字符保留 emoji 与扩展 B，已删除；新契约只要求安全返回。
        """
        for raw in (
            "优化一下 🎉 的加载速度，别改动接口 ✨。",
            "𠀀𠀁 扩展B汉字",
            "👨‍👩‍👧‍👦 家族 emoji 测试",
            "𠀀",
        ):
            for _ in range(10):
                out = engine.rewrite(raw)
                self.assertIsInstance(out, str)
                self.assertTrue(out.strip())
                self.assertFalse(qm.has_control(out))

    def test_protected_literals_preserved_once(self) -> None:
        """A3：URL / 反引号代码 / 引号内文字 原样保留且只出现一次；整句原文不复读。"""
        cases = {
            "检查 `fn(a, b, c)` 和 https://example.com/a,b?x=12.6，最多处理 3,000 条。": [
                "`fn(a, b, c)`",
                "https://example.com/a,b?x=12.6",
            ],
            "不要提交，保留“优化一下，别改掉这句话”": ["“优化一下，别改掉这句话”"],
            "检查 `x = [1, 2, 3]`，不要改。": ["`x = [1, 2, 3]`"],
            "访问 http://127.0.0.1:8080/path 看看响应。": ["http://127.0.0.1:8080/path"],
        }
        for raw, literals in cases.items():
            for attempt in range(10):
                out = engine.rewrite(raw)
                ctx = f"raw={raw!r} attempt={attempt} out={out!r}"
                self.assertNotIn(raw, out, f"whole input copied: {ctx}")
                for lit in literals:
                    self.assertIn(lit, out, f"protected literal lost: {lit!r}: {ctx}")
                    self.assertEqual(out.count(lit), 1, f"protected literal repeated: {lit!r}: {ctx}")

    def test_thirty_calls_yield_many_variants(self) -> None:
        """B2：同一输入连续 30 次，不同输出 >= 21（重复率 <= 30%）。"""
        outs = [engine.rewrite("打开仓库后装备栏消失了，先别改代码。") for _ in range(30)]
        distinct = len(set(outs))
        self.assertGreaterEqual(distinct, 21, f"only {distinct}/30 distinct")
        for out in outs:
            self.assertNotIn("先别改代码", out)
            self.assertNotIn("打开仓库后装备栏消失了", out)

    def test_forty_calls_diverse_and_low_template_share(self) -> None:
        """B2：同一输入连续 40 次：不同输出 >= 28；非锚点固定短语占比 <= 35%；
        opener/closer 去重种类各 >= 10。
        """
        raw = "帮我写个周报，不要太长"
        anchors = ["周报"]
        outs = [engine.rewrite(raw) for _ in range(40)]
        self.assertGreaterEqual(len(set(outs)), 28)
        counts = qm.fixed_phrase_counts(outs, exclude_terms=anchors)
        if counts:
            phrase, n_with = counts.most_common(1)[0]
            self.assertLessEqual(n_with / 40, 0.35, f"fixed phrase {phrase!r} in {n_with}/40")
        openers = set()
        closers = set()
        for out in outs:
            o, c = qm.opener_closer_keys(out)
            openers.add(o)
            closers.add(c)
        self.assertGreaterEqual(len(openers), 10, f"only {len(openers)} openers")
        self.assertGreaterEqual(len(closers), 10, f"only {len(closers)} closers")

    def test_no_parentheses_added(self) -> None:
        """B1：输入无圆括号时，输出不主动增加中英文圆括号（受保护字面量内部除外）。"""
        for raw in ("帮我写个周报，不要太长", "周末去爬山吧，记得带水", "这个接口有时候很慢，帮我看下"):
            for _ in range(10):
                out = engine.rewrite(raw)
                got = qm.bracket_counts(out)
                self.assertEqual(got["（"] + got["）"], 0, f"added Chinese parens: {out!r}")
                self.assertEqual(got["("] + got[")"], 0, f"added ASCII parens: {out!r}")

    def test_no_type_error_for_non_str(self) -> None:
        """C：rewrite 对非 str 抛 TypeError。"""
        for bad in (None, 123, 1.5, [], {}, b"bytes"):
            with self.assertRaises(TypeError):
                engine.rewrite(bad)  # type: ignore[arg-type]


def _protected_literals(raw: str) -> list[str]:
    """与 test_quality 同口径的受保护字面量：URL、反引号代码、引号内文字。"""
    return [lit for lit in PROTECTED_IN_RAW.get(raw, [])]


PROTECTED_IN_RAW: dict[str, list[str]] = {
    "检查 `fn(a, b, c)` 和 https://example.com/a,b?x=12.6，最多处理 3,000 条。": [
        "`fn(a, b, c)`",
        "https://example.com/a,b?x=12.6",
    ],
    "不要提交，保留“优化一下，别改掉这句话”": ["“优化一下，别改掉这句话”"],
    "检查 `x = [1, 2, 3]`，不要改。": ["`x = [1, 2, 3]`"],
    "访问 http://127.0.0.1:8080/path 看看响应。": ["http://127.0.0.1:8080/path"],
    "检查 C:\\src\\App.cs，保留“优化一下，别改掉这句话”，不要提交 Git。": [
        "C:\\src\\App.cs",
        "“优化一下，别改掉这句话”",
    ],
}


class LegacyEngineUnitTests(EngineTestBase):
    """底层规则引擎纯函数单测（保留作兜底；不再断言 rewrite() 复述原文）。"""

    def test_cuts_chinese_and_english(self) -> None:
        """cuts：中文按停顿切句，返回切点列表；英文同样有切点。"""
        cn = engine.cuts("帮我优化一下首页的加载速度，顺便调整按钮的动画，不要改动现有接口。", True)
        self.assertIsInstance(cn, list)
        self.assertTrue(cn, "Chinese sentence should have pause cuts")
        self.assertTrue(all(isinstance(i, int) for i in cn))
        en = engine.cuts("Please fix the animation, keep the interface intact. Do not commit.", False)
        self.assertIsInstance(en, list)
        self.assertTrue(en, "English sentence should have cuts")

    def test_label_extracts_spoken_core(self) -> None:
        """label：从子句提炼口语标签（去掉“帮我/优化”等动词前缀）。"""
        self.assertEqual(engine.label("帮我优化一下首页的加载速度", None, True), "首页的加载速度")
        self.assertEqual(engine.label("Please fix the animation", None, False), "animation")
        # 纯标点/空核没有可提炼的标签，引擎给兜底标签（旧上游行为：非空兜底）。
        fallback = engine.label("：:。. ", None, True)
        self.assertIsInstance(fallback, str)
        self.assertTrue(fallback.strip())

    def test_analyze_finds_topics_and_numbers(self) -> None:
        """analyze：识别主题、数量、限制尾巴。"""
        mask = "排查 WebSocket 在 60 秒后断开，只分析，不改代码。"
        topics, end, specific = engine.analyze(mask, True)
        self.assertIsInstance(topics, list)
        self.assertTrue(topics, "should detect at least one topic")
        self.assertEqual(specific, "60 秒")
        self.assertEqual(end, "只分析")

    def test_situation_and_reaction_and_english(self) -> None:
        """situation/reaction/english：规则反应函数返回非空中文/英文点评句。"""
        sit = engine.situation("打开仓库后装备栏消失了")
        self.assertIsInstance(sit, str)
        self.assertTrue(sit)
        self.assertIsNone(engine.situation("今天天气不错"))
        mask = "排查 WebSocket 在 60 秒后断开"
        topics, _, _ = engine.analyze(mask, True)
        react = engine.reaction(topics[0], True, True)
        self.assertIsInstance(react, str)
        self.assertTrue(react)
        en = engine.english(topics[0], True)
        self.assertIsInstance(en, str)
        self.assertTrue(en)

    def test_render_returns_nonempty_text(self) -> None:
        """render：给定输入/mask/cuts 返回非空字符串（兜底渲染器仍可用）。"""
        mask = "排查 WebSocket 在 60 秒后断开，只分析，不改代码。"
        out = engine.render(mask, mask, True, engine.cuts(mask, True))
        self.assertIsInstance(out, str)
        self.assertTrue(out.strip())

    def test_escape_regexp_and_trim_chars(self) -> None:
        """escapeRegExp / trimChars 基础行为。"""
        self.assertEqual(engine.escapeRegExp("a.b*c"), r"a\.b\*c")
        self.assertEqual(engine.escapeRegExp("60 秒"), "60 秒")
        self.assertEqual(engine.trimChars("  ：:。.测试。. ：", " ：:。."), "测试")
        self.assertEqual(engine.trimChars("abc", "abc"), "")

    def test_utf16_bridge_roundtrip(self) -> None:
        """_to_code_units/_from_code_units：emoji 代理对往返一致。"""
        for text in ("plain", "中文", "🎉a", "𠀀𠀁"):
            units = engine._to_code_units(text)
            self.assertIsInstance(units, str)
            self.assertEqual(engine._from_code_units(units), text)

    def test_ascii_word_boundaries_and_case_folding(self) -> None:
        """旧 RegexBridge 单测保留：引擎 R()/正则常量仍是 ASCII 语义。"""
        api = engine._LIMIT_API_B
        self.assertTrue(api.search("API"))
        self.assertTrue(api.search("api"))
        self.assertFalse(api.search("İ"))  # JS non-unicode ignoreCase does not fold U+0130 to i
        self.assertFalse(api.search("ı"))
        self.assertIsNotNone(engine._VERB.search("帮我优化性能"))
        self.assertEqual(engine._VERB.search("帮我优化性能").group(0), "帮我优化")
        self.assertIsNone(engine._VERB.search("帮助"))
        self.assertIsNone(engine._VERB.search("é"))  # \w is ASCII, é is not a word char
        self.assertTrue(engine.R(r"\bif\b", "i").search("中if中"))

    def test_js_whitespace_and_end_anchor(self) -> None:
        """旧 RegexBridge 单测保留：JS \\s 与 $ 的语义。"""
        self.assertIsNotNone(engine._JS_SPACE_RE.search("\u3000"))
        self.assertIsNotNone(engine._JS_SPACE_RE.search("\u00a0"))
        self.assertIsNotNone(engine._JS_SPACE_RE.search("\ufeff"))
        self.assertIsNone(engine._JS_SPACE_RE.search("\u200b"))
        self.assertIsNotNone(engine._CHANGE.search("把A改成B"))
        self.assertIsNone(engine._CHANGE.search("把A改成B\n"))
        self.assertIsNone(engine.R("a.b").search("a\nb"))
        self.assertIsNone(engine.R("a.b").search("a\rb"))
        self.assertIsNone(engine.R("a.b").search("a\u2028b"))
        self.assertIsNotNone(engine.R("a.b").search("a中b"))

    def test_escape_regexp_matches_js(self) -> None:
        """旧 escapeRegExp 全字符单测保留。"""
        self.assertEqual(
            engine.escapeRegExp(".*+?^${}()|[]\\"),
            r"\.\*\+\?\^\$\{\}\(\)\|\[\]\\",
        )
        self.assertEqual(engine.escapeRegExp("3,000"), "3,000")
        self.assertEqual(engine.escapeRegExp("12.6"), r"12\.6")


class StateAndMockTests(EngineTestBase):
    """C：状态兼容与 mock random 隔离。"""

    def test_module_state_exists_and_cleared(self) -> None:
        """C：_recent、_last_phrases、_this_round 仍存在且是可变集合/列表；
        setUp/tearDown 能清空它们；rewrite 后 _recent 会记录最近输出（最多 6 条）。
        """
        for name in ("_recent", "_last_phrases", "_this_round"):
            self.assertTrue(hasattr(engine, name), name)
        self.assertIsInstance(engine._recent, list)
        self.assertIsInstance(engine._last_phrases, (set, list))
        self.assertIsInstance(engine._this_round, (set, list))
        self.assertEqual(len(engine._recent), 0)
        outputs = [engine.rewrite(SAMPLE) for _ in range(10)]
        self.assertEqual(engine._recent, outputs[-6:])
        self.assertLessEqual(len(engine._recent), 6)
        reset_state()
        self.assertEqual(len(engine._recent), 0)

    def test_mock_random_is_isolated(self) -> None:
        """C：mock.patch 固定 random 后 rewrite 仍返回合法输出；退出后 random 恢复。"""
        original_choice = random.choice
        with mock.patch.object(random, "choice", side_effect=lambda seq: seq[0]), \
             mock.patch.object(random, "random", return_value=0.0):
            for _ in range(5):
                out = engine.rewrite(SAMPLE)
                self.assertIsInstance(out, str)
                self.assertTrue(out.strip())
                self.assertFalse(qm.has_control(out))
        self.assertIs(random.choice, original_choice)
        self.assertEqual(random.choice(["x"]), "x")
        # 后续测试可继续正常改写
        self.assertTrue(engine.rewrite(SAMPLE).strip())

    def test_mock_random_with_legacy_engine_does_not_break(self) -> None:
        """C：mock random 对底层 _legacy_rewrite 也不破坏（固定随机下仍有输出）。"""
        with mock.patch.object(random, "random", return_value=0.0):
            out = engine._legacy_rewrite(SAMPLE)
            self.assertIsInstance(out, str)
            self.assertTrue(out.strip())


if __name__ == "__main__":
    unittest.main(verbosity=2)
