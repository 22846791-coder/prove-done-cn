# prove-done-cn

[![test](https://github.com/22846791-coder/prove-done-cn/actions/workflows/test.yml/badge.svg)](https://github.com/22846791-coder/prove-done-cn/actions/workflows/test.yml)

**中文回复里的「已删除 / 不存在 / 已完成」，本回合一次工具都没跑过，它就能给你标出来。**

一个纯正则的检测器，约 300 行，无依赖、无模型调用、26 KB 正文判定 10 ms。
可以单独当 CLI 用，也可以挂进 Agent 运行时当刹车。

> An evidence gate for Chinese completion claims. Feed it an agent's reply plus
> the tool calls made during that turn; it flags sentences asserting that
> something was done, deleted, or never existed with nothing in the log to
> back them up. Regex only — no model, no network, ~10 ms per reply.

---

## 它解决什么问题

Agent 用中文汇报时，最危险的不是胡说八道，是**听起来完全正确的状态断言**：

```
已删除 ~/projects/demo/cache 里的旧权重，回收 21 GB。
这个目录已经清干净了。
这个 hook 还没生效。
照片库是零备份。
```

每一句都可能是真的，也可能只是模型觉得"应该已经这样了"。
人没法从语气上分辨，代价却很实在——按错的结论去决策，白花的钱和功夫收不回来。

现有的开源门（如 `claude-prove-done`）触发词全是英文：
`done` / `doesn't exist` / `no tests`。中文输出一句都匹配不上。
这个项目补的就是这一层。

## 它怎么判

一句话拆成三步：

1. **是不是断言**——完成类（已删除/已修复/已清理）、负存在性（不存在/零备份/未生效）、
   把一个估算区间当结论（"释放 5.6–9 GB"）、把上一轮的记忆当本轮的证据（"我刚查过"）。
   疑问句、意图句（"准备删除"）、引述、假设、拒念、自我标注（"未核验/推断"）全部放行。
2. **主体是谁**——从这句话里抽路径、文件名、反引号内容、带单位的数字、拉丁标识符。
3. **本回合有没有碰过它**——拿主体回查这一轮的工具调用入参和结果。一个都没出现过 → 标红。

粒度是**相关性**，不是充分性：跑过一次 `ls` 就算覆盖了关于这个目录的断言。
再往上一层"证据够不够"的判断，正则做不了，也不该假装能做。

## 用法

### CLI

```bash
pip install -e .
prove-done-cn demo                       # 四个内置例子，30 秒看懂
prove-done-cn check --reply reply.txt --log turn.json
cat reply.txt | prove-done-cn check      # 没有 --log 就按零工具调用判
```

`turn.json` 是这一轮的工具调用记录，形状很松：

```json
[
  {"tool": "terminal", "text": "$ du -sh ~/projects/demo/cache\n21G\t/Users/me/projects/demo"},
  {"tool": "read_file", "text": "read config.yaml -> port: 8080"}
]
```

纯字符串数组也认。`--json` 输出机器可读结果，退出码 `1` 表示有未取证断言。

### 当库用

```python
from prove_done_cn import judge, apply_gate

verdict = judge(reply_text, tool_log)
if verdict.level == "warn":
    reply_text = apply_gate(reply_text, verdict)   # 只追加注记，不改写原文
```

`apply_gate` 是幂等的：带标记的文本再传进来不会被追加第二次。

### 挂进 Hermes Agent

`src/prove_done_cn/hermes_plugin.py` 是运行时适配层，把上面这套接到 Hermes 的
hook 面：回合开始开日志、每次工具调用记一笔、投递前判定、改代码的回合里打回一次。

```bash
DEST=~/.hermes/plugins/prove-done-cn
mkdir -p "$DEST"
cp src/prove_done_cn/hermes_plugin.py "$DEST/__init__.py"
cp src/prove_done_cn/rules.py          "$DEST/rules.py"
cp hermes/plugin.yaml                  "$DEST/plugin.yaml"
hermes plugins validate "$DEST"
```

装完要**在独立终端重启 gateway**——`plugins disable/enable` 只 reload 模块，
已经 wire 到平台的 hook 不刷新。判定日志用 `PROVE_DONE_CN_DEBUG=1` 打开，
落在 `~/.hermes/logs/prove-done-cn.jsonl`。

其他 Agent 框架（LangGraph、AutoGen、自建 loop）照同样的四步接：
**开日志 → 记调用 → 投递前判 → 有疑就打回**。核心只有 `rules.py`，它不依赖任何框架。

## 实测开销

| 场景 | 耗时 |
|---|---|
| 16.7 KB 正文 | 4.3 ms |
| 27.7 KB 代码围栏 | 1.0 ms |

（Python 3.9 单核，20 次取均值。代码围栏更快，因为扫描前整块被抹掉了。）

代码围栏、行内代码、引用行在扫描前就被抹掉——写在代码块里的"已删除"不是断言。

## 它不做什么

- **不判知识性幻觉**。编引用、编版本号、编 API，那是检索核实的事，正则管不了。
- **不判证据是否充分**。它只问"碰没碰过这个主体"。
- **不改写模型的句子**。只在末尾追加一段注记，让人自己看。
- **不追求零误报**。误报比漏报贵：多报一次，人就得逐条分辨。

## 误报怎么调

词表全在 `src/prove_done_cn/rules.py`，六张表：

| 名称 | 作用 |
|---|---|
| `_TRIGGERS` | 触发断言的正则，`(kind, pattern)` 列表 |
| `_INTENT` | 前置意图词（要/准备/如果…），命中则不算断言 |
| `_QUOTE_CONTEXT` | 引述、拒念、假设语境，整句跳过 |
| `_SELF_FLAG` | 自我标注（未核验/推断/估计），整句跳过 |
| `_NOT_A_CLAIM` | 口语否定（没有问题/没问题） |
| `_SUBJECT_PATTERNS` | 主体抽取，顺序即优先级 |

改完跑 `pytest -q`，再拿自己真实的对话记录过一遍——测试用例只能证明改对了这一个形状。

## 使用与贡献

业余时间维护的个人项目，**不接受赞助、不接商业合作**。Issue 和 PR 欢迎。

## 来源

思路来自 [xiaogeli/claude-prove-done](https://github.com/xiaogeli/claude-prove-done)（MIT）的
Stop-hook 完成声明门。中文触发词、主体抽取、判定模型是独立实现，代码没有拷贝。

The trigger-vocabulary approach is inspired by xiaogeli/claude-prove-done (MIT).
No source code is copied from it; the Chinese phrase patterns, subject extraction
and verdict model here are an independent implementation.

MIT License.
