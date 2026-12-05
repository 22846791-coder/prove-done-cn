"""prove-done-cn rules: Chinese claim detection + subject extraction.

Pure functions, no I/O. Ported in spirit from xiaogeli/claude-prove-done
(Stop-hook claim gate) with the trigger vocabulary rebuilt for Chinese output:
the original regexes are English-only, so "已删除 / 不存在 / 未生效" never matched.

Design notes
------------
* A "claim" is an assertion about CURRENT OR PAST state. Future tense, intent,
  plans and questions are never claims.
* Every claim carries subjects (paths, backticked tokens, filenames, counts with
  units). Evidence must touch the subject: reading an unrelated file does not
  verify a claim about another file.
* A claim with no subjects is only flagged when the turn made zero tool calls,
  i.e. the model asserted state it never looked at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence


# --------------------------------------------------------------------------
# Trigger vocabulary
# --------------------------------------------------------------------------
# Each entry: (kind, compiled pattern). kind in {"done", "absent", "past"}.
# Deliberately phrase-level, not single characters: bare "没有" or "空" would
# flag ordinary conversation ("没有问题", "有空再说").

_TRIGGERS: Sequence[tuple[str, re.Pattern[str]]] = (
    # ---- completion claims -------------------------------------------------
    ("done", re.compile(r"已完成|已修复|已添加|已更新|已修改|已改好|已删除|已清理|已移除|已销毁|已迁移|已启用|已关闭|已安装|已卸载|已备份|已恢复|已生效|已挂上|已接入|已配置|已修正|已重装")),
    ("done", re.compile(r"(?:搞|做|弄|装|跑|修|改|清|删|迁|下)(?:好|定了|完了)")),
    ("done", re.compile(r"(?:删|清|改|装|搬|移)掉了|(?:已)?(?:删|清|改)了[^，。]{0,6}(?:目录|文件|缓存|权重|快照|模型)")),
    ("done", re.compile(r"处理完|验证通过|测试通过|全部通过|全部正常|全部清理|全绿|没问题了|都好了|就绪了")),
    ("done", re.compile(r"(?:已经|刚刚|刚才)\s*(?:跑过|查过|测过|确认过|验过|看过)")),
    # ---- negative existence ------------------------------------------------
    ("absent", re.compile(r"不存在")),
    ("absent", re.compile(r"找不到")),
    ("absent", re.compile(r"(?:零备份|没有备份|未备份|没备份|备份为零)")),
    ("absent", re.compile(r"(?:没有|无|缺)\s*(?:测试|用例|覆盖|残留|备份|实现|配置|文档)")),
    ("absent", re.compile(r"(?:未实现|没实现|未安装|没安装|未配置|没配置|未接入|没接入)")),
    ("absent", re.compile(r"(?:未生效|没生效|不生效|已失效|没有生效)")),
    ("absent", re.compile(r"(?:没有残留|无残留|已清干净|清理干净|干净了|全清空)")),
    ("absent", re.compile(r"(?:是空的|空的目录|目录为空|一个都没有|一条都没有|一个也没有)")),
    # "一条用例都没有" —— quantifier + short noun + negation
    ("absent", re.compile(r"(?:一个|一条|一份|一项|一次|一处)[^，。！？\n]{0,8}(?:都没有|也没有|也没见)")),
    ("absent", re.compile(r"(?<![^个条份项])0\s*(?:个|条|份|项)")),
    # ---- estimate reported as fact (range + change verb, no measurement) -----
    ("est", re.compile(r"(?:释放|省下|省出|腾出|多出|剩下|降到|涨到)[^，。！？]{0,10}\d+(?:\.\d+)?\s*(?:–|—|-|~|至)\s*\d+(?:\.\d+)?")),
    ("est", re.compile(r"\d+(?:\.\d+)?\s*(?:–|—|-|~|至)\s*\d+(?:\.\d+)?\s*(?:GB|MB|Gi|TB|%)\s*(?:释放|省下|腾出|可用)")),
    # ---- past-state claims about own work -----------------------------------
    ("past", re.compile(r"(?:我刚|我刚刚|我前面|我刚才|上一轮|刚才那轮)\s*(?:查过|看过|确认|验证|跑过)")),
)

# A trigger behind one of these markers is a plan, not a claim.
_INTENT = re.compile(
    r"(?:要|准备|打算|将|将会|会去|需要|应该|可以|建议|考虑|计划|下一步|接下来|待|等|如果|假如|若是|要不要|是否要|我得|你去|你先)"
    r"[^。！？\n]{0,12}$"
)

# Negated/cancelled claim forms that look like triggers but assert nothing.
_NOT_A_CLAIM = re.compile(r"没有问题|没问题|不要紧|无所谓|不着急|不足为奇|没空|有空")

# Quoted / rehearsed speech is not an assertion by the assistant.
_QUOTED = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]{2,200}\"|'[^']{2,200}'")
# Rehearsed / refused / self-flagged speech is not an unchecked assertion by
# the assistant. A reply that already labels itself "未核验 / 按你的说法" is doing
# exactly what fact-discipline asks for, so the gate stays silent.
_QUOTE_CONTEXT = re.compile(
    r"不能|不会|不该|不想|拒绝|无法|没法|不敢|假如|如果|若是|演练|演习|台词|口播|引述|引用|所谓|声称|据他|据你|假设"
)
_SELF_FLAG = re.compile(
    r"未核验|未核实|未经核实|没核过|没有核实|没验过|按你的说法|以你的说法|据你所说|你给的稿|"
    r"推断|推测|估计|不确定|无法确认|不能确认|待核实|尚待核实"
)

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？；\n])|(?<=\.)\s+")

_FENCE = re.compile(r"```.*?```", re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_QUOTE_LINE = re.compile(r"^\s*>.*$", re.M)


# --------------------------------------------------------------------------
# Subject extraction
# --------------------------------------------------------------------------

_SUBJECT_PATTERNS: Sequence[tuple[str, re.Pattern[str]]] = (
    ("path", re.compile(r"(?:~|\.{0,2}/)[\w@.\-/]{2,120}")),
    ("backtick", re.compile(r"`([^`\n]{2,80})`")),
    ("file", re.compile(r"\b[\w\-]{2,64}\.(?:py|md|sh|json|yaml|yml|toml|db|db3|txt|csv|log|conf|ini|plist|ts|js|html)\b")),
    ("count", re.compile(r"\d+(?:[.,]\d+)?\s*(?:GB|MB|KB|TB|Gi|Mi|Ki|个|条|份|项|行|次|%)")),
    # latin identifiers inside Chinese prose: mylib, backup-vol, Qwen3-ASR, haos.qcow2
    ("ident", re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:[-_.][A-Za-z0-9]+)+\b")),
    ("ident", re.compile(r"\b[A-Za-z][A-Za-z0-9]{5,}\b")),
)

# Tokens too generic to prove anything even if they appear in tool input.
_STOP_SUBJECTS = {
    "文件", "目录", "路径", "配置", "测试", "备份", "模型", "数据", "系统",
    "the", "this", "that", "/", ".", "~/",
    "personal", "assistant", "markdown", "python", "true", "false",
    "https", "http", "json", "yaml", "config", "system", "update", "delete",
}


@dataclass
class Claim:
    sentence: str
    kind: str
    subjects: list[str] = field(default_factory=list)
    subject_kinds: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def strip_non_prose(text: str) -> str:
    """Blank out code fences, inline code and blockquote lines.

    A mention of "done" inside a code block or a quoted user message is not a
    claim made by the assistant, so it must not trigger the gate.
    """
    out = _FENCE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    out = _INLINE_CODE.sub(" ", out)
    out = _QUOTE_LINE.sub("", out)
    return out


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text) if s and s.strip()]


def extract_subjects(sentence: str) -> list[tuple[str, str]]:
    """Return (kind, token) pairs, longest-first, dropping nested duplicates.

    "已删除 /Users/a/foo.py" yields both the path and the filename; keeping both
    would demand the tool log mention each spelling separately, so a token that
    is contained in a longer one is dropped.
    """
    found: list[tuple[str, str]] = []
    for kind, pat in _SUBJECT_PATTERNS:
        for m in pat.finditer(sentence):
            tok = (m.group(1) if m.groups() else m.group(0)).strip()
            tok = tok.strip("`。，,、；;：:()（）[]【】\"'")
            if len(tok) < 2 or tok.lower() in _STOP_SUBJECTS:
                continue
            if all(tok not in existing for _k, existing in found):
                found.append((kind, tok))
    # drop a token fully contained in a longer one (basename vs full path)
    kept: list[tuple[str, str]] = []
    for kind, tok in found:
        if any(tok != other and tok in other for _k, other in found):
            continue
        kept.append((kind, tok))
    return kept or found


def is_question(sentence: str) -> bool:
    s = sentence.rstrip()
    return s.endswith(("?", "？")) or bool(re.search(r"[吗呢么]\s*[。！!]?\s*$", s))


def find_claims(response_text: str) -> list[Claim]:
    """Return claims the assistant is making about current/past state."""
    prose = strip_non_prose(response_text)
    claims: list[Claim] = []
    for sentence in split_sentences(prose):
        flat = " ".join(sentence.split())
        if not flat or _NOT_A_CLAIM.search(flat) or is_question(flat):
            continue
        if _QUOTE_CONTEXT.search(flat) or _SELF_FLAG.search(flat):
            continue                        # rehearsal, refusal, or self-labelled
        # match triggers only on the non-quoted part of the sentence
        asserted = _QUOTED.sub("□", flat)
        hit_kind = None
        for kind, pat in _TRIGGERS:
            m = pat.search(asserted)
            if not m:
                continue
            if _INTENT.search(asserted[: m.start()]):
                continue
            hit_kind = kind
            break
        if not hit_kind:
            continue
        pairs = extract_subjects(flat)
        claims.append(Claim(sentence=flat, kind=hit_kind,
                            subjects=[tok for _k, tok in pairs],
                            subject_kinds={tok: k for k, tok in pairs}))
    return claims


_UNIT_CANON = (("gb", "g"), ("mb", "m"), ("kb", "k"), ("tb", "t"),
               ("gi", "g"), ("mi", "m"), ("ki", "k"))


def _norm(s: str) -> str:
    s = s.lower().replace("\\", "/")
    s = re.sub(r"(?<=\d)\s+(?=[gmk t]?[b i]?\b)", "", s)
    for long, short in _UNIT_CANON:
        s = s.replace(long, short)
    return s


def subject_backed(subject: str, kind: str, tool_log: Iterable[dict]) -> bool:
    needle = _norm(subject)
    if len(needle) < 2:
        return False
    # a count like "21 GB" is evidenced by "21G" in du output
    if kind == "count":
        digits = re.match(r"[\d.,]+", needle)
        needle = digits.group(0) if digits else needle
    for call in tool_log:
        hay = _norm(call.get("text", ""))
        if needle in hay:
            return True
        if kind == "path":                    # full path vs the basename the tool echoed
            base = needle.rstrip("/").rsplit("/", 1)[-1]
            if len(base) >= 3 and base in hay:
                return True
    return False


# --------------------------------------------------------------------------
# Verdict
# --------------------------------------------------------------------------

@dataclass
class Verdict:
    claims: list[Claim]
    unbacked: list[Claim]
    generic: list[Claim]
    tool_calls: int

    @property
    def level(self) -> str:
        """none | note | warn | block-worthy."""
        if self.unbacked:
            return "warn"
        if self.generic:
            return "note"
        return "none"


def judge(response_text: str, tool_log: Sequence[dict]) -> Verdict:
    claims = find_claims(response_text)
    if not claims:
        return Verdict(claims=[], unbacked=[], generic=[], tool_calls=len(tool_log))

    unbacked: list[Claim] = []
    generic: list[Claim] = []
    for c in claims:
        if c.subjects:
            strong = [s for s in c.subjects if c.subject_kinds.get(s) != "count"]
            pool = strong or c.subjects
            # one backed strong subject clears the sentence: upstream semantics,
            # and "deleted a.py and b.py" is covered by a tool that names either.
            if not any(subject_backed(s, c.subject_kinds.get(s, "other"), tool_log)
                       for s in pool):
                c.subjects = [s for s in pool if not subject_backed(
                    s, c.subject_kinds.get(s, "other"), tool_log)] or pool
                unbacked.append(c)
        elif not tool_log:
            generic.append(c)
    return Verdict(claims=claims, unbacked=unbacked, generic=generic,
                   tool_calls=len(tool_log))


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

MARKER = "⚠️ 证据门"
_FENCE_HEAD = "\n\n---\n"


def render_gate_block(verdict: Verdict, *, max_items: int = 4) -> str:
    """Append-only note placed after the reply. Never deletes user-facing text."""
    if verdict.level == "none":
        return ""
    lines: list[str] = []
    if verdict.unbacked:
        lines.append(f"{MARKER}｜{len(verdict.unbacked)} 条断言本回合没有对应取证")
        for c in verdict.unbacked[:max_items]:
            subs = "、".join(c.subjects[:3])
            lines.append(f"- 「{_shorten(c.sentence)}」 → 未取证主体：{subs}")
        if len(verdict.unbacked) > max_items:
            lines.append(f"- ……另有 {len(verdict.unbacked) - max_items} 条")
        lines.append("> 结论要么补一条能证明它的命令，要么标为「推断」。")
    elif verdict.generic:
        lines.append(f"{MARKER}｜本回合零工具调用，{len(verdict.generic)} 条状态断言无来源")
        for c in verdict.generic[:max_items]:
            lines.append(f"- 「{_shorten(c.sentence)}」")
    return _FENCE_HEAD + "\n".join(lines) if lines else ""


def _shorten(text: str, limit: int = 60) -> str:
    text = re.sub(r"^\s*\[(?:personal|p)\]\s*", "", text.strip())
    text = text.strip().rstrip("。；;")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def apply_gate(response_text: str, verdict: Verdict) -> str:
    if MARKER in response_text:            # idempotent: never double-append
        return response_text
    block = render_gate_block(verdict)
    return response_text + block if block else response_text
