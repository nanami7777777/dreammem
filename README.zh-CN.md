# DreamMem

**本地优先、自动整理、可审计、可回滚的 Agent 长期记忆引擎。**

DreamMem 把原始会话、长期记忆和上下文注入分开管理：Agent 可以跨会话记住信息，人始终能查看它记住了什么、依据是什么，以及如何撤销。

[![Tests](https://github.com/nanami7777777/dreammem/actions/workflows/test.yml/badge.svg)](https://github.com/nanami7777777/dreammem/actions/workflows/test.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[English](README.md) · [核心特点](#核心特点) · [架构设计](#架构设计) · [快速开始](#快速开始) · [DSH 插件](plugins/dsh/README.md) · [贡献指南](CONTRIBUTING.md)

> 本项目受 Anthropic [《The components of agent memory》](https://www.anthropic.com/research/components-of-agent-memory)启发，是独立实现，与 Anthropic 无隶属关系，也不是 Claude Code 内部代码的复刻。自动准入与离线整理分层参考了 [EverOS](https://github.com/EverMind-AI/EverOS) 的公开设计（Apache-2.0），未直接复制其代码。

## 核心特点

- **自动且可审计的 Dreaming**：默认自动应用通过校验的整理结果并创建快照；使用 `--review` 可切换为 `diff → apply/discard` 的人工审查模式。
- **重要性与层级维护**：笔记带 `salience`，低于准入线的新笔记不会生效；启动索引按重要性、确认状态和更新时间排序。
- **证据可追溯与语义纠错**：新模型笔记必须引用真实的 `session-id:event-id`；修改现有笔记必须提供当前会话证据，模型可根据原始记录修正错误内容。
- **MemCell 边界**：原始事件先切成不可变的闭合 MemCell，尾部保持 pending；整理只读取闭合 cell，笔记记录支撑其证据的 cell。
- **四层记忆结构**：原始会话、证据笔记、主题 wiki、启动索引各自承担不同职责，不再把所有历史塞进一个不断膨胀的 `MEMORY.md`。
- **可恢复的版本历史**：每次正式变更都有完整快照；回滚会生成一个新版本，而不是删除历史。过期候选会被拒绝应用。
- **有界启动与 Agent 主动召回**：默认只自动注入 `MEMORY.md`（最多 200 行、25 KiB）。主 Agent 先搜索紧凑候选，再读取选中的笔记或 wiki、沿链接继续导航，并按需查看原始证据，而不是一次性接收所有检索全文。
- **混合来源的词法检索**：SQLite FTS5/BM25 同时检索笔记、wiki 和原始会话，并提供中文子串匹配兜底。Agentic 指主 Agent 控制检索循环，不把底层 FTS/LIKE 搜索包装成向量或语义检索。
- **跨会话与多轮整理**：一次 Dreaming 可运行 1～5 轮，保留现有 wiki 输入，生成跨会话综合笔记和自动维护的 wiki 索引。
- **本地、可移植、模型无关**：只使用 Markdown、JSONL 和 SQLite，Python 核心零运行时第三方依赖；支持确定性整理、本地 Ollama 和任意外部模型适配器。
- **防篡改审计与显式边界**：原始 JSONL 事件带 SHA-256 哈希链，`doctor` 检查哈希、证据、元数据和索引上限；证据与事实真实性始终分开处理。

## 架构设计

### 端到端流程

DreamMem 将「记录证据」「整理记忆」「策略校验」「注入上下文」拆成四条可独立检查的路径：

```mermaid
flowchart LR
    Host["Agent / CLI / DSH 插件"]
    Raw[("transcripts/<br/>原始事件 + 哈希链")]
    Cells[("memcells.sqlite3<br/>闭合 MemCell")]
    Consolidator["整理器<br/>Heuristic · Ollama · Command"]
    Staging["staging/<br/>候选记忆"]
    Review{"写入策略<br/>auto / review"}
    Live[("memory/<br/>notes + wiki")]
    Versions[("versions/<br/>完整快照")]
    Index["MEMORY.md<br/>有界启动索引"]
    Search["SQLite FTS5<br/>子串匹配兜底"]
    Context["Agent 上下文"]
    Rejected["候选不生效<br/>正式记忆不变"]

    Host -->|"记录事件"| Raw
    Raw -->|"pending 事件"| Cells
    Cells -->|"只读闭合 cell"| Consolidator
    Live -->|"现有记忆"| Consolidator
    Consolidator --> Staging --> Review
    Review -->|"auto：校验后应用"| Live
    Review -->|"review：diff + apply"| Live
    Review -->|"低分或 discard"| Rejected
    Live -->|"每次正式变更"| Versions
    Versions -->|"回滚为新版本"| Live
    Live --> Index -->|"启动注入"| Context
    Raw --> Search
    Live --> Search -->|"按需召回"| Context
```

关键不变量：

1. 原始会话只追加，整理器不会修改原始证据。
2. 原始事件在整理前先切成不可变 MemCell，只整理已闭合的 cell；尾部 pending 事件还不算证据。
3. 整理器只能写候选区；模型输出必须经过存储层校验和写入策略，不能直接写正式记忆。
4. 新模型笔记必须通过证据、至少一个闭合 MemCell 和 `salience` 准入校验，工具输出不能靠文本前缀自行提升为长期记忆。
5. 自动和人工 `apply` 都检查候选的基准版本，避免覆盖整理期间产生的新变更。
6. 空变更不生成新版本；每次实际生效的变更都可查看 diff 并回滚。
7. 启动注入只包含有界索引；完整记忆按需召回，并作为不受信任上下文处理。

### 四层记忆

| 层级 | 存储位置 | 职责 |
| --- | --- | --- |
| 原始证据 | `transcripts/<session-id>.jsonl` | 保存用户、助手、系统和工具事件，提供可审计、可直接检索的来源记录 |
| 记忆笔记 | `memory/notes/<topic>/<note-id>.md` | 保存事实、偏好、决策、规则、失败和参考资料，并记录状态、重要性与证据 |
| 主题知识 | `memory/wiki/<topic>.md` | 按主题组织笔记和来源链接，形成可阅读的长期知识 |
| 注入索引 | `memory/MEMORY.md` | 提供每次启动加载的小型导航，而不是完整记忆副本 |

SQLite 只承担检索索引职责，不替代上述可审计文件。笔记采用 JSON-valued YAML front matter，既是可读的 Markdown，也无需引入 YAML 依赖即可解析。

### MemCell 边界

直接从只追加的原始日志里总结，会遇到一个结构性问题：最新事件还在产生，基于它写出的笔记很容易被下一条消息推翻。所以 DreamMem 先把会话切成 **MemCell**，整理只读取已闭合的 cell。MemCell 是证据切片，不是记忆：它不可变，每条事件只归属一个 cell，并记录自己为什么被切在这里。

```text
transcripts/<session>.jsonl   只追加、带哈希链
        │
        │  尚未进入 ledger 的事件
        ▼
  边界检测器 ──► Cuts(ends, tail_start)
        │                       │
        │ ends                  │ tail
        ▼                       ▼
   闭合 MemCell ──────────► pending 缓冲区
   （不可变、带哈希）        （还不算证据）
        │
        ▼
      dream()  ──► 带 memcell_ids 的笔记
```

默认检测器是确定性的、按轮次切分：

| 规则 | `cut_reason` | 行为 |
| --- | --- | --- |
| cell 里已有用户消息和助手/工具活动后，又来一条新的直接用户消息 | `user-turn` | 关闭当前 cell，开新 cell |
| 连续的用户消息 | — | 不切，避免把一次任务拆成碎片 |
| cell 达到 40 条事件 | `event-limit` | 硬上限 |
| cell 达到 24000 字符 | `char-limit` | 硬上限 |
| `final=True`（`dream`、`segment --final`、DSH 空闲落盘） | `final` | 关闭尾部 |

最后一次切分之后的内容留作 `tail`。tail 刻意**不算**证据：`dream` 以 `final=True` 运行，所以整理前会话一定已经完整闭合；而交互式的 `segment` 不加 `--final`，让进行中的会话继续累积，不会提前冻结一个还没结束的 turn。

每个闭合 cell 写入 `memcells.sqlite3`，`mc_` 标识由事件集合确定性推导，因此重复切分不会产生重复 cell，重发的消息也不会被切两次。笔记带 `memcell_ids`，存储层会校验声明的每个 cell 要么被笔记证据支撑、要么由产生该笔记的事件继承下来——模型不能把笔记挂到一段无关的会话切片上。

边界检测是一个协议（`BoundaryOperator`），语义化、模型驱动的切分器可以直接替换确定性实现，而不必改动存储层。目前只提供确定性实现。

### 主 Agent 渐进式召回

默认召回由主 Agent 自己控制，不要求额外的 Memory Agent，也不再把搜索全文一次性塞入上下文：

```text
有界 MEMORY.md 索引
  → recall(query)：获取紧凑候选
  → read(wiki/... 或 notes/...)：读取完整页面、链接和证据引用
  → read(linked page)：需要时沿链接继续阅读
  → evidence(session:event)：查看目标事件附近的原始会话
  → 改写 query 继续搜索，或在证据充分后停止
```

`dreammem recall` 默认只返回摘要，`--show` 保留旧的完整正文行为。`dreammem read` 只允许读取 `MEMORY.md`、`notes/**/*.md` 和 `wiki/**/*.md`；`dreammem evidence` 接受 `session-id:event-id` 或 `transcripts/session.jsonl#event-id`。页面和证据窗口都有字符预算，路径穿越和符号链接逃逸会被拒绝，读取操作不会改变记忆版本号。

这里实现的是**词法搜索之上的 Agentic 导航**，不是向量检索：FTS5/BM25 和子串匹配负责找候选，主 Agent 负责决定读什么、是否沿链接继续，以及证据是否足够。

### 模块划分

| 模块 | 职责 |
| --- | --- |
| [`src/dreammem/models.py`](src/dreammem/models.py) | 笔记、MemCell、候选和召回结果的数据模型与序列化 |
| [`src/dreammem/boundary.py`](src/dreammem/boundary.py) | 确定性的按轮次 MemCell 切分，以及 `BoundaryOperator` 协议 |
| [`src/dreammem/store.py`](src/dreammem/store.py) | 原始事件、MemCell ledger、候选隔离、证据校验、有界页面/证据读取、版本、应用和回滚 |
| [`src/dreammem/consolidate.py`](src/dreammem/consolidate.py) | Heuristic、Ollama 和外部命令整理器 |
| [`src/dreammem/index.py`](src/dreammem/index.py) | 有界 `MEMORY.md`、FTS5 索引与子串召回 |
| [`src/dreammem/cli.py`](src/dreammem/cli.py) | 面向人和宿主集成的命令行接口 |
| [`src/dreammem/learning.py`](src/dreammem/learning.py) | 预留的验证器驱动学习闭环接口；当前仅定义契约和 TODO |
| [`plugins/dsh/`](plugins/dsh/) | DSH 工具注册、上下文注入、会话回写和空闲自动整理 |

## 快速开始

需要 Python 3.11 或更新版本，无运行时第三方依赖。

### 安装

```bash
git clone https://github.com/nanami7777777/dreammem.git
cd dreammem
python3 -m pip install -e .
dreammem init
```

不安装也可以运行：

```bash
PYTHONPATH=src python3 -m dreammem --root .dreammem init
```

默认存储目录是当前目录下的 `.dreammem`，可通过 `--root` 或 `DREAMMEM_HOME` 修改。

### 跑通一次完整记忆流转

```bash
# 1. 保存原始事件；--remember 显式标记为候选记忆
dreammem log "项目测试统一使用 pytest。" \
  --session demo --role user --remember --topic testing --kind rule

# 2. 工具输出作为证据保存，但不能自行提升为长期记忆
dreammem log "pytest tests -q 通过。" \
  --session demo --role tool --tool-name bash

# 3. 先把原始事件切成闭合 MemCell，再整理
dreammem segment --session demo --final
dreammem memcells --session demo
dreammem dream --provider heuristic --session demo

# 4. 随时查看本次变更，包括自动应用的 Dream
dreammem diff <dream-id>

# 5. 搜索紧凑候选，再只读取选中的 wiki 页面
dreammem recall "pytest"
dreammem read wiki/testing.md

# 6. 查看证据目标事件及其前后原始上下文
dreammem evidence demo:<event-id> --before 2 --after 2

# 7. 检查哈希、证据、元数据和索引上限
dreammem doctor

# 可选：改为只生成候选，人工审查后再应用
dreammem dream --review
dreammem diff <dream-id>
dreammem apply <dream-id>
# dreammem discard <dream-id>
```

安装后可运行 `sh examples/demo.sh /tmp/dreammem-demo` 查看完整示例。脚本需要机器可读输出时：

```bash
job="$(dreammem dream --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
dreammem diff "$job"
```

## 接入 DeepSeek Harness

原生 [DSH 插件](plugins/dsh/README.md)提供：

- 五个工具：`dreammem_recall`、`dreammem_read`、`dreammem_evidence`、`dreammem_remember`、`dreammem_dream`；
- 通过 `agent/pre-step` 每会话只注入一次有界 `MEMORY.md`，并提供主 Agent 渐进式主动召回指引；
- 紧凑候选搜索、完整笔记/wiki 读取、链接导航和有界原始证据窗口；
- 可选 `autoRecall: true` 兼容模式，按新的直接用户消息自动注入完整相关记忆；
- 会话进入 `idle` 时回写用户、助手和工具事件，并通过外部事件 ID 避免重复写入；
- 回写后先切成闭合 MemCell，再在整理时只读这些 cell；重复空闲通知不会重复切分或重复整理；
- `dreammem_dream run` 自动应用校验通过的变更，`propose` 创建人工候选；版本回滚仍只由人工 CLI 控制。

```bash
dsh plugin --profile web add "github:nanami7777777/dreammem#path:/plugins/dsh"
```

完整配置、本地开发安装和验收范围见 [DSH 插件文档](plugins/dsh/README.md)。当前已通过真实 DSH 包、模拟生命周期和真实 DreamMem CLI 的集成测试；Web/Desktop UI 真机验收尚未完成。

## 整理器

| Provider | 适用场景 | 行为边界 |
| --- | --- | --- |
| `heuristic` | 默认、离线、可重复的整理 | 只提取显式标记，不做语义理解 |
| `ollama` | 使用本地模型纠错、综合和整理 | 模型输出仍需证据与准入校验；人工审查可选 |
| `command` | 接入任意模型、Agent 或自定义管线 | 通过 stdin/stdout JSON 协议交换数据 |

### Heuristic：确定性的离线整理

默认整理器只负责：

- 提取 `--remember` 标记的事件；
- 识别用户或系统事件中的 `/remember`、`记住：` 前缀；
- 对规范化后的相同内容去重，并将被替代条目标记为 `superseded`；
- 生成带来源链接的主题 wiki。

工具事件即使包含“记住：”也不会被自动提取，以降低提示注入风险。它不声称能够智能纠错或进行语义去重。

### Ollama：本地模型语义整理

```bash
dreammem dream --provider ollama --model <本地模型> \
  --session demo --instructions "优先保留经过验证的项目规则，标记过期命令。"
```

默认连接 `http://127.0.0.1:11434`，可用 `--url` 修改。模型会评估未来用途、根据原始记录修正笔记，并寻找有证据的跨会话模式。无效 JSON、不安全路径、伪造证据和无证据的新笔记都会导致任务失败，正式记忆保持不变。

使用 `--passes 2` 让整理器读取上一轮生成的笔记和 wiki，再补缺或修正；连续一轮没有变化会提前停止。`--min-salience` 控制新笔记准入线。语义纠错仍取决于模型能力，证据校验只验证引用存在，不证明修改正确。

### External Command：接入任意模型或 Agent

```bash
dreammem dream --provider command \
  --command "python3 examples/command_dreamer.py"
```

适配器从 stdin 接收包含 `system_prompt`、`instructions`、`notes`、`memcells`、当前 `wiki` 的 JSON，并向 stdout 返回 `upserts` 和 `wiki`。`memcells` 只包含闭合 cell，每项带有 `id`、`session_id`、`cut_reason` 和 `events`。多轮模式下，每轮都会收到上一轮更新后的状态。

<details>
<summary>查看外部命令返回格式</summary>

```json
{
  "upserts": [
    {
      "kind": "rule",
      "topic": "testing",
      "status": "confirmed",
      "salience": 0.9,
      "content": "Run tests with pytest.",
      "session_ids": ["demo"],
      "evidence": ["demo:evt_..."],
      "memcell_ids": ["mc_..."],
      "supersedes": []
    }
  ],
  "wiki": [{"path": "testing.md", "content": "# Testing\n..."}]
}
```

已有笔记携带 `id` 时表示更新；省略 `id` 会创建新笔记，因此必须提供有效证据和闭合 MemCell。`memcell_ids` 可以省略——DreamMem 会从 `evidence` 推导——但如果声明的 cell 不被其证据支撑，整个候选会被拒绝。完整适配器见 [`examples/command_dreamer.py`](examples/command_dreamer.py)。

</details>

## 直接写入与证据

```bash
dreammem remember "这个仓库使用 pnpm。" \
  --kind rule --topic tooling --status confirmed --tag javascript
```

类型包括 `fact`、`preference`、`decision`、`rule`、`failure`、`reference`。状态包括 `confirmed`、`unverified`、`superseded`。`--salience 0.9` 可设置索引优先级，默认直接写入为 `1.0`。被替代的笔记仍保留在磁盘上供审计，但不再进入召回和启动索引。

手工记忆可以不附证据；模型生成的新记忆必须附证据。如果引用的事件属于某个闭合 MemCell，笔记会自动继承该 cell。关联已有事件：

```bash
dreammem remember "这个仓库使用 pnpm。" \
  --kind rule --status confirmed --session demo --evidence demo:<event-id>
```

不存在的证据会被拒绝。**证据只能证明某段文字出现过，不能证明内容真实。** 使用前仍需根据当前代码和环境验证。

## 存储布局

```text
.dreammem/
├── config.json
├── state.json
├── index.sqlite3
├── memcells.sqlite3
├── memory/
│   ├── MEMORY.md
│   ├── notes/<topic>/<note-id>.md
│   └── wiki/<topic>.md
├── transcripts/<session-id>.jsonl
├── staging/<dream-id>/
│   ├── job.json
│   ├── proposal.json
│   └── candidate/
└── versions/v000001/ ... vNNNNNN/
```

`memcells.sqlite3` 是 ledger：`memcells` 记录每个闭合 cell 的会话、时间范围、切分原因、事件数和内容哈希；`memcell_events` 把每条事件映射到唯一 cell，这也是 DreamMem 判断哪些事件仍处于 pending 的依据。

```bash
dreammem segment                        # 切分所有会话，尾部保持未闭合
dreammem segment --session demo --final # 同时关闭尾部
dreammem memcells --session demo        # 列出闭合 cell
dreammem status                         # MemCell 与 pending 事件计数
```

切分是幂等的：同一批事件总是生成相同的 `mc_` 标识，重复运行不会新增。`dream` 会先以 `final=True` 切分再整理，因此正常整理不会读到一个未完成的 turn。

## 版本与回滚

```bash
dreammem versions
dreammem rollback v000003
dreammem status
```

候选会记录基准版本。如果整理后正式记忆又发生变化，`apply` 会拒绝过期候选，避免覆盖新写入。回滚同样生成新版本，因此恢复操作本身也可审计。

## 安全与当前边界

- 面向单用户本地场景，不是多租户服务。
- 会话和记忆以明文保存，需要像其他敏感文件一样保护存储目录。
- 证据校验不能替代事实校验；模型仍可能生成有来源但解释错误的内容。
- 整理模型可能受到提示注入影响。候选隔离、证据与准入校验、版本快照用于降低风险；敏感项目应启用 `--review`，而不是信任自动纠错结果。
- 自动应用代表流程自动化，不代表事实正确。发现污染后应通过版本回滚恢复。
- 默认去重只进行空白和大小写规范化后的精确匹配，不是语义去重。
- `learning.py` 目前只有学习闭环契约和 TODO，尚未实现自主假设验证。
- MemCell 边界目前是确定性的轮次/固定上限切分；`BoundaryOperator` 是留给语义化切分器的扩展点，尚未实现。
- 尚未提供云同步、向量检索、定时调度和完整记忆效果评测。

## 开发与测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests

npm ci --prefix plugins/dsh
DREAMMEM_TEST_COMMAND=dreammem npm test --prefix plugins/dsh
npm pack ./plugins/dsh --dry-run
```

贡献时请保持 [CONTRIBUTING.md](CONTRIBUTING.md) 中的安全不变量，并为修复补充测试。

## 许可证

MIT，见 [LICENSE](LICENSE)。
