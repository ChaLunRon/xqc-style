"""xqc-style · 自然化改写层（flavor layer）

旧引擎（xqc_engine，上游 xQcify 规则移植）的输出结构是
    [开场句] + 「原文整句」 + [三选一的固定反应模板] + [结尾标签]，
所以每次都会把用户原文原样念一遍，而且同一句模板会反复出现。

本模块叠在其上（对外仍走 xqc_engine.rewrite(str)）：
  1. 不再输出原文整句，也不整段套固定反应模板；
  2. 从输入提炼短锚点（关键词短语，≤ 8 个汉字 / 18 个拉丁字符）：第一次在句子里出现时
     加引号点一下，之后都用指代词（它/这个/这一块…）指代，原文不会原封不动重现；
  3. 每条输出由口语句池随机拼装：开场钩子 → 2~4 条互相独立的点评 beat（可穿插 burst/hype/反问，
     中间可插短连接词）→ 收尾 punchline。没有写死的整段模板，同一条池子模板一轮只抽一次；
  4. 近期去重：记住最近用过的开头、结尾、句池条目；下一条优先避开，且整段不与最近输出雷同；
  5. 限制句（不要改接口/只分析/别提交…）用同义转述，不原样引用；数字自然提一次；
     URL/代码/引号内文字等受保护字面量原样保留一次；
  6. 纯英文走英文池；中文/中英混合以中文池为主，夹少量英文黑话。

词库：lib/corpus/xqcflavor.json（约定见 lib/corpus/FLAVOR_SCHEMA.md）。
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path

_CORPUS_DIR = Path(__file__).resolve().parent / "corpus"
FLAVOR_FILE = _CORPUS_DIR / "xqcflavor.json"

# ---------------------------------------------------------------- 近期记忆
_recent_outputs: list[str] = []      # 最近输出整段
_recent_openers: list[str] = []      # 最近用过的开场
_recent_closers: list[str] = []      # 最近用过的 punchline
_recent_beats: list[str] = []        # 最近用过的句池模板条目
_recent_frames: list[str] = []       # 最近用过的句式骨架（挖掉槽位后的模板）
_recent_extras: list[str] = []       # 最近用过的限制/数字补充句（轮换用）


def reset_memory() -> None:
    for seq in (_recent_outputs, _recent_openers, _recent_closers, _recent_beats, _recent_frames, _recent_extras):
        seq.clear()


def _remember(seq: list[str], item: str, cap: int) -> None:
    if not item:
        return
    try:
        seq.remove(item)
    except ValueError:
        pass
    seq.append(item)
    while len(seq) > cap:
        seq.pop(0)


# ---------------------------------------------------------------- 词库
_BUILTIN_FALLBACK = {
    "schema": 1,
    "vocatives": ["bro", "chat", "兄弟"],
    "openers": ["Bro。", "Okay, look。", "HOLD ON。", "不是，听我说。", "等会儿。"],
    "bursts": ["WAIT。", "不是吧。", "离谱。"],
    "transitions": ["然后——", "还有，", "再看，"],
    "anaphors": ["这个", "它", "这块"],
    "observations": [
        "我这会儿盯着{a}看，越看越觉得哪里不对劲，bro。",
        "先别管别的，就把{a}摆桌面上——这玩意儿到底谁设计的？",
        "等一下，把{a}放慢半拍再想一遍——我脑子刚才直接打了个结。",
        "你把这个{a}给我掰开揉碎了说，别一句话糊弄过去啊。",
        "别人家的同款看着像样板间，{a}这边像刚搬完家还没来得及拆箱。",
    ],
    "hype": ["我服了。", "绝了。", "太离谱了。"],
    "questions": ["所以{ref}到底是怎么回事？", "等一下，{ref}这是谁拍板的？"],
    "closers": ["就这意思。", "不说了，离谱。", "Lock in。", "我话放这儿了。"],
    "topicBeats": {},
}


def load_flavor(refresh: bool = False) -> dict:
    """懒加载 lib/corpus/xqcflavor.json；缺失或损坏时退回内置的最小词库。"""
    global _FLAVOR
    if _FLAVOR is not None and not refresh:
        return _FLAVOR
    try:
        data = json.loads(FLAVOR_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("observations"):
            _FLAVOR = data
            return _FLAVOR
    except Exception:
        pass
    _FLAVOR = _BUILTIN_FALLBACK
    return _FLAVOR


_FLAVOR: dict | None = None
_SLOT_RE = re.compile(r"\{(a|ref|v)\}")
_CJK_ONLY = re.compile(r"[\u3400-\u9fff]")
_END_PUNCT_CHARS = ".!?。！？…,"


def _has_cjk(s: str) -> bool:
    return bool(_CJK_ONLY.search(s))


# ---------------------------------------------------------------- 输入解析
_PROTECTED_RE = re.compile(
    r"`[^`]*`|“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|\"(?:\\.|[^\"\\])*\"|'[^'\n]*'|"
    r"https?://[^\s，。！？；]+|(?:[a-zA-Z]:\\|\.{0,2}/|\\\\)[^\s，。！？；]+|\d+(?:[.,]\d+)+"
)
_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！？!?\n\r]+")
_LEAD_POLITE_RE = re.compile(
    r"^(?:麻烦帮我|麻烦你|麻烦|我想请你|我想让你|想请你|想让你|能不能帮我|能不能|可不可以|可以帮我|可以|请你|请|帮我|帮忙|给我|我想要|我想|我要|我需要|先)\s*"
)
_LEAD_VERB_RE = re.compile(
    r"^(?:写个|写一份|写一篇|写|做一个|做个|干个|来一个|来个|改一下|改了|看一下|看看|看下|查一下|查下|查一查|检查一下|检查|"
    r"优化一下|优化|修复一下|修复|修一下|修|调整一下|调整|分析一下|分析|整理一下|整理|设计|开发|实现|添加|增加|解决|处理|"
    r"总结一下|总结|翻译一下|翻译|润色|生成|制作|创建|把|将)\s*"
)
_TAIL_PARTICLE_RE = re.compile(r"(?:吧|啊|呀|哦|噢|喔|哈|呐|嘛|啦|咯|呗|吗|呢|了|的|一下|一点|一些|点|下)+$")
_LIMIT_WORDS = re.compile(
    r"(?:不要|别|不准|不许|不得|禁止|勿|请勿|无需|不用|不能|不可以|先别|暂时别|千万别|绝对不|务必不|保留|保持|只读|只看|只分析|只给|仅限|只允许|只能|"
    r"不提交|别提交|不改|不动|不碰|不写|不做|不删|不丢|不能丢|do not|don't|never|without|keep|only|no\s+changes?)",
    re.I,
)
_DIGIT_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:ms|毫秒|秒钟?|秒|分钟|小时|帧|fps|%|天|次|个|条|MB|GB|万|千)?", re.I)
_FILLER_RE = re.compile(
    r"(?:帮我|帮我一下|请|麻烦|给我|我想|我要|能不能|可以|一下|一点|一些|这个|那个|这里|那里|吧|啊|呀|哦|噢|喔|哈|呐|嘛|啦|咯|呗|吗|呢|了|的|得|地|很|太|有点|比较|那么|这么|就|都|也|还|再|先|把|将|被|让|给|对|向|跟|和|与|及|或|或者|以及|还有|然后|但是|不过|因为|所以|如果|要是|虽然|只是|就是|还是|真是|好|好吧|行|行吧|嗯|呃|唉|哎)"
)
_KEYWORD_HINTS = [
    "周报", "月报", "日报", "总结", "报告", "文档", "邮件", "翻译", "文案", "简历", "论文", "笔记",
    "接口", "首页", "按钮", "动画", "布局", "页面", "字体", "样式", "颜色", "图标", "弹窗", "表单", "验证码", "登录",
    "加载速度", "速度", "性能", "延迟", "卡顿", "内存", "缓存", "日志", "构建", "部署", "测试", "脚本",
    "背包", "存档", "装备栏", "血量", "角色", "关卡", "怪物", "技能", "副本", "菜单", "仓库", "搜索框", "搜索",
    "爬山", "带水", "喝水", "吃饭", "聚餐", "天气", "下雨", "旅游", "电影", "咖啡", "奶茶", "周末", "生日",
    "数据库", "服务器", "前端", "后端", "函数", "变量", "报错", "异常", "提示词", "代码", "文字", "语音",
    "行程", "景点", "预算", "攻略", "路线", "方案", "计划", "需求", "项目", "功能", "产品", "活动", "会议",
    "通知", "安排", "报价", "合同", "账号", "密码", "配置", "设置", "数据", "图表", "报表", "表格", "素材",
    "图片", "视频", "音频", "音乐", "配色", "风格", "标题", "名字", "面试", "报价", "需求", "痛点",
]
_TOPIC_PATTERNS = {
    "code": r"接口|api|代码|程序|函数|bug|报错|异常|测试|部署|仓库|git|提交|重构|脚本|编译|前端|后端|数据库|sql|请求|服务|websocket|变量|服务端|commit|code|function|error",
    "speed": r"慢|卡|加载|性能|延迟|速度|打开慢|首屏|启动|fps|掉帧|帧率|latency|slow|performance",
    "ui": r"界面|按钮|动画|布局|字体|样式|颜色|页面|首页|弹窗|图标|设计|layout|animation|button|style",
    "chat": r"吃饭|周末|出门|天气|睡觉|约|旅游|爬山|带水|散步|逛街|电影|咖啡|奶茶|聚餐|今晚|明天|生日|朋友|回家|下雨|衣服|行程|景点|预算|攻略|路线|旅行|酒店|机票",
    "writing": r"周报|月报|日报|报告|文档|总结|翻译|邮件|文案|写|稿|ppt|简历|论文|笔记|readme|report|summary|translation",
    "game": r"游戏|存档|血量|背包|角色|关卡|装备|怪物|技能|副本|开黑|上分|掉帧|boss|game|save",
}


class ParsedInput:
    __slots__ = ("original", "clean", "anchor", "limits", "literals", "number", "topics", "is_cn", "is_english")

    def __init__(self):
        self.original = ""
        self.clean = ""
        self.anchor = ""
        self.limits: list[str] = []
        self.literals: list[str] = []
        self.number: str | None = None
        self.topics: list[str] = []
        self.is_cn = True
        self.is_english = False


def _norm_core(s: str) -> str:
    """去掉空白/标点/引号后的比较核。"""
    return re.sub(r"[\s，,。.!！?？…;；:：—\-\"'“”‘’「」『』()（）\[\]【】]", "", s)


def _strip_particles_cn(s: str) -> str:
    cur = s
    for _ in range(6):
        prev = cur
        cur = _LEAD_POLITE_RE.sub("", cur).strip()
        cur = _LEAD_VERB_RE.sub("", cur).strip()
        cur = cur.strip(" ，,。.！!？?；;、：:\"'“”‘’「」『』《》（）()")
        if cur == prev:
            break
    cur = _TAIL_PARTICLE_RE.sub("", cur)
    return cur.strip(" ，,。.！!？?；;、：:")


def _strip_particles_en(s: str) -> str:
    t = s.strip()
    t = re.sub(r"^(?:please|can you|could you|would you|i want you to|i need you to|help me)\s+", "", t, flags=re.I)
    t = re.sub(r"^(?:fix|check|review|make|improve|optimize|write|create|add|update)\s+", "", t, flags=re.I)
    t = re.sub(r"^(?:the|a|an|my|this|that|some|our|your)\s+", "", t, flags=re.I)
    t = re.sub(r"\s+(?:please|right now|asap|for me)$", "", t, flags=re.I)
    return t.strip(" .,!?;:")


def _shorten(text: str, cn: bool) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    if cn:
        if len(text) > 8:
            text = text[:8].rstrip("「」『』“”‘’\"'()（）[]【】《》 ")
        return text
    if len(text) > 18:
        out: list[str] = []
        for w in text.split():
            if len(" ".join(out + [w])) > 18:
                break
            out.append(w)
        text = " ".join(out) or text[:18]
    return text


def _strip_limit_lead(s: str) -> str:
    """去掉句首的限制动词（不要/别/只/仅/保留/保持…），留下被约束的对象（如「接口」「代码」）。"""
    t = s.strip()
    for _ in range(4):
        nt = re.sub(r"^(?:请勿|不要|不准|不许|不得|禁止|勿|无需|不用|不能|不可以|先别|暂时别|千万别|别|不改|不动|不碰|不写|不做|只读|只看|只分析|只给|仅限|只允许|只|仅|保留|保持|原样|先别改|别改|不要改|keep|only|do not|don't|never|without|no\s+)\s*", "", t, flags=re.I).strip()
        nt = _LEAD_VERB_RE.sub("", nt).strip()
        nt = nt.strip(" ，,。.！!？?；;、：:")
        if nt == t:
            break
        t = nt
    # 常见动词短语：改接口→接口；提交/commit 等无对象
    t = re.sub(r"^(?:改|改动|动|碰|删除|删|改掉|修改|提交|推送|commit|push)\s*", "", t, flags=re.I).strip()
    t = re.sub(r"(?:代码|源码)\s*$", "", t).strip(" ，,。.！!？?；;、：:")
    if t in ("", "代码", "任何东西", "任何", "东西", "任何代码", "一行"):
        return ""
    return t


def _keyword_anchor_cn(text: str) -> str:
    t = text.strip()
    if not t:
        return ""
    # 把 A 换成 B / 把 A 改成 B → 锚点取 B
    m = re.search(r"(?:换成|改成|改为|变成|替换成|调成|换成)\s*(.{2,10})$", t)
    if m:
        return _shorten(m.group(1), True)
    # 中文关键词表命中的词优先（中英混合句里中文名词更像主题，如「帮我 fix the 加载速度」→ 加载速度）
    hits = [w for w in _KEYWORD_HINTS if w in t]
    if hits:
        return max(hits, key=lambda w: (len(w), t.find(w)))
    # 拉丁专名（WebSocket/API/URL/git…）
    m = re.search(r"[A-Za-z][A-Za-z0-9_.+#-]{1,}", t)
    if m and len(m.group(0)) >= 2:
        return m.group(0)
    cleaned = re.sub(r"\s+", " ", _FILLER_RE.sub(" ", t)).strip()
    parts = [x for x in cleaned.split(" ") if len(x) >= 2 and _has_cjk(x)]
    if parts:
        return _shorten(max(parts, key=len), True)
    return _shorten(_strip_particles_cn(t) or t, True)


def parse_input(raw: str) -> ParsedInput:
    p = ParsedInput()
    p.original = raw
    clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+", " ", raw)
    clean = clean.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n").strip()
    p.clean = clean
    p.literals = []
    for m in _PROTECTED_RE.finditer(clean):
        lit = m.group(0)
        if lit not in p.literals:
            p.literals.append(lit)
    cjk_n = len(_CJK_ONLY.findall(clean))
    lat_n = len(re.findall(r"[A-Za-z]", clean))
    # 只要有中文就按中文场处理（中英混合句也用中文池为主、夹少量英文黑话），否则纯英文走英文池。
    p.is_cn = cjk_n > 0
    p.is_english = cjk_n == 0 and lat_n > 0
    masked = _PROTECTED_RE.sub(lambda mm: " " * len(mm.group(0)), clean)
    nm = _DIGIT_RE.search(masked)
    if nm:
        p.number = nm.group(0).strip()
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(masked) if c.strip()]
    non_limit: list[str] = []
    for c in clauses:
        if _LIMIT_WORDS.search(c) and len(c) <= 32:
            if c not in p.limits:
                p.limits.append(c)
        elif len(c) > 1 and not re.fullmatch(r"[\d\s.,，、]+", c):
            non_limit.append(c)
    if p.is_cn:
        main_clause = non_limit[0] if non_limit else ""
        anchor = ""
        if main_clause:
            anchor = _keyword_anchor_cn(main_clause) or _shorten(clean, True)
        else:
            # 整句都是约束/限制（如「不要提交」「只分析不改代码」）：锚点不要取限制从句本身。
            # 优先用受保护引号里的内容（那是用户真正想保留的东西），否则取限制句里剩下的对象词。
            inner = ""
            if p.literals:
                inner = re.sub(r"^[`“”\"「」『』']+|[`“”\"「」『』']+$", "", p.literals[0]).strip()
                inner = re.sub(r"[，,。；;！？!?]+", " ", inner).strip()
            if inner:
                anchor = _keyword_anchor_cn(inner)
                if not anchor or _LIMIT_WORDS.match(anchor) or anchor in ("保留", "保持", "原样", "别改", "不要改", "别动"):
                    m_inner = re.search(r"[\u4e00-\u9fff]{2,4}", inner)
                    anchor = m_inner.group(0) if m_inner else _shorten(inner, True)
            if not anchor:
                anchor = _shorten(_strip_limit_lead(masked), True)
        # 锚点不得原样包含任何限制从句，也不能由限制动词开头
        def anchor_ok(a: str) -> bool:
            if not a:
                return False
            if _LIMIT_WORDS.match(a):
                return False
            ac = _norm_core(a)
            for lim in p.limits:
                lc = _norm_core(lim)
                if lc and lc in ac:
                    return False
            # 锚点若本身包含限制词（如“别改掉这句话”），也不用
            if any(w in a for w in ("别改", "不要改", "不改", "别动", "不要动", "不要提交", "别提交", "只分析", "只读")):
                return False
            return True
        if not anchor_ok(anchor):
            fallback = _keyword_anchor_cn(_strip_limit_lead(masked))
            anchor = fallback if anchor_ok(fallback) else "这档子事"
        p.anchor = anchor
    elif p.is_english:
        main_clause = non_limit[0] if non_limit else ""
        if not main_clause:
            main_clause = _strip_limit_lead(masked)
        p.anchor = _shorten(_strip_particles_en(main_clause or clean), False)
    low = clean.lower()
    p.topics = [key for key, pat in _TOPIC_PATTERNS.items() if re.search(pat, low)]
    return p


# ---------------------------------------------------------------- 池子整理
def _is_cjk(s: str) -> bool:
    return bool(_CJK_ONLY.search(s))


def _frame(template: str) -> str:
    return re.sub(r"\s+", " ", _SLOT_RE.sub("§", template)).strip()


def _clean_pools(fl: dict, p: ParsedInput) -> dict:
    def get(k: str) -> list[str]:
        v = fl.get(k)
        return [x.strip() for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []

    pools = {k: get(k) for k in ("openers", "bursts", "transitions", "observations", "hype", "questions", "closers")}
    pools["anaphors"] = get("anaphors")
    pools["vocatives"] = get("vocatives")
    topic = pools["topics"] = []
    tb = fl.get("topicBeats") or {}

    def split(arr: list[str]):
        return [x for x in arr if _is_cjk(x)], [x for x in arr if not _is_cjk(x)]

    if p.is_cn:
        # 主句池只留中文；开场/短爆发/高能允许夹少量很短的英文黑话
        for k in ("transitions", "observations", "questions", "closers"):
            cn, _en = split(pools[k])
            if len(cn) >= 6:
                pools[k] = cn
        for k in ("openers", "bursts", "hype"):
            cn, en = split(pools[k])
            if len(cn) >= 3:
                short_en = [x for x in en if len(x) <= 16 and "?" not in x]
                pools[k] = cn + short_en[: max(1, len(cn) // 5)]
        for t in p.topics:
            for x in tb.get(t, []):
                if isinstance(x, str) and x.strip() and _is_cjk(x):
                    topic.append(x.strip())
        pools["vocatives"] = [v for v in pools["vocatives"] if _is_cjk(v) or v.lower() in ("bro", "chat")]
        pools["anaphors"] = [a for a in pools["anaphors"] if _is_cjk(a)] or ["这个", "它", "这块", "这东西"]
    else:
        # 英文（或纯拉丁）：只用英文条目（称呼/指代也不混中文）
        for k in ("transitions", "observations", "questions", "closers", "openers", "bursts", "hype"):
            cn, en = split(pools[k])
            if len(en) >= (6 if k in ("observations", "questions") else 3):
                pools[k] = en
        for t in p.topics:
            for x in tb.get(t, []):
                if isinstance(x, str) and x.strip() and not _is_cjk(x):
                    topic.append(x.strip())
        pools["anaphors"] = [a for a in pools["anaphors"] if not _is_cjk(a)] or ["it", "that", "this"]
        pools["vocatives"] = [v for v in pools["vocatives"] if not _is_cjk(v) and v.isascii()] or ["bro", "chat"]
    if topic:
        # 主题句只保留与用户输入“搭得上”的：锚点出现在句里，或句里/输入里有同一个关键词线索
        def relevant(sentence: str) -> bool:
            a = p.anchor
            if a and (a in sentence or (len(a) >= 2 and any(k in sentence and k in p.clean for k in _KEYWORD_HINTS))):
                return True
            if p.number and p.number in sentence:
                return True
            return any(k in sentence and k in p.clean for k in _KEYWORD_HINTS if len(k) >= 2)
        rel = [x for x in topic if relevant(x)]
        topic = rel or []
        # 主题句权重加倍（来自用户输入触发的主题，更贴题）
        pools["observations"] = pools["observations"] + topic
        q_extra = [x for x in topic if x.endswith(("?", "？")) or "吗" in x or "怎么" in x or "为什么" in x or "谁" in x]
        if q_extra:
            pools["questions"] = q_extra + pools["questions"]
    pools["topic"] = topic
    return pools


# ---------------------------------------------------------------- 渲染
_MATCH_LEAD = (
    "Okay, look.", "Okay, look", "Okay so", "Hold up", "HOLD ON.", "WAIT.", "WAIT", "Bro.", "Bro,", "Look,",
    "And then—", "And then", "Chat,", "CHAT", "Chat", "Wait, so", "Okay,", "Alright,", "Yo, lock in.", "Yo,",
)
_CLOSER_LEAD = _MATCH_LEAD


def _strip_lead(text: str) -> str:
    """剥掉口头禅式开头，让拼装时不会出现「Bro.bro…」这类叠词。"""
    t = text.strip()
    for pre in _MATCH_LEAD:
        if t.startswith(pre) and len(t) > len(pre) + 2:
            rest = t[len(pre):].lstrip(" ,，—-.!")
            if not rest:
                return t
            return rest[0].lower() + rest[1:] if rest[0].isupper() and not _has_cjk(rest[0]) else rest
    return t


class _Render:
    def __init__(self, p: ParsedInput, fl: dict, pools: dict):
        self.p = p
        self.fl = fl
        self.pools = pools
        self.vocatives = pools.get("vocatives") or ["bro"]
        self.anaphors = pools.get("anaphors") or ["it"]
        self.used_anchor = False
        self.used_anaphor = ""
        self.last_vocative: str | None = None
        self.voc_count = 0

    def reset(self) -> None:
        self.used_anchor = False
        self.used_anaphor = ""
        self.last_vocative = None
        self.voc_count = 0

    def _voc(self) -> str:
        pool = [v for v in self.vocatives if v != self.last_vocative] or self.vocatives
        v = random.choice(pool)
        self.last_vocative = v
        self.voc_count += 1
        return v.upper() if (v.isascii() and v.lower() not in ("bro", "chat") and random.random() < 0.4) else v

    def _ana(self) -> str:
        if not self.used_anaphor:
            self.used_anaphor = random.choice(self.anaphors)
        elif random.random() < 0.3:
            pool = [x for x in self.anaphors if x != self.used_anaphor] or self.anaphors
            self.used_anaphor = random.choice(pool)
        return self.used_anaphor

    def render(self, template: str, *, allow_anchor: bool = True, terminal: bool = True) -> str | None:
        if not template:
            return None
        out: list[str] = []
        pos = 0
        for m in _SLOT_RE.finditer(template):
            out.append(template[pos:m.start()])
            pos = m.end()
            kind = m.group(1)
            if kind == "v":
                if self.voc_count < 2:
                    out.append(self._voc())
                else:
                    # 超过称呼上限：若称呼前是逗号（如 "pray, {v}."）把逗号一并去掉，避免 ",." 残留
                    if out and out[-1].rstrip().endswith(","):
                        out[-1] = out[-1].rstrip()[:-1]
            elif kind == "a":
                if allow_anchor and not self.used_anchor and self.p.anchor:
                    self.used_anchor = True
                    a = self.p.anchor
                    if _has_cjk(a) or (self.p.literal_anchor if hasattr(self.p, "literal_anchor") else False):
                        out.append("「" + a + "」")
                    else:
                        out.append(a)
                else:
                    out.append(self._ana())
            elif kind == "ref":
                out.append(self._ana())
        out.append(template[pos:])
        res = "".join(out)
        res = res.strip().strip(",").strip()
        res = re.sub(r"[ \t]{2,}", " ", res)
        res = res.replace(" ,", ",").replace(" .", ".")
        res = re.sub(r"\s+([,.!?;:，。！？；：])", r"\1", res)
        res = re.sub(r"([,，])\s*[,，。]+", r"\1", res)
        res = re.sub(r"，\s*，", "，", res)
        res = re.sub(r"\([，,、；;。]*\)", "", res)
        res = res.strip(" ,，、;；")
        # 逗号/破折号收尾的连接词：把尾巴收拾自然
        if res.endswith("——"):
            res = res[:-2] + ("…" if not _has_cjk(res) else "——")
        if res.endswith(("，", ",")):
            res = res[:-1] + ("…" if not _has_cjk(res) else "。")
        if not res:
            return None
        if terminal and not res.endswith((".", "!", "?", "。", "！", "？", "…")):
            res += "。" if _has_cjk(res) else "."
        return res


# ---------------------------------------------------------------- 拼接与校验
def _starts_with_literal(s: str) -> bool:
    """句子是否以受保护字面量（URL/盘符路径/反引号/引号串）开头——这类片段必须原样保留。"""
    return bool(re.match(r"`|https?://|[A-Za-z]:\\|\\\\|\.{1,2}/|[\"“「『《']", s))


def _join(parts: list[str], closer: str = "") -> str:
    """英文句间加空格，中文之间不加；句末标点后接英文要空格。"""
    buf = ""
    for seg in parts:
        s = (seg or "").strip()
        if not s:
            continue
        if not buf:
            buf = s
            continue
        a, b = buf[-1], s[0]
        both_cjk = _is_cjk(a) and _is_cjk(b)
        no_space = both_cjk or a in "，,、；;：「「（(" or b in "，,、；;：！？!?.「」）)，,。…—"
        if a in ".!?…" and (b.isascii() and (b.isalnum() or b in "\"'([")):
            no_space = False
        # 句末标点之后接英文小写开头：改成大写，读起来像正常分段。
        # 但受保护字面量（URL/路径/反引号/引号内容）原样保留，不改写首字母。
        if a in ".!?" and b.isascii() and b.islower() and not _starts_with_literal(s):
            s = s[0].upper() + s[1:]
            b = s[0]
        buf += s if no_space else " " + s
    if closer:
        c = closer.strip()
        if c:
            if buf:
                both_cjk = _is_cjk(buf[-1]) and _is_cjk(c[0])
                buf += c if both_cjk else " " + c
            else:
                buf = c
    buf = re.sub(r"[ \t]{2,}", " ", buf)
    buf = re.sub(r"\s+([,.!?;:，。！？；：])", r"\1", buf)
    buf = buf.replace("..", ".").replace("，。", "。").replace("，.", "。")
    return buf.strip()


def _shares_long(sentence: str, others: list[str], threshold: int) -> bool:
    core = _norm_core(sentence)
    if len(core) < threshold:
        return False
    grams = {core[i:i + threshold] for i in range(len(core) - threshold + 1)}
    for o in others:
        oc = _norm_core(o)
        for i in range(len(oc) - threshold + 1):
            if oc[i:i + threshold] in grams:
                return True
    return False


def _leaks_original(text: str, p: ParsedInput) -> bool:
    """输出是否原样照搬了原文整句 / 较长原始分句 / 整条限制从句。"""
    core_out = _norm_core(text)
    orig_core = _norm_core(p.clean)
    if orig_core and len(orig_core) >= 4 and orig_core in core_out:
        return True
    for cl in _CLAUSE_SPLIT_RE.split(p.clean):
        cc = _norm_core(cl)
        if len(cc) >= 5 and cc in core_out:
            return True
    return False


# ---------------------------------------------------------------- 限制句转述
_LIMIT_LINES_CN = {
    "api": [
        "还有接口那条线，手别抖——对外那套调用原来怎么用还怎么用，里头怎么翻新我不管。",
        "API 的壳给我留着，喂进去的料还是原来的，出来也得还是原来那套。",
        "接口这块别给我重新发明一遍，外面用它的还按老规矩来。",
        "接口是底线啊，外面那些调用它的人可还按着老菜单点菜呢，你别把菜单给我改了。",
        "外面那层约定好的壳你可别给我动了，我跟你讲，一动一堆地方都得跟着遭殃。",
        "对外那套约定你得给我原样守着、别乱动，别人还指着原来的门牌号敲门呢。",
        "调用方式一个字段都别给我改，外面还有人拿着老钥匙开这扇门。",
        "接口的签名给我原样钉死，你里子随便换，门面别动。",
        "已经对外公布的那套契约，你别给我动一个字母，不然我都得连夜改文档，饶了我吧。",
        "原来那套入参出参怎么摆的还怎么摆，别乱换，别让调用方那边集体翻车。",
    ],
    "commit": [
        "还有别手快提交了——本地放着就行，git 那边一步都别动。",
        "commit、push 都先歇着，东西留在工作区里我看就行。",
        "版本库那边先别动，别催我，我还没打算把这锅端上去呢。",
        "推到远端的事想都别想，这回先在我自己机器上窝着。",
        "别往分支上记录东西，先让我本地看明白了再说。",
        "别急着写提交信息，我还没验完呢；先让改动在本地待着。",
        "仓库历史给我保持干净，别多出莫名其妙的记录。",
        "远端分支先别碰，这回咱们就在本地聊。",
    ],
    "readonly": [
        "还有啊，先动嘴不动手——你就当坐解说席上陪我看回放，别一激动自己冲进去改代码。",
        "我要的是你把道理讲清楚，一行代码都别碰；这是看诊，不是让医生当场开刀。",
        "嘴上说就行，代码给我原地待命，连个空格都别帮我动。",
        "手收住，先别改任何东西；我还没说要动刀呢。",
        "光说就行，动手就免了——文件给我保持原封不动。",
        "这回当个顾问，别当修理工；看完给我讲明白就够了。",
        "别抢键盘，先把我问的这件事说透；改动的事以后再说。",
        "我只要分析过程，不要补丁；你把思路摆出来，文件别碰。",
        "诊脉可以，开刀不行——先把原因说清楚，动手的事等我点头。",
        "当个旁观者陪我捋一遍就行，别顺手把代码给我改了。",
    ],
    "keep": [
        "该留的都得给我留着，一点不能丢，原样端回来。",
        "原来有的东西别顺手丢了，一个不少地给我带回来。",
        "还有那些我明说要留着的内容，你可别自作主张给我精简没了。",
        "原来那些东西都给我留在原位，一个都别少。",
        "原有的部分请原样保留，别给我顺手清理掉。",
        "原来那套东西别动，连位置都别挪，就当没看见它继续干活。",
    ],
    "generic": [
        "还有你提的那条规矩，别当耳旁风，照着框框来，别自作主张加戏。",
        "约束记着：越界的事一件别干，我要你干什么你就干什么。",
        "有些东西是红线，别踩；多做一步都算错。",
        "我交代的边界就摆在那儿，别脚一滑就跨出去。",
        "我没让你顺手做的事，你就把手揣兜里，别自作主张。",
        "范围就圈在我说的这几件事里，圈外的一概别碰。",
        "我说的“别”你就当真，别当它是客气话。",
        "规矩就是规矩，别拿“顺手”当理由越界。",
    ],
    "restraint": [
        "还有「过犹不及」那一层意思你也给我拿捏住了——别一上头就放飞，收着点。",
        "尺度和分量你给我稳住，别把我说的那点事儿给整成连续剧，适当的克制也是本事。",
        "该收的地方收住，别一路狂飙到底，过头了和没做一样让人头疼。",
        "分寸感，兄弟，分寸感——要什么叫适可而止，你最好心里有个准星。",
        "记住要克制啊，别贪多，差不多到位就停手，多出来的部分全是噪音。",
        "别加戏，也别加量，说完就收。就这个度，别给我整成啰嗦现场。",
        "总之别用力过猛，收着来，该停就停，剩下的都是画蛇添足。",
        "别给我堆成一大坨，简明扼要，够了就停；多了我看着都头晕。",
        "长度这事儿别跟写论文似的，该结束的地方就利索地画上句号。",
        "别整太长，也别整太满，点到为止才是高手。",
        "份量收一收，能三句说完的别给我抻成三十句。",
        "少写点废话，紧凑一点，别让我翻半天才看到重点。",
    ],
}
_NUM_LINES_CN = [
    "对了，{n}这个数我给你单拎出来说，别给我听成模模糊糊的差不多啊。",
    "还有那个数字——{n}，我可记着呢，一个数都别糊弄过去。",
    "然后数一数：{n}。就这个量，我说的就是这个数。",
    "特别记一下：{n}，别听漏了，这数不是随便说说的。",
    "数字我得点一遍名：{n}，别给我四舍五入成别的东西。",
    "记住这个量级：{n}，它就是这么具体，不是“差不多”。",
    "我耳朵就竖在这儿等这个数呢：{n}，对，一字不差。",
    "量词和数字都别给我改：{n}，原样端上来。",
    "顺嘴再强调一下，{n}，这可是硬条件。",
    "数字摆这儿了：{n}，多一点也不行。",
]
_LIMIT_LINES_EN = {
    "commit": ["And hands off git — nothing gets committed, nothing gets pushed.", "No commits, no pushes. Keep it local."],
    "api": ["And the interface stays as it is — every existing call keeps working.", "Keep the public interface frozen. Whatever's behind it can change."],
    "readonly": ["And don't touch a single line of code — just explain it to me.", "Read-only on this one: look, explain, and keep your hands off the files."],
    "keep": ["And keep everything that's already there — don't drop a thing.", "Nothing gets lost. Put it back exactly the way you found it."],
    "generic": ["And stick to what I asked — don't go doing extra unrequested stuff.", "Stay inside the lines on this one."],
}


def _limit_kind(lim: str) -> str:
    low = lim.lower()
    if any(w in low for w in ("接口", "api", "interface", "intact", "endpoint")):
        return "api"
    if any(w in low for w in ("提交", "commit", "push", "git", "推送", "merge", "rebase")):
        return "commit"
    if any(w in low for w in ("只分析", "只读", "只看", "只给", "仅限", "只允许", "别改", "不改", "不要改", "别动", "不要动", "不改代码", "先别改", "不写", "不碰", "一行都别", "read-only", "readonly", "don't touch", "do not touch", "don't modify", "do not modify", "no changes", "explain only", "don't edit", "do not edit")):
        return "readonly"
    if any(w in low for w in ("保留", "保持", "原样", "别丢", "不能丢", "不丢", "别改掉", "keep", "preserve", "intact", "leave it")):
        return "keep"
    return "generic"


def _limit_lines_for(lim: str, english: bool) -> list[str]:
    """按限制句的语义挑转述池；先查具体（接口/提交/只读/保留），再按泛化措辞细分。
    限制句是英文（如 keep the API intact）时，即使整段是中文也只选英文转述池，避免“keep the API intact”→ 中文泛化句。"""
    low = lim.lower()
    lim_is_en = not _is_cjk(lim)
    # 同一处混排（如英文限制句夹在中文请求里）：给一个“本地语言版本 + 另一语言版本”的池合并，避免中文句子堆里突然冒出纯英文句
    if english:
        table = _LIMIT_LINES_EN
    elif lim_is_en:
        merged = {k: list(_LIMIT_LINES_CN.get(k, [])) for k in ("api", "commit", "readonly", "keep", "generic")}
        table = merged
    else:
        table = _LIMIT_LINES_CN
    if any(w in low for w in ("接口", "api", "interface", "intact", "endpoint")):
        return table["api"]
    if any(w in low for w in ("提交", "commit", "push", "git", "推送", "merge", "rebase")):
        return table["commit"]
    if any(w in low for w in ("只分析", "只读", "只看", "只给", "仅限", "只允许", "别改", "不改", "不要改", "别动", "不要动", "不改代码", "先别改", "不写", "不碰", "一行都别", "read-only", "readonly", "don't touch", "do not touch", "don't modify", "do not modify", "no changes", "explain only", "don't edit", "do not edit")):
        return table["readonly"]
    if any(w in low for w in ("保留", "保持", "原样", "别丢", "不能丢", "不丢", "别改掉", "keep", "preserve", "intact", "leave it")):
        return table["keep"]
    if (english or lim_is_en) or _is_cjk(lim) is False:
        return table["generic"]
    # 泛化“别太 X / 不要太 X / 别 Y”：语气是嫌过头，而不是“别多做”
    if re.search(r"(?:不要太|别太|不太|不要过于|别过于|不要这么|别这么|不要过分|别过分)", lim):
        return table["restraint"]
    return table["generic"]


# ---------------------------------------------------------------- 主流程
def _cdot_draw(*a, **k):  # pragma: no cover - placeholder removed below
    raise NotImplementedError


def _draw(pool: list[str], used_t: set[str], used_f: set[str], recent: list[str]) -> str | None:
    """选一条模板：避开本轮用过的；最近用过的降权，不是硬禁止（避免池子被掏空后只剩少数条目）。"""
    if not pool:
        return None
    fresh: list[str] = []
    aged: list[str] = []
    for t in pool:
        if t in used_t or _frame(t) in used_f:
            continue
        if t in recent or _frame(t) in recent:
            aged.append(t)
        else:
            fresh.append(t)
    if fresh:
        # 同池里如果某条与本轮某个已用模板骨架相同（仅槽位数量不同），也已排除；直接随机
        return random.choice(fresh)
    if aged:
        # 全都最近用过 → 束缚太紧，放宽：从最近没出现过的帧里再找
        for t in aged:
            if _frame(t) not in recent[-6:] and t not in recent[-4:]:
                return t
        return random.choice(aged)
    c3 = [t for t in pool if t not in used_t]
    return random.choice(c3) if c3 else None


def compose(raw: str) -> str:
    fl = load_flavor()
    # 输入清洗：去掉全部 C0/C1 控制字符（保留制表符/换行作为空白），以及 DEL
    raws = raw.replace("\r\n", "\n").replace("\r", "\n")
    raws = re.sub(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]+", " ", raws)
    p = parse_input(raws)
    if not _norm_core(p.clean) or not re.search(r"\w", p.clean, re.UNICODE):
        pick = random.choice([
            "Chat, you gave me literally nothing to work with.",
            "Bro, there's no text here. Type something first.",
            "空的，chat，你倒是先给我点字啊。",
            "就这几个标点？我可没法对着标点开麦啊，先来点字。",
        ])
        _remember(_recent_outputs, pick, 6)
        return pick

    pools = _clean_pools(fl, p)
    r = _Render(p, fl, pools)
    r.pools["_"] = []

    op_r = cl_r = ""
    middle: list[str] = []
    extras: list[str] = []
    for attempt in range(24):
        r.reset()
        used_t: set[str] = set()
        used_f: set[str] = set()
        trans_t: set[str] = set()

        # 1) opener
        op_t = _draw(pools["openers"], used_t, used_f, _recent_openers[-10:])
        op_r = r.render(op_t, allow_anchor=False, terminal=True) if op_t else ""
        if op_t:
            used_t.add(op_t)
            used_f.add(_frame(op_t))
        if op_r and op_r in _recent_openers[-6:]:
            # 换一个没最近用过的开场
            alt = [t for t in pools["openers"] if t not in used_t and _frame(t) not in used_f and r.render(t, allow_anchor=False) not in _recent_openers[-6:]]
            if alt:
                op_t = random.choice(alt)
                op_r = r.render(op_t, allow_anchor=False, terminal=True)
                used_t.add(op_t)
                used_f.add(_frame(op_t))
            else:
                op_r = ""
        if op_r:
            _remember(_recent_openers, op_r, 8)

        # 2) beats
        n_beats = random.choice([2, 3, 3, 4]) if p.is_cn else random.choice([2, 2, 3])
        anchor_beats = [t for t in pools["observations"] + pools["topics"] if "{a}" in t and _frame(t) not in used_f]
        if not anchor_beats:
            anchor_beats = [t for t in pools["observations"] + pools["topics"] if "{a}" in t] or pools["observations"]
        anchor_idx = random.choice([0, 0, 1])
        beats: list[tuple[str, str]] = []   # (template, rendered)

        def fits(line: str) -> bool:
            if not line:
                return False
            if _leaks_original(line, p):
                return False
            if any(_norm_core(line) == _norm_core(b[1]) for b in beats):
                return False
            if _shares_long(line, [b[1] for b in beats], 10):
                return False
            return True

        def add_beat(tpl: str, allow_anchor: bool) -> bool:
            line = r.render(tpl, allow_anchor=allow_anchor, terminal=True)
            if not fits(line or ""):
                return False
            beats.append((tpl, line or ""))
            used_t.add(tpl)
            used_f.add(_frame(tpl))
            _remember(_recent_beats, tpl, 32)
            return True

        for k in range(n_beats):
            if k == anchor_idx and not r.used_anchor and anchor_beats:
                tpl = _draw(anchor_beats, used_t, used_f, _recent_beats[-24:])
                if tpl and add_beat(tpl, True):
                    if random.random() < 0.5:
                        bt = _draw(pools["bursts"], used_t, used_f, _recent_beats[-24:])
                        if bt:
                            add_beat(bt, False)
                    continue
            pool_key = "observations" if random.random() < 0.7 else "questions"
            if k == n_beats - 1 and random.random() < 0.45:
                pool_key = "questions"
            tpl = _draw(pools[pool_key], used_t, used_f, _recent_beats[-24:])
            if not tpl:
                continue
            ok = False
            for _ in range(6):
                if add_beat(tpl, allow_anchor=(not r.used_anchor and "{a}" in tpl)):
                    ok = True
                    break
                tpl = _draw(pools[pool_key], used_t, used_f, _recent_beats[-24:])
                if not tpl:
                    break
            if ok and k == 1 and random.random() < 0.35:
                ht = _draw(pools["hype"], used_t, used_f, _recent_beats[-24:])
                if ht:
                    add_beat(ht, False)

        if not beats:
            continue
        # 保证锚点用上：若没用上，加一条带锚点的 observations（并从 beat 列表加入）
        if not r.used_anchor and anchor_beats:
            for _ in range(8):
                tpl = _draw(anchor_beats, used_t, used_f, _recent_beats[-24:])
                if tpl and add_beat(tpl, True):
                    break

        # 3) extras
        extras = []
        if p.number:
            num_in_text = p.number in "".join(b[1] for b in beats)
            if not num_in_text and p.is_cn:
                _avail = [x for x in _NUM_LINES_CN if x not in _recent_extras[-8:]]
                tpl = random.choice(_avail or _NUM_LINES_CN)
                line_n = tpl.replace("{n}", p.number)
                extras.append(line_n)
                _remember(_recent_extras, tpl, 8)
            elif not num_in_text:
                _en = [
                    "Also, {n} — don't round that off, the exact number matters.",
                    "Keep {n} in the exact terms I gave you. Not roughly — exactly {n}.",
                    "Write this number down: {n}. Not 'around {n}' — {n} exactly.",
                ]
                tpl = random.choice([x for x in _en if x not in _recent_extras[-6:]] or _en)
                extras.append(tpl.replace("{n}", p.number))
                _remember(_recent_extras, tpl, 6)
        if p.limits:
            kinds: list[str] = []
            for lim in p.limits:
                kd = _limit_kind(lim)
                if kd not in kinds:
                    kinds.append(kd)
            for kd in kinds:
                lim = next(x for x in p.limits if _limit_kind(x) == kd)
                pool_lim = _limit_lines_for(lim, p.is_english)
                # 轮换：最近 12 次里用过的限制转述不再抽（池子 8~12 条 → 每轮强制换新，防单句复现率高）
                avail = [x for x in pool_lim if x not in _recent_extras[-12:]]
                if not avail:
                    avail = [x for x in pool_lim if x not in _recent_extras[-5:]] or pool_lim
                avail = [x for x in avail if not _leaks_original(x, p)] or avail
                line_lim = random.choice(avail)
                extras.append(line_lim)
                _remember(_recent_extras, line_lim, 12)
        for lit in p.literals:
            # 字面量原样保留一次（已在 beats 里出现则不重复）
            if lit in "".join(b[1] for b in beats):
                continue
            if p.is_cn:
                _lit_tpls = [
                    "对了，{l} 这段给我原样留着，一个符号都别动。",
                    "还有写死的这部分：{l}，照原样来，别自由发挥。",
                    "{l}——对，就是这个，一字不改地给我留着。",
                    "这段是刻死的：{l}，搬的时候连标点都给我带上。",
                    "{l} 我特地圈出来了，别润色、别换词、别动格式。",
                    "原文里有块内容是 {l}，就照它本来的样子摆着。",
                    "还有 {l} 这几个字/这串东西，我要的是复制粘贴级别的还原。",
                    "{l}——原样搬，不许擅自加工，不许改头换面。",
                    "记住别把 {l} 给我改丑了，一个字符都不许少。",
                    "写死的一段在这儿：{l}，原封不动给我带过去。",
                ]
            else:
                _lit_tpls = [
                    "And this stays exactly as written: {l}. No creative editing.",
                    "Leave {l} untouched — character for character.",
                    "Keep {l} verbatim; don't rename, reflow, or 'improve' it.",
                    "Pin this one down exactly: {l}. Same characters, same order.",
                    "Whatever happens, {l} goes back in exactly as it arrived.",
                ]
            _avail_lit = [x for x in _lit_tpls if x not in _recent_extras[-8:]] or _lit_tpls
            tpl_t = random.choice(_avail_lit)
            _remember(_recent_extras, tpl_t, 8)
            extras.append(tpl_t.replace("{l}", lit))

        # 4) closer
        cl_t = _draw(pools["closers"], used_t, used_f, _recent_closers[-10:])
        cl_r = r.render(cl_t, allow_anchor=False, terminal=True) if cl_t else ""
        if cl_t:
            used_t.add(cl_t)
            used_f.add(_frame(cl_t))
        if cl_r and cl_r in _recent_closers[-6:]:
            alt = [t for t in pools["closers"] if t not in used_t and _frame(t) not in used_f]
            alt_r = [r.render(t, allow_anchor=False, terminal=True) for t in alt]
            alt_pairs = [(t, x) for t, x in zip(alt, alt_r) if x and x not in _recent_closers[-6:]]
            if alt_pairs:
                cl_t, cl_r = random.choice(alt_pairs)
                used_t.add(cl_t)
                used_f.add(_frame(cl_t))
            else:
                cl_r = ""

        # 5) 组装：opener + [beat (可选 transition)…] + extras + closer
        middle = []
        for i, (_t, b) in enumerate(beats):
            if i > 0 and random.random() < 0.4:
                tt = _draw(pools["transitions"], trans_t, set(), [])
                if tt and tt not in used_t:
                    tr = r.render(tt, allow_anchor=False, terminal=False)
                    if tr:
                        trans_t.add(tt)
                        middle.append(tr)
            middle.append(b)
        parts = ([op_r] if op_r else []) + middle + extras
        final = _join(parts, cl_r)
        # 最终校验
        if _leaks_original(final, p):
            continue
        if final in _recent_outputs or _shares_long(final, _recent_outputs[-6:], 26):
            continue
        sents = [s for s in re.split(r"[。！？!?.\n]+", final) if len(_norm_core(s)) >= 4]
        cores = [_norm_core(s) for s in sents]
        if len(cores) != len(set(cores)):
            continue
        # 通过
        _remember(_recent_outputs, final, 6)
        if cl_r:
            _remember(_recent_closers, cl_r, 8)
        if cl_t:
            _remember(_recent_frames, _frame(cl_t), 24)
        for f in used_f:
            _remember(_recent_frames, f, 24)
        return final
    final = _join(([op_r] if op_r else []) + middle + extras, cl_r or "")
    if not final.strip():
        final = "Bro… I read it three times and my brain still buffers. Say it again?"
    _remember(_recent_outputs, final, 6)
    return final


def rewrite(raw: str) -> str:
    if not isinstance(raw, str):
        raise TypeError("rewrite() expects a str")
    return compose(raw)
