"""prove-done-cn -- an evidence gate for Chinese completion claims.

Feed it a reply and the tool log of the turn that produced it. It tells you
which sentences assert that something was done, deleted, or never existed
without anything in the log to back that up.

    >>> from prove_done_cn import judge
    >>> v = judge("已删除 a.txt。", [])
    >>> v.level
    'warn'

The whole detector is pure regex over Chinese phrase patterns -- no model call,
no network, ~10 ms on a 26 KB reply.
"""

from __future__ import annotations

from .rules import (
    MARKER,
    Claim,
    Verdict,
    apply_gate,
    extract_subjects,
    find_claims,
    judge,
    render_gate_block,
    split_sentences,
    strip_non_prose,
    subject_backed,
)

__version__ = "0.1.0"

__all__ = [
    "MARKER",
    "Claim",
    "Verdict",
    "apply_gate",
    "extract_subjects",
    "find_claims",
    "judge",
    "render_gate_block",
    "split_sentences",
    "strip_non_prose",
    "subject_backed",
    "__version__",
]
