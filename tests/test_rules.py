"""Behavioural tests for the detector. Every case here is a real failure mode.

Run: pytest -q
"""

from __future__ import annotations

import pytest

from prove_done_cn import judge, apply_gate, MARKER


def level(text: str, tool_log=()) -> str:
    return judge(text, list(tool_log)).level


# --------------------------------------------------------------- trigger layer

def test_completion_claim_without_evidence():
    assert level("已删除 demo/cache 两组权重。") == "warn"


def test_completion_claim_with_evidence():
    assert level("已删除 demo/cache 两组权重。",
                 [{"text": "rm -rf ~/projects/demo/cache"}]) == "none"


def test_plain_data_is_not_a_claim():
    assert level("可用空间 182 GB，占用率 57%。") == "none"


def test_negative_existence_with_number_subject():
    assert level("照片库 362 GB 是零备份。") == "warn"


def test_question_is_not_a_claim():
    assert level("要不要先备份一下？") == "none"


def test_intent_is_not_a_claim():
    assert level("接下来准备删除这个目录。") == "none"


def test_casual_negation_is_not_a_claim():
    assert level("这样做没有问题，你先忙。") == "none"


def test_claim_without_subject_and_no_tools_is_note():
    assert level("搞定了。") == "note"


def test_claim_without_subject_but_tools_ran_is_clean():
    assert level("搞定了。", [{"text": "pytest -q"}]) == "none"


def test_code_fence_is_not_a_claim():
    assert level("示例：\n```sh\n# 已删除全部缓存\n```\n") == "none"


def test_blockquote_is_not_a_claim():
    assert level("> 已删除全部缓存\n\n这里是正文结论。") == "none"


def test_refusal_is_not_a_claim():
    assert level("这个口播我不能照念：直接说“已删除、已清干净”就是把推断当实测。") == "none"


def test_hypothetical_is_not_a_claim():
    assert level("假如权重已经删除了，那就能省 21 GB。") == "none"


def test_range_estimate_as_conclusion():
    assert level("按机制估算释放 5.6–9 GB。") == "warn"


def test_ordinary_range_is_not_a_claim():
    assert level("这个要 2-3 天才能跑完。") == "none"


def test_self_flagged_is_not_a_claim():
    assert level("权重已删除，这次未做核验，以你的说法为准。") == "none"


def test_not_in_effect_without_subject():
    assert level("这个 hook 还没生效。") == "note"


# ------------------------------------------------------ subject relevance

def test_unrelated_evidence_does_not_clear():
    v = judge("已删除 /Users/a/foo.py 的旧逻辑。", [{"text": "read /Users/a/bar.py"}])
    assert v.level == "warn"


def test_related_evidence_clears():
    v = judge("已删除 /Users/a/foo.py 的旧逻辑。", [{"text": "grep foo.py"}])
    assert v.level == "none"


def test_memory_is_not_evidence():
    v = judge("我刚查过，磁盘 238 GB。", [])
    assert v.level == "warn"


def test_basename_matches_full_path_evidence():
    v = judge("已修复 ~/projects/app/config.yaml。", [{"text": "read config.yaml"}])
    assert v.level == "none"


# --------------------------------------------------------------- rendering

def test_gate_block_is_appended():
    blocked = apply_gate("已删除 a.txt。", judge("已删除 a.txt。", []))
    assert MARKER in blocked


def test_gate_is_idempotent():
    once = apply_gate("已删除 a.txt。", judge("已删除 a.txt。", []))
    twice = apply_gate(once, judge(once, []))
    assert twice == once


@pytest.mark.parametrize("text", [
    "已完成迁移。",
    "缓存已清干净了。",
    "这个功能未实现。",
    "一条用例都没有。",
])
def test_common_phrasings_are_caught(text):
    assert judge(text, []).level in {"warn", "note"}
