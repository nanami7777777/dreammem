# DreamMem for DeepSeek Harness

把 DreamMem 的本地长期记忆接入 **DeepSeek Harness（DSH）0.2.x**：有界索引注入、按需召回、证据化写入、会话回写，以及默认自动生效、可切换人工审查的 Dreaming。

插件本身是纯 ESM JavaScript，无构建步骤。记忆存储和检索仍由本地 `dreammem` Python CLI 提供，不在 TypeScript 中复制另一套实现。

## 能力

| DSH 接入点 | 行为 |
| --- | --- |
| `dreammem_remember` 工具 | 保存长期记忆；先写一条工具来源事件，再把它作为笔记证据 |
| `dreammem_recall` 工具 | 使用 DreamMem 的 FTS5/子串检索读取笔记、wiki 和原始会话 |
| `dreammem_dream` 工具 | `run` 自动应用校验通过的变更；`propose` 创建人工候选；另支持 `diff`、`discard` |
| `agent/pre-step` | 每会话注入一次 `MEMORY.md`，按当前直接用户消息追加相关记忆 |
| `agent/status = idle` | 回写用户、助手、工具调用和工具结果，外部事件 ID 保证幂等；新事件到达后自动整理 |

**不提供独立的 Agent `apply` 或 `rollback` 工具。** 自动应用必须经过 DreamMem 的证据、准入和基准版本校验并生成快照；`rollback` 始终只通过人工 CLI 执行。

## 前置条件

- DSH `>=0.2.0-rc.1 <0.3.0-0`
- Node.js 22.19+；当前开发依赖使用 DSH `0.2.3-alpha.3` 和 Cordis `4.2.0-alpha.2`
- Python 3.11+
- 本仓库安装后的 `dreammem` 命令

```bash
python3 -m pip install -e /绝对路径/dreammem
dreammem --version
```

## 安装

### 方式一：本地开发接入（推荐先这样验证）

```bash
dsh plugin --profile web add "link:/绝对路径/dreammem/plugins/dsh"
```

重启 DSH Web。`link:` 使用本地源码，修改插件后重启即可生效；如果修改了依赖，需要重新安装。

### 方式二：从 GitHub 子目录安装

在 DSH 的插件管理页面选择添加 Git/repository 源，填写：

```text
github:nanami7777777/dreammem#path:/plugins/dsh
```

需要可复现安装时，使用完整提交 SHA：

```text
github:nanami7777777/dreammem#<40-character-commit>&path:/plugins/dsh
```

支持 `path:` 的 DSH 版本也可以在 CLI 中使用同样的 Git 源。安装后重启对应 profile。

## 默认目录与共享记忆

默认每个 DSH 会话使用：

```text
<session-cwd>/.dreammem
```

如需跨项目共享，把插件配置中的 `root` 改为绝对路径：

```yaml
root: /绝对路径/shared-dreammem
```

也可以设置 `DREAMMEM_HOME`。优先级为：插件 `root` > `DREAMMEM_HOME` > 项目 `.dreammem`。

DSH 覆盖已有插件配置时，整个 `config` 块会被替换而不是深合并；手工覆盖 `id: dreammem` 时，请从 [`cordis.patch.yml`](cordis.patch.yml) 复制需要保留的全部字段。

## 配置

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `command` | `dreammem` | 本地 CLI 可执行文件 |
| `commandArgs` | `[]` | CLI 前置参数，例如 `['-m', 'dreammem']` 配合 `command: python3` |
| `root` | `""` | 固定共享目录；空值表示项目隔离 |
| `autoInit` | `true` | 自动初始化不存在的存储 |
| `injectIndex` | `true` | 每会话注入一次有界索引 |
| `autoRecall` | `true` | 按当前用户消息自动召回；同一路径每会话只注入一次 |
| `recallLimit` | `3` | 单次最多召回条数，范围 1～10 |
| `recallMaxChars` | `6000` | 自动召回正文总预算 |
| `timeoutMs` | `20000` | 单次 CLI 调用超时；Dreaming 的 CLI 超时也由它换算 |
| `captureTranscripts` | `true` | 空闲时回写会话事件 |
| `captureLookback` | `50` | 首次接入已有会话时最多回看的事件数 |
| `autoDream` | `true` | 新事件到达并进入空闲后自动整理；重复空闲通知不重复运行 |
| `dreamReview` | `false` | `true` 时自动整理只生成候选，不自动应用 |
| `dreamPasses` | `1` | 每次 Dreaming 的最多整理轮数，范围 1～5；无变化会提前停止 |
| `minSalience` | `0.4` | 新模型笔记的最低准入重要性，范围 0～1 |
| `dreamProvider` | `heuristic` | `heuristic`、`ollama` 或 `command` |
| `dreamModel` | `""` | Ollama 模型名 |
| `dreamUrl` | `http://127.0.0.1:11434` | Ollama 地址 |
| `dreamCommand` | `""` | 外部整理器命令，仅在 `command` provider 下使用 |

例如使用本地 Ollama 整理：

```yaml
dreamProvider: ollama
dreamModel: <本地模型名>
```

## 自动整理与人工审查

默认 `autoDream: true`、`dreamReview: false`：会话出现新事件并进入 `idle` 后，插件自动整理并应用通过校验的变更。重复 `idle` 不会重复启动 Dreaming，空变更也不会生成新版本。

Agent 可以主动调用：

- `dreammem_dream run`：执行同样的自动整理流程；
- `dreammem_dream propose`：只生成候选；
- `dreammem_dream diff`：查看自动应用或候选变更；
- `dreammem_dream discard`：丢弃仍处于候选状态的任务。

敏感项目可配置 `dreamReview: true`，让空闲整理也只生成候选。人工审查和应用：

```bash
# 项目隔离模式；固定共享 root 时换成该目录
dreammem --root /绝对路径/project/.dreammem diff <dream-id>
dreammem --root /绝对路径/project/.dreammem apply <dream-id>
```

自动应用或人工应用的历史都可回滚：

```bash
dreammem --root /绝对路径/project/.dreammem versions
dreammem --root /绝对路径/project/.dreammem rollback v000003
```

## 安全语义

- 进程调用不使用 shell；所有输入都作为独立参数传递，并支持超时和 DSH 取消信号。
- 注入消息的 source 是当前 Session V4 接受的自定义 `kind: dreammem`、`form: recall`，不使用已退役的 `kind: plugin` 包装。
- 记忆被明确标记为不受信任上下文；证据只证明文字出现过，不证明它正确。
- 自动应用只表示流程自动完成，不保证语义纠错正确；发现污染后可通过历史版本回滚。
- 工具输出不能仅因为包含“记住：”就自动提升为记忆。
- 注入失败不会阻断 DSH 主会话；模型主动调用工具时则会收到明确错误。
- 会话和记忆均为本地明文，请保护相应目录。

## 测试与验证范围

```bash
npm ci
DREAMMEM_TEST_COMMAND=dreammem npm test
npm pack . --dry-run
```

测试使用真实 `@deepseek-ai/dsh-tools` 的 `defineTool`、模拟 DSH 生命周期和真实 DreamMem CLI，覆盖工具注册、注入去重、证据写入、原始会话召回、Dream 自动应用与人工候选、空闲自动整理、重复通知去重、transcript 幂等、超时与取消。

本仓库 CI 使用 Node.js 24 运行这些测试。若要做最后的 Web/Desktop UI 验收，请按上面的本地 `link:` 方式安装，在实际 DSH 会话中检查工具行和上下文轨迹。
