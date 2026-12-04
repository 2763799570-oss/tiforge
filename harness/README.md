# TiForge Harness

## Harness v04 两步外环

从仓库根目录执行。配置 [Runtime 地址和凭据](../logging/README.md)，确认当前调用的是基线，再运行：

```powershell
python -m harness v04 run
# 审查输出的 DSL，在智果导入并发布，再确认 Runtime 指向候选
python -m harness v04 verify
```

线上命令提示核对部署并输入 `y`。脚本可用 `--deployment-note '<核对记录>'`。版本标签用于选快照和记归档，实际调用由 Runtime 地址决定。同一工作流要调用历史版本时，按智果 API 详情给地址设置 `version=<数字版本ID>`。

| 输入 | 默认与覆盖方式 |
| --- | --- |
| 基线与候选版本 | 基线读 `config.json` 的 `workflow_version`，候选按批次命名。用 `run --workflow-version v13 --candidate-version '<新候选名>'` 自选。 |
| 开发用例与修复目标 | `harness/cases/requirements-routing.jsonl` 和 `REQ-01`。自选时传 `--cases` 和 `--run-case`。 |
| 独立留出题 | 本机文件 `harness/cases/holdout.local.jsonl`。新环境需放入该文件，或传 `--holdout '<文件>'`。每版默认复跑两次，可用 `--holdout-repeats` 调整。 |
| 验收批次 | 最近的 v04 基线批次。多轮并行时，传 `verify --batch '<run 输出的 archive_directory>'`。 |

留出 JSONL 至少包含两条信息充分的设计请求和两条硬约束冲突，与开发题的 ID 和题面分开。使用 `expected.route = "requirements"`，通过 `expected.fields.clarification_needed` 标记预期分支，冲突题用 `expected.reply_terms` 写明澄清关键字。在题面和 `expected.budget` 中明确同样的非负整数 `llm_calls`、`calphad_calls`。提案只使用开发目标的证据。

| 阶段 | 看什么 |
| --- | --- |
| `run` | 在 `logging/archive/harness-v04-<基线批次>/` 查看 `harness-report.json`、`outer-proposal.json` 和适用时的 `acceptance-contract.json`。返回 `pending_import` 时，按输出的 `dsl` 和 `review` 路径审查候选。返回 `no_changes` 或 `needs_review` 时，先看基线和提案报告。 |
| `verify` | 在新批次查看 `v04-verification.json`，依次读 `stages.target`、`stages.full`、`stages.holdout` 和 `decision`。前一层通过才进入下一层。跑到留出阶段时，用 `holdout-comparison.json` 查逐次结果和请求预算。 |

`ready_for_promotion` 表示可批准，`reject` 表示发现明确的验收失败，`needs_review` 时查看 `blockers`。团队同意采用后，用 `verify --approve --reason '<依据>'` 复验并登记。若候选被拒绝，先在智果恢复基线并将 Runtime 切回，再用 `verify --rollback --reason '<依据>'` 验证恢复。两条命令均可加 `--batch`。

## 单步运行

以下命令均从仓库根目录执行。在线单步与 v04 共用 Runtime 配置。

```powershell
# 只跑 REQ-01。将 --run-case REQ-01 改为 --run-all 可跑该用例文件的全部题目
python -m harness v01 --cases harness/cases/requirements-routing.jsonl --run-case REQ-01 --workflow-version '<实际部署标签>'

# 复评一次已有运行
python -m harness.evaluate --cases harness/cases/requirements-routing.jsonl --run '<tf-* 单次归档目录>' --offline

# 复评整批归档。--cases 使用采集时的完整用例文件
python -m harness v01 --cases '<原用例文件.jsonl>' --baseline '<批次归档目录>' --offline
```

`--offline` 复用已有归档的独立语义判定。需要在线补做语义评审时，通过根目录 `maas.local.json` 的 `api_key` 或 `TIFORGE_MAAS_API_KEY` 配置评审模型凭据。

### 实验规划回归

```powershell
python -m harness v01 --cases harness/cases/planning.jsonl --run-all --workflow-version '<实际部署标签>'
```

需要单跑时，用 `--run-case low-modulus-planning` 或 `--run-case general-reference-planning`。重点看守门场景、候选计划覆盖，以及 `plan_summary` 是否进入最终回复。

### 登记和比较 DSL

先从智果导出原始 DSL，放到 `harness/snapshots/exports/<版本>/`，再执行：

```powershell
python -m harness snapshot save '<版本>' 'harness/snapshots/exports/<版本>/<导出文件>.jsonl'
python -m harness snapshot diff '<已登记基线版本>' '<已登记候选版本>'
```

v04 离线演练用 `--replay` 指定开发归档，用 `--holdout-replay` 指定含 `repeat-01`、`repeat-02` 等子目录的留出归档。原版和候选使用各自版本的归档。演练结果写到 `logging/archive/v04-rehearsal/`。

## 附录：历史版本

| 版本 | 保留用途 |
| --- | --- |
| v03 | 显式执行 `run → propose → verify`，支持分级回归、留出对照、批准和回退。 |
| v02 | 早期三步外环，生成候选 DSL 并复跑固定套件。 |
| v01 | 采集单条或批量运行、复评归档和比较基线与候选。 |
| v00 | 复评最早的历史套件及两版对照。 |

旧命令的完整参数可用 `python -m harness <版本> --help` 查看。历史归档单独生成候选时，使用 `python -m harness outer-propose --batch '<基线批次>'`。
