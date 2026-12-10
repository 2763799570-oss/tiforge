# TiForge Harness

## Harness v04 两步外环

从仓库根目录执行。配置 [Runtime 地址和凭据](../logging/README.md)，确认当前调用的是基线，再运行：

```powershell
python -m harness v04 run
# 审查输出的 DSL，在智果导入并发布，再确认 Runtime 指向候选
python -m harness v04 verify
```

线上命令提示核对部署并输入 `y`。脚本可用 `--deployment-note '<核对记录>'`。版本标签用于选快照和记归档，实际调用由 Runtime 地址决定。同一工作流要调用历史版本时，按智果 API 详情给地址设置 `version=<数字版本ID>`。

| 输入               | 默认与覆盖方式                                                                                                                            |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------- |
| 基线与候选版本     | 基线读 `config.json` 的 `workflow_version`，候选按批次命名。用 `run --workflow-version v13 --candidate-version '<新候选名>'` 自选。 |
| 开发用例与修复目标 | `harness/cases/requirements-routing.jsonl` 和 `REQ-01`。自选时传 `--cases` 和 `--run-case`。                                      |
| 独立留出题         | 线上默认由出题智能体生成四条，`--holdout '<文件>'` 可指定已有套件。每版默认复跑两次，可用 `--holdout-repeats` 调整。                  |
| 验收批次           | 最近的 v04 基线批次。多轮并行时，传 `verify --batch '<run 输出的 archive_directory>'`。                                                 |

出题智能体在基线开跑前调用 MaaS，仅接收出题规范。它提供工程场景和数值，程序核验两条正常题及两条硬冲突题，并在本地检查与开发套件是否重复。题面、判据和预算冻结到 `holdout-cases.jsonl`，来源写入 `holdout-source.json`。两个文件随基线和验收归档保存。提案只使用开发目标证据。生成失败时本轮暂停，已有题可用 `--holdout` 显式指定。

| 阶段       | 看什么                                                                                                                                                                                                                                                                                  |
| ---------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `run`    | 在 `logging/archive/harness-v04-<基线批次>/` 查看 `harness-report.json`、`outer-proposal.json` 和适用时的 `acceptance-contract.json`。返回 `pending_import` 时，按输出的 `dsl` 和 `review` 路径审查候选。返回 `no_changes` 或 `needs_review` 时，先看基线和提案报告。 |
| `verify` | 在新批次查看 `v04-verification.json`，依次读 `stages.target`、`stages.full`、`stages.holdout` 和 `decision`。前一层通过才进入下一层。跑到留出阶段时，用 `holdout-comparison.json` 查逐次结果和请求预算。                                                                    |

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

### 相平衡计算回归

新版「钛合金守门」及「计算评估」的结构检查随归档评测执行。每个候选按编号对照实际工具调用、循环聚合和审查输入。报告的 `phase_calls` 给出独立调用及循环序号，`phase_states` 和 `phase_environment` 记录计算状态与版本指纹。旧版归档缺少循环调用标识时，评测可从 `raw_events.jsonl` 补取。采集证据不足时，案件标记为待复核。

专用用例可通过 `expected.phase_statuses` 声明逐候选的 `calculated`、`needs_review`、`error` 或 `skipped`，通过 `expected.gate_rejections` 声明应当被守门拒绝的编号。零预算按实际工具调用计数。对于当前 Ti–Nb 二元场景，未请求相平衡、守门拒绝、基础成分检查未通过及超出适用域的候选不得发起计算。

```powershell
python -m harness v01 --cases harness/cases/phase-equilibrium.jsonl --run-all --workflow-version '<已核对部署标签>'
python -m harness.evaluate --cases harness/cases/phase-equilibrium.jsonl --run '<对应单次归档目录>' --offline
```

首次更换守门、计算工具或评分代码后，重新采集外环基线。旧版批次保留原验收指纹。

### 登记和比较 DSL

先从智果导出原始 DSL，放到 `harness/snapshots/exports/<版本>/`，再执行：

```powershell
python -m harness snapshot save '<版本>' 'harness/snapshots/exports/<版本>/<导出文件>.jsonl'
python -m harness snapshot diff '<已登记基线版本>' '<已登记候选版本>'
```

v04 离线演练用 `--replay` 指定开发归档，用 `--holdout-replay` 指定含 `repeat-01`、`repeat-02` 等子目录的留出归档。用 `--holdout` 提供原始留出 JSONL，省略时读取 `harness/cases/holdout.local.jsonl`。复跑沿用原用例，演练结果写到 `logging/archive/v04-rehearsal/`。

## 附录：历史版本

| 版本 | 保留用途                                                                    |
| ---- | --------------------------------------------------------------------------- |
| v03  | 显式执行 `run → propose → verify`，支持分级回归、留出对照、批准和回退。 |
| v02  | 早期三步外环，生成候选 DSL 并复跑固定套件。                                 |
| v01  | 采集单条或批量运行、复评归档和比较基线与候选。                              |
| v00  | 复评最早的历史套件及两版对照。                                              |

旧命令的完整参数可用 `python -m harness <版本> --help` 查看。历史归档单独生成候选时，使用 `python -m harness outer-propose --batch '<基线批次>'`。
