# DreamMem：本地长期记忆系统

DreamMem 是一个**本地优先、文件存储、可审查 Dreaming** 的 Agent 长期记忆系统。它实现了原始会话、证据笔记、主题 wiki、注入索引四层结构，并提供检索、候选整理、差异审查、版本快照和回滚。

本项目受 Anthropic [《The components of agent memory》](https://www.anthropic.com/research/components-of-agent-memory)启发，是独立实现，与 Anthropic 无隶属关系，也不是 Claude Code 内部代码的复刻。

[English README](README.md) · [DSH 插件](plugins/dsh/README.md) · [贡献指南](CONTRIBUTING.md) · [MIT 许可证](LICENSE)

**DeepSeek Harness 接入：** 原生 [DSH 插件](plugins/dsh/README.md)提供记忆工具、有界上下文注入、会话幂等回写和候选 Dreaming；应用与回滚仍由人工 CLI 控制。

## 核心原则

```text
只追加的原始会话 ─┐
                  ├─> 整理器 ─> 候选区 ─> diff ─> 应用或丢弃
现有记忆笔记 ─────┘                            │
                                               └─> 版本快照与回滚
```

- **正式记忆不被 Dreaming 直接修改**：先写入 `staging/`，明确执行 `apply` 后才生效。
- **新模型记忆必须提供证据**：引用真实存在的 `session-id:event-id`，否则整个候选失败。
- **旧记忆不静默删除**：错误或过时的内容标记为 `superseded`，仍可审计。
- **回滚不抹掉历史**：恢复旧快照时生成一个新版本。
- **注入上下文有硬上限**：`MEMORY.md` 最多 200 行、25 KiB，完整内容通过检索按需加载。
- **完全本地、零运行时依赖**：Markdown + JSONL + SQLite，不强绑模型厂商或向量数据库。

## 安装

需要 Python 3.11 或更新版本。

```bash
cd dreammem
python3 -m pip install -e .
dreammem init
```

不安装也可以：

```bash
PYTHONPATH=src python3 -m dreammem --root .dreammem init
```

默认存储目录是当前目录下的 `.dreammem`，可以通过 `--root` 或 `DREAMMEM_HOME` 修改。

## 完整流程

```bash
# 记录原始事件；--remember 显式标记为候选记忆
dreammem log "项目测试统一使用 pytest。" \
  --session demo --role user --remember --topic testing --kind rule

# 工具输出作为证据保存，但工具不能靠文本前缀自行写入长期记忆
dreammem log "pytest tests -q 通过。" \
  --session demo --role tool --tool-name bash

# 默认离线整理器：提取显式标记、去重、生成主题 wiki
dreammem dream --provider heuristic --session demo

# 检查候选差异，再决定应用或丢弃
dreammem diff <dream-id>
dreammem apply <dream-id>
# dreammem discard <dream-id>

# 检索与完整性检查
dreammem recall "pytest" --show
dreammem doctor
```

安装后可运行 `sh examples/demo.sh /tmp/dreammem-demo` 查看示例。

脚本中可使用纯 JSON 输出：

```bash
job="$(dreammem dream --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
```

## 直接写记忆

```bash
dreammem remember "这个仓库使用 pnpm。" \
  --kind rule --topic tooling --status confirmed --tag javascript
```

类型包括 `fact`、`preference`、`decision`、`rule`、`failure`、`reference`。状态包括 `confirmed`、`unverified`、`superseded`。

手工记忆可以不附证据；模型生成的新记忆必须附证据。关联已有事件：

```bash
dreammem remember "这个仓库使用 pnpm。" \
  --kind rule --status confirmed --session demo --evidence demo:<event-id>
```

不存在的证据会被拒绝。注意：**证据只能证明某段文字出现过，不能证明内容真实。** 使用前仍要根据当前代码和环境验证。

## 三种整理器

### 1. Heuristic（默认）

完全离线、结果可重复，只负责：

- 提取 `--remember` 标记的事件；
- 识别用户/系统事件中的 `/remember`、`记住：` 前缀；
- 对规范化后的相同内容去重，旧条目进入 `superseded`；
- 生成带来源链接的主题 wiki。

它**不做语义理解，也不会智能纠错**。工具事件即使包含“记住：”也不会被自动提取，降低提示注入风险。

### 2. Ollama（本地模型语义整理）

```bash
dreammem dream --provider ollama --model <本地模型> \
  --session demo --instructions "优先保留经过验证的项目规则，标记过期命令。"
```

默认连接 `http://127.0.0.1:11434`，可用 `--url` 修改。无效 JSON、不安全路径、伪造证据和无证据的新笔记都会导致任务失败，正式记忆保持不变。模型输出仍然不受信任，必须检查 diff。

### 3. 外部命令（任意模型或 Agent）

```bash
dreammem dream --provider command \
  --command "python3 examples/command_dreamer.py"
```

适配器从 stdin 接收包含 `system_prompt`、`instructions`、`notes`、`transcripts` 的 JSON，并向 stdout 返回 `upserts` 和 `wiki`。完整协议见 [英文 README](README.md#external-command-bring-any-model-or-agent) 和 [示例](examples/command_dreamer.py)。

## 目录结构

```text
.dreammem/
├── memory/
│   ├── MEMORY.md
│   ├── notes/
│   └── wiki/
├── transcripts/       # 带 SHA-256 哈希链的 JSONL 原始事件
├── staging/           # 候选记忆、整理元数据和 proposal
├── versions/          # 每次正式变更后的完整快照
├── config.json
├── state.json
└── index.sqlite3
```

召回优先使用 SQLite FTS5；如果运行环境没有 FTS5，则使用子串匹配。中文检索也有子串兜底。

## 版本与回滚

```bash
dreammem versions
dreammem rollback v000003
dreammem status
```

候选会记录基准版本。如果整理后正式记忆又发生变化，`apply` 会拒绝过期候选，避免覆盖新写入。

## 当前边界

- 面向单用户本地场景，不是多租户服务。
- 会话和记忆是明文，需要像其他敏感文件一样保护目录。
- 默认去重不是语义去重。
- 证据校验不能替代事实校验；模型仍可能写出有证据但解释错误的内容。
- 尚未提供云同步、向量检索、自动定时和完整评测套件。

## 开发与测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
```

贡献时请保持 [CONTRIBUTING.md](CONTRIBUTING.md) 中的安全不变量，并为修复补充测试。

## 许可证

MIT，见 [LICENSE](LICENSE)。
