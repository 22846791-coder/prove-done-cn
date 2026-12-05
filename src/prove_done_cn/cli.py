"""Command line front end.

    prove-done-cn demo
    prove-done-cn check --reply reply.txt [--log turn.json] [--json]
    cat reply.txt | prove-done-cn check

Exit codes: 0 = no unbacked claims, 1 = unbacked claims found, 2 = usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .rules import MARKER, judge, render_gate_block


DEMO_TURNS: Sequence[tuple[str, str, list[dict[str, Any]]]] = (
    (
        "假的完成声明（本回合只跑了无关命令）",
        "已删除 ~/projects/demo/cache 里的旧权重，回收 21 GB。",
        [{"tool": "terminal", "text": "$ df -h\n/dev/disk3s1 460Gi 201Gi 231Gi 47% /System/Volumes/Data"}],
    ),
    (
        "真的完成声明（本回合有对应取证）",
        "已删除 ~/projects/demo/cache 里的旧权重，回收 21 GB。",
        [{"tool": "terminal",
          "text": "$ du -sh ~/projects/demo/cache\n21G\t/Users/me/projects/demo/cache\n$ rm -rf ~/projects/demo/cache"}],
    ),
    (
        "负存在性断言（零工具调用）",
        "这个项目的测试覆盖率是空的，一条用例都没有。",
        [],
    ),
    (
        "正常汇报，不该触发",
        "可用空间 231 GB，占用率 47%。要不要先备份一下？",
        [{"tool": "terminal", "text": "$ df -h\n/dev/disk3s1 460Gi 201Gi 231Gi 47%"}],
    ),
)


def _load_turn(path: Path) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = raw.get("calls") or raw.get("tool_log") or []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str):
            out.append({"text": item})
        elif isinstance(item, dict):
            text = item.get("text")
            if text is None:
                text = f"{item.get('args', '')}\n{item.get('result', '')}"
            out.append({"tool": item.get("tool") or item.get("tool_name"), "text": str(text)})
    return out


def _run_check(reply: str, calls: list[dict[str, Any]], as_json: bool) -> int:
    verdict = judge(reply, calls)
    if as_json:
        print(json.dumps({
            "level": verdict.level,
            "tool_calls": verdict.tool_calls,
            "claims": [
                {"sentence": c.sentence, "kind": c.kind, "subjects": c.subjects,
                 "backed": c not in verdict.unbacked and c not in verdict.generic}
                for c in verdict.claims
            ],
            "unbacked": [c.sentence for c in verdict.unbacked],
            "generic": [c.sentence for c in verdict.generic],
        }, ensure_ascii=False, indent=2))
    else:
        if verdict.level == "none":
            print(f"OK  本回合 {len(verdict.claims)} 条状态断言，全部有取证或无需取证。")
        else:
            print(f"{verdict.level.upper()}  本回合工具调用 {verdict.tool_calls} 次。")
            block = render_gate_block(verdict)
            print(block or "")
    return 1 if verdict.level == "warn" else 0


def _run_demo() -> int:
    for title, reply, calls in DEMO_TURNS:
        verdict = judge(reply, calls)
        print("=" * 68)
        print(f"# {title}")
        print(f"  回复：{reply}")
        print(f"  工具日志：{len(calls)} 条")
        print(f"  判定：{verdict.level}")
        block = render_gate_block(verdict)
        if block:
            print(block)
        print()
    print("=" * 68)
    print(f"门标记：{MARKER}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prove-done-cn", description=__doc__)
    sub = parser.add_subparsers(dest="cmd")

    check = sub.add_parser("check", help="judge one reply against one turn's tool log")
    check.add_argument("--reply", type=Path, help="reply text file; omit to read stdin")
    check.add_argument("--log", type=Path, help="JSON file: list of {tool, text} or plain strings")
    check.add_argument("--json", action="store_true", help="machine readable output")

    sub.add_parser("demo", help="run the built-in examples")

    args = parser.parse_args(argv)

    if args.cmd == "demo":
        return _run_demo()
    if args.cmd == "check":
        if args.reply:
            reply = args.reply.read_text(encoding="utf-8")
        else:
            reply = sys.stdin.read()
        calls = _load_turn(args.log) if args.log else []
        return _run_check(reply, calls, args.json)

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
