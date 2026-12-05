"""prove-done-cn -- evidence gate for completion and negative-existence claims.

Chinese port of xiaogeli/claude-prove-done. The upstream Stop hook matches only
English trigger words, so a Chinese reply saying "已删除" / "不存在" / "未生效"
sails straight through. This plugin rebuilds the gate for Chinese output and
wires it to Hermes' hook surface.

Hooks
-----
pre_llm_call          start a fresh per-turn evidence log; if the previous turn
                      ended with unbacked claims, inject a one-shot reminder.
post_tool_call        append what the tool was asked to do and what it returned.
transform_llm_output  before delivery: judge the final text against the turn's
                      tool log and append a gate note when claims are unbacked.
pre_verify            at the coding verify gate: ask the agent to keep going and
                      collect evidence instead of finishing on an unbacked claim.

Safety
------
* Append-only: the gate never deletes or rewrites the model's own sentences.
* Idempotent: a reply already carrying the marker is left alone.
* Kill switch: PROVE_DONE_CN=off, or `hermes plugins disable prove-done-cn`.
* Never raises: every hook is wrapped; a failure logs and returns None.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

try:  # loaded as part of the plugin package
    from . import rules
except ImportError:  # pragma: no cover - loaded as a top-level module
    try:
        import rules  # type: ignore
    except ImportError:
        rules = None  # type: ignore

if rules is None or not hasattr(rules, "judge"):
    # A same-named module elsewhere on sys.path must never shadow our rules:
    # load the sibling file by path so the gate always runs our vocabulary.
    import importlib.util as _ilu

    _spec = _ilu.spec_from_file_location("prove_done_cn_rules", Path(__file__).with_name("rules.py"))
    rules = _ilu.module_from_spec(_spec)  # type: ignore
    _spec.loader.exec_module(rules)  # type: ignore

LOG = logging.getLogger("prove-done-cn")


STATE_TTL_S = 20 * 60          # a turn older than this is stale
RESULT_CLIP = 1800             # chars of tool result kept as evidence
MAX_CALLS = 60                 # bound the per-turn log

_STATE_DIR = Path.home() / ".hermes" / "agent-hooks" / "state" / "prove-done-cn"
_LOG_FILE = Path.home() / ".hermes" / "logs" / "prove-done-cn.jsonl"


def _enabled() -> bool:
    return os.environ.get("PROVE_DONE_CN", "on").strip().lower() not in {"off", "0", "false", "no"}


def _safe(session_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]", "_", session_id or "no-session")[:120]


# Sessions known to be delegated children: their replies feed the parent agent,
# not the user, so gating them only adds noise to the parent's context.
_CHILD_SESSIONS: set[str] = set()


def _state_path(session_id: str) -> Path:
    return _STATE_DIR / f"{_safe(session_id)}.json"


def _load(session_id: str) -> dict[str, Any]:
    p = _state_path(session_id)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        if time.time() - float(data.get("started") or 0) > STATE_TTL_S:
            return {}
        return data
    except Exception:
        return {}


def _save(session_id: str, data: dict[str, Any]) -> None:
    try:
        _STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _state_path(session_id).with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_state_path(session_id))
    except Exception as exc:  # pragma: no cover
        LOG.debug("state write failed: %s", exc)


_PRUNE_EVERY_S = 6 * 3600
_last_prune = 0.0


def _prune_states(max_age_s: int = 24 * 3600) -> None:
    """One state file per turn, never deleted by anything else: sweep old ones.

    Cheap enough to run at most every few hours from pre_llm_call; a failure
    here must never affect the turn.
    """
    global _last_prune
    now = time.time()
    if now - _last_prune < _PRUNE_EVERY_S:
        return
    _last_prune = now
    try:
        if not _STATE_DIR.exists():
            return
        for p in _STATE_DIR.glob("*.json"):
            try:
                if now - p.stat().st_mtime > max_age_s:
                    p.unlink()
            except OSError:
                continue
    except Exception as exc:  # pragma: no cover
        LOG.debug("state prune failed: %s", exc)


def _clip(value: Any, limit: int = RESULT_CLIP) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            value = str(value)
    return value[:limit]


def _log(event: str, payload: dict[str, Any]) -> None:
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event,
                                 **payload}, ensure_ascii=False) + "\n")
    except Exception:
        pass


# --------------------------------------------------------------------------
# Hooks
# --------------------------------------------------------------------------

def on_pre_llm_call(**kwargs: Any) -> Optional[dict[str, str]]:
    try:
        if os.environ.get("PROVE_DONE_CN_DEBUG"):
            _log("pre_llm_call-debug", {"session": _safe(str(kwargs.get("session_id") or "")),
                                        "pid": os.getpid(), "parent": kwargs.get("parent_session_id"),
                                        "enabled": _enabled(), "rules": getattr(rules, "__file__", "?")})
        if not _enabled():
            return None
        session_id = str(kwargs.get("session_id") or "")
        if not session_id or kwargs.get("parent_session_id"):
            if session_id:
                _CHILD_SESSIONS.add(session_id)
            return None                      # subagent child: no nested gating

        prev = _load(session_id)
        leftover = prev.get("unbacked") or []
        _prune_states()

        _save(session_id, {"started": time.time(),
                           "turn_id": kwargs.get("turn_id"),
                           "calls": [], "unbacked": []})

        if leftover:
            sample = "；".join(f"「{item}」" for item in leftover[:3])
            return {"context": (
                f"【证据门·上一轮遗留】上一轮有 {len(leftover)} 条断言没有对应取证：{sample}。"
                "本轮若仍要复述这些结论，先跑一条能证明它的命令，或明确标成「推断」。"
            )}
        return None
    except Exception as exc:  # pragma: no cover
        LOG.debug("pre_llm_call failed: %s", exc)
        return None


def on_post_tool_call(**kwargs: Any) -> None:
    try:
        if not _enabled():
            return
        session_id = str(kwargs.get("session_id") or "")
        if not session_id or kwargs.get("parent_session_id"):
            return
        state = _load(session_id)
        if not state:
            return
        calls = state.setdefault("calls", [])
        if len(calls) >= MAX_CALLS:
            return
        calls.append({
            "tool": kwargs.get("tool_name"),
            "text": _clip(kwargs.get("args")) + "\n" + _clip(kwargs.get("result")),
        })
        _save(session_id, state)
    except Exception as exc:  # pragma: no cover
        LOG.debug("post_tool_call failed: %s", exc)


def on_transform_llm_output(response_text: str = "", session_id: str = "", **kwargs: Any) -> Optional[str]:
    try:
        if not _enabled() or not response_text:
            return None
        if session_id and session_id in _CHILD_SESSIONS:
            return None                      # delegated child: parent aggregates
        state = _load(session_id)
        calls = state.get("calls") or []

        verdict = rules.judge(response_text, calls)
        if os.environ.get("PROVE_DONE_CN_DEBUG"):
            _log("transform-debug", {"session": _safe(session_id), "level": verdict.level,
                                     "claims": len(verdict.claims), "calls": len(calls),
                                     "rules": getattr(rules, "__file__", "?"),
                                     "sentences": [c.sentence[:120] for c in verdict.claims]})
        if verdict.level == "none":
            if state:
                state["unbacked"] = []
                _save(session_id, state)
            return None

        rewritten = rules.apply_gate(response_text, verdict)
        unbacked = [c.sentence[:70] for c in verdict.unbacked]
        if state:
            state["unbacked"] = unbacked
            _save(session_id, state)
        _log("transform", {"session": _safe(session_id), "level": verdict.level,
                           "unbacked": unbacked, "calls": len(calls)})
        return rewritten if rewritten != response_text else None
    except Exception as exc:  # pragma: no cover
        LOG.warning("transform_llm_output failed: %s", exc)
        return None


def on_pre_verify(final_response: str = "", attempt: int = 0, session_id: str = "",
                  **kwargs: Any) -> Optional[dict[str, str]]:
    try:
        if not _enabled() or not final_response or attempt:
            return None
        state = _load(session_id)
        verdict = rules.judge(final_response, state.get("calls") or [])
        if not verdict.unbacked:
            return None
        subs = "、".join(s for c in verdict.unbacked for s in c.subjects[:2])[:120]
        _log("pre_verify", {"session": _safe(session_id), "unbacked": len(verdict.unbacked)})
        return {"action": "continue", "message": (
            f"你的答复里有 {len(verdict.unbacked)} 条完成/不存在类断言没有对应取证"
            f"（{subs}）。先跑一条针对它的命令并读输出，再决定怎么说。"
        )}
    except Exception as exc:  # pragma: no cover
        LOG.debug("pre_verify failed: %s", exc)
        return None


def register(ctx: Any) -> None:
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("post_tool_call", on_post_tool_call)
    ctx.register_hook("transform_llm_output", on_transform_llm_output)
    ctx.register_hook("pre_verify", on_pre_verify)
