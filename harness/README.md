# TiForge Harness

Harness 读取 [logging 归档](../logging/README.md)，检查内环工作流的执行结果，比较版本，并根据归档证据提出改动。设计用例也可以启用独立模型评价，逐个检查候选的设计理由和文献引用。

## Harness v03 三步外环

从仓库根目录运行。先在智果确认本地 Runtime 端点指向基线部署。第二步生成 DSL 后，由团队导入候选并切换 Runtime 端点。

```powershell
python -m harness v03 run --workflow-version v13 --run-case low-modulus-planning --deployment-note '已核对智果 v13 部署及 Runtime 地址'
python -m harness v03 propose --candidate-version v14
python -m harness v03 verify --deployment-note '已核对智果 v14 部署及 Runtime 地址'
```

`run` 采集目标和固定套件基线，并冻结判据、评分代码和基线配置。`propose` 只使用目标用例的证据。`verify` 先复跑目标。通过后才补跑其余固定用例，并从本地候选 DSL 生成差异。同一套用例、评分代码、模型配置、守门规则和文献数据版本是批准依据。智果 Runtime 日志未提供可靠的部署版本 ID，线上步骤用人工核对记录配合运行证据确认。

- `ready_for_promotion` 表示已完成验收。明确同意采用时，用同一个 `verify` 命令加 `--approve --reason '<依据>'` 复跑并记录接受版本。若冻结用例要求切换守门场景，人工核验对应配置后可加 `--review-note '<核对依据>'`。其他环境差异进入待复核。
- `reject` 会保留失败候选和报告。团队恢复智果基线及本地 Runtime 地址后，执行 `python -m harness v03 verify --rollback --reason '<理由>' --deployment-note '<恢复核对记录>'`。验收使用同一冻结套件，核对是否恢复基线行为。
- 第二、三步可用 `--batch '<第一步批次目录>'` 选定轮次。`v03-verification.json` 保存分阶段结果、比较阻断原因和版本决定，`configuration-diff.json` 保存配置差异。线上接受版本和决定历史保存在 `logging/archive/v03-version-state.json`。

离线演练用 `run --replay '<基线批次>' --cases '<演练用例集>'`、`propose --batch '<本轮基线>'`，以及 `verify --batch '<本轮基线>' --replay '<候选批次>'`。回退演练给 `verify --rollback` 传入原基线批次作为 `--replay`。回放只读取匹配版本和用例的归档，在 `logging/archive/v03-rehearsal/` 下单独记录候选和版本状态。回放的全量范围是明确提供的演练套件。

## Harness v02 外环

从仓库根目录执行。第二步产出候选 DSL 后，在智果导入并部署，再执行第三步。用当前 Runtime 地址分别调用基线和候选部署。

```powershell
python -m harness v02 run --workflow-version v13
python -m harness v02 propose `--candidate-version` v14
# 在智果部署 v14，并将本地 Runtime 地址指向候选部署
python -m harness v02 verify
```

| 步骤       | 输入与行为                                                                                                                                                                    | 输出                                                                                                                                         |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| 1. run     | 默认用规划专项定位问题。可用 `--cases` 指定用例文件、用 `--run-case` 只选一个修改目标。为保留发布前的对照，同一次命令还会跑规划和标准固定套件，去重并冻结用例与基线配置。 | `logging/archive/harness-v02-<批次>/` 下的 `harness-report.json`、`comparison-cases.jsonl`、`baseline-configuration.json` 和原始日志 |
| 2. propose | 默认读取最新完成的 v02 基线批次，只针对选定目标生成提案。可用 `--candidate-version` 自定义版本名。                                                                          | 基线批次的 `outer-proposal.json`、脱敏证据，以及 `harness/snapshots/candidates/<版本>/` 下的候选 DSL 和 `review.json`                  |
| 3. verify  | 读取第二步生成的本地候选，核对审查记录中的哈希。在候选部署上复跑目标和剩余固定用例，并与第一步逐例比较。                                                                      | 新批次中的 `configuration-diff.json`、`v02-verification.json`、`harness-report.json` 和运行日志                                        |

第二、三步可用 `--batch` 指定第一步的批次目录。第三步的配置差异使用本地候选 DSL，部署后的运行行为来自 Runtime。本地候选可在下一轮作为基线使用。若在平台直接修改工作流，可仍用 `snapshot save` 单独登记实际导出，并使用相应的新版本标签。

查看 `v02-verification.json` 的 `case_improvements`、`decision` 和 `gate_environment_differences`。候选有失败时为 `reject`。全套通过且无待核对项时为 `ready_for_promotion`。若已人工核对本次计划内的守门环境变化，可用 `--review-note '<确认依据>'` 记录结论。版本裁决记录在本地，平台发布由团队操作。

## 外环产物的固定路径

以下路径均相对于 TiForge 仓库根目录。

| 路径                                                                  | 文件用途                                                                                                                                                                                           |
| --------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `harness/cases/planning.jsonl`                                      | 实验规划专项用例，包含输入和固定验收条件                                                                                                                                                           |
| `logging/archive/<批次>/tf-*/`                                      | 单次运行归档。`request.json` 记录实际输入，`manifest.json` 记录运行元数据，`raw_events.jsonl` 保存原始事件，`nodes.jsonl` 保存节点输入输出。同目录还包含诊断、科研结果和按需生成的语义判定 |
| `logging/archive/<批次>/harness-report.json`                        | 第一步的问题报告，供第二步选取用例并生成提案                                                                                                                                                       |
| `logging/archive/<批次>/outer-proposal.json`                        | 第二步的提案，包含问题、建议、候选文件路径或生成失败原因                                                                                                                                           |
| `logging/archive/<批次>/evidence.json`                              | 第二步使用的脱敏证据。已有同名文件且对应另一组选定运行时，本次写入 `outer-evidence.json`                                                                                                         |
| `harness/snapshots/exports/<工作流版本>/<原始文件名>.jsonl`         | 从智果导出的原始 DSL，作为候选修改的底稿                                                                                                                                                           |
| `harness/snapshots/<工作流版本>.json`                               | 工作流配置快照，记录原始文件哈希及用于对比的节点配置                                                                                                                                               |
| `harness/snapshots/candidates/<候选版本>/workflow-<候选版本>.jsonl` | 待导入智果的候选 DSL                                                                                                                                                                               |
| `harness/snapshots/candidates/<候选版本>/review.json`               | 审查记录，包含候选改动及相对基线的配置差异                                                                                                                                                         |

## 单步运行与参考

### v01 手工外环

在 TiForge 仓库根目录依次执行。两条命令会自动选择输出目录。

#### 第一步：运行用例并归档问题

```powershell
python -m harness v01 --cases harness/cases/planning.jsonl --run-all
```

输入：`harness/cases/planning.jsonl` 提供用例输入和评测判据。Runtime 调用使用 `logging/config/runtime.local.json` 或 `AGENTARTS_API_URL`、`AGENTARTS_API_KEY`，版本标签默认取 `config.json` 中的 `workflow_version`。只测低模量用例时，将 `--run-all` 换成 `--run-case low-modulus-planning`。

输出：在 `logging/archive/<批次>/` 保存 `harness-report.json` 和各用例的 `tf-*/` 日志。终端的 `archive_directory` 显示批次位置。报告保存实际使用的用例判据、评测结论和 `findings`。用例结果为 `fail` 时，可以继续第二步。

#### 第二步：导出提案和候选 DSL

```powershell
python -m harness outer-propose
python -m harness outer-propose --candidate-version v12
```

输入：自动选取最近一份包含 `harness-report.json` 的 v01 批次，读取报告和对应的运行日志。生成候选 DSL 还需要智果原始导出，使用 `harness/snapshots/exports/<工作流版本>/<原始文件名>.jsonl`。版本取自本次归档。已有快照时核对原始文件哈希，首次处理仅有一份原始导出的版本时自动登记快照。

输出：在同一批次保存 `outer-proposal.json` 和脱敏证据。命中自动修复规则并生成候选时，终端和提案文件均显示 `pending_import`，并给出 `dsl` 与 `review` 的路径。若显示 `needs_review`，查看提案文件中的 `findings` 和 `generation_error`。`no_changes` 表示本批次没有需要处理的问题。

指定候选版本名时，在第二条命令加上 `--candidate-version`。

#### 第三步：回归与对比

在智果部署候选，并确认当前 Runtime 调用地址指向候选部署。以下以 v11 为基线、v12 为候选。

```powershell
python -m harness regress <'基线版本名'> <'候选版本名'>
```

命令查找基线版本中最近一次可复跑的低模量归档，优先读取当时归档的问题报告所保存的用例和判据。在当前 Runtime 只重跑这条用例，并使用同一套判据复评两次结果。基线无需重新部署。传入的版本名用于选择配置和标记归档，Runtime 地址沿用本地配置。

新批次位于 `logging/archive/<批次>/`。其中 `configuration-diff.json` 保存节点、绑定及工作流配置差异，`regression-report.json` 保存两次评测和改进结论，`comparison-cases.jsonl` 保存本次复跑的用例。配置优先取已登记快照或平台原始导出。只有本地候选 DSL 时，报告将其标为 `local_candidate`。

`improvement.outcome` 说明原问题减少、增加或仍待确认，`decision` 仍按 Harness 判定规则给出回归裁决。候选即使用例通过，守门场景、规则版本或配置指纹变化也可能使总裁决进入人工复核。

### 用例文件

每行一个 JSON 对象。设计用例模板如下，候选数量、元素清单和语义开关按用例要求填写。

```json
{"case_id":"<用例ID>","inputs":{"query":"<工作流输入文本>"},"expected":{"route":"design","candidate_count":2,"allowed_elements":["<允许元素符号>"]}}
```

| 字段                 | 含义                                                                                                                                          |
| -------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `case_id`          | 用例文件中唯一的字符串，用来匹配归档                                                                                                          |
| `inputs`           | 提交给工作流的输入对象。评价旧归档时必须与归档请求一致                                                                                        |
| `inputs.query`     | 文本工作流接收的用户需求。其他输入字段按工作流的输入定义填写                                                                                  |
| `expected`         | 用例的固定判据                                                                                                                                |
| `expected.route`   | `design` 为设计，`clarification` 为澄清，`failure_handling` 为异常处理，`reference_review` 为单独评价文献回包或最终回答               |
| `candidate_count`  | 设计用例要求的候选数，填写正整数                                                                                                              |
| `allowed_elements` | 设计用例允许的元素，填写非空字符串数组                                                                                                        |
| `literature`       | 设计用例可选的文献约束。`status` 为预期工具状态，`record_id` 为指定记录，`source_doi` 与记录 ID 配合核对返回的 DOI 及该记录的待复核标记 |
| `semantic_review`  | 设计用例可选的布尔开关。v01 默认开启，显式填 `false` 时仅执行原有检查                                                                       |

### 运行、复评和对比

```powershell
python -m harness v01 --cases '<用例文件.jsonl>' --run-case '<用例ID>' --workflow-version '<实际部署版本>'
python -m harness v01 --cases '<用例文件.jsonl>' --run-all --workflow-version '<实际部署版本>'
python -m harness.evaluate --engine v01 --cases '<用例文件.jsonl>' --run '<单次归档目录>'
python -m harness v01 --cases '<用例文件.jsonl>' --baseline '<整批归档目录>'
```

| 参数                           | 含义                                                                                                         |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| `--cases`                    | 固定用例 JSONL。批量入口省略时使用对应版本的默认套件，单次离线评价需要显式提供                               |
| `--run-case` / `--run-all` | 调用当前智果部署运行指定用例或整套用例                                                                       |
| `--workflow-version`         | 写入归档的版本标签，省略时读取根目录 `config.json` 的 `workflow_version`。实际部署在智果控制台切换并核对 |
| `--run`                      | 单个 `tf-*` 目录，含 `manifest.json`、`request.json` 和节点记录                                        |
| `--engine`                   | 单次评价规则版本，默认 `v01`，可选 `v00`                                                                 |
| `--baseline`                 | 批次目录。单独使用时复评归档，也可写成 `--archive`（v01）                                                  |

在线采集使用 logging 的 Runtime 配置，以终端报告的 `archive_directory` 找到整批归档。单次评价输出 `pass`、`fail`、`needs_review`，退出码依次为 0、1、2。报告中的 `findings`（单次入口为 `issues`）记录问题，其中 `code` 是问题代码、`node` 是节点、`detail` 是依据、`status` 是单项结论。`evidence` 保存支持判定的数据。工作流内的守门待复核表示材料还缺验证数据或判据，Harness 的用例状态取决于该用例预期。工具返回 `no_evidence` 表示该次检索没有可用记录。

批次报告的 `harness_version` 是评测器版本，`workflow_version` 是归档中的工作流版本标签，`suite_sha256` 是用例集指纹，`cases` 按用例 ID 汇总结果，`proposals` 列出从已知失败类型推导出的建议。`run_id` 用于定位该用例的单次运行。单次报告的 `evaluation_version` 是独立评价输出的版本，`engine` 是实际采用的判断规则版本。

在基线和候选部署分别采集同一份用例。先保留基线归档，再切换部署采集候选，最后用两批归档对比。两批需要覆盖指定用例文件中的全部用例，运行 ID 独立且版本不同。比较时固定模型、工具、数据、守门规则及预算等可控条件。

```powershell
python -m harness v01 --cases '<用例文件.jsonl>' --baseline '<基线批次目录>' --candidate '<候选批次目录>' --target-case '<目标用例ID>' --target-finding '<基线中失败的问题代码>'
python -m harness v00 --cases '<历史用例文件.jsonl>' --baseline '<基线批次目录>' --candidate '<候选批次目录>' --target-case '<目标用例ID>' --change '<改动说明>'
```

`--candidate` 为候选归档。`--target-case` 指向本次改动对应的用例，v01 的 `--target-finding` 取自基线中该用例状态为 `fail` 的发现项。`--change` 记录 v00 的改动说明。v01 输出 `decision`，候选有失败时为 `reject`，有待复核时为 `needs_review`，全部通过时为 `ready_for_full_regression`。v00 使用 `accept` 表示通过对照。

#### 实验规划回归

新版设计分支依次执行候选方案审查、实验规划和整理输出结果。实验规划输出 `plan_summary` 和 `candidate_plans`。每条候选计划含 `candidate_id`、`planning_status`、`reason` 和 `steps`，步骤含 `action`、`purpose`、`prerequisites` 和 `expected_output`。

规划用例通过 `expected.planning` 启用专项检查。必填的 `gate_scenario` 可取 `low-modulus-beta-preview` 或 `pspp-general-reference`，须与守门的实际输入及输出一致。可选的非负整数 `calphad_calls` 核对需求解析与规划节点收到的预算。评测另核对需求解析、候选设计、物理守门和审查传给规划的输入、方案覆盖、守门到规划的状态映射、阻断项无执行步骤，以及摘要是否进入最终回复。计划中的自然语言步骤是否超出预算范围，仍需核对步骤内容。历史用例可继续沿用原判据。

从仓库根目录运行专项用例。运行前确认调用地址对应当前实际部署，`--workflow-version` 使用已核对的部署标签。

```powershell
python -B -m harness v01 --cases harness/cases/planning.jsonl --run-all --workflow-version '<实际部署标签>'
python -B -m harness v01 --cases harness/cases/planning.jsonl --baseline '<批次归档目录>' --offline
```

专项套件包含 `low-modulus-planning` 和 `general-reference-planning`，可用 `--run-case` 单独运行。出现 `planning_gate_scenario` 时，检查智果守门参数映射。低模量任务的 `task_type=low_modulus` 应映射到 `low-modulus-beta-preview`，常规任务映射到 `pspp-general-reference`。出现 `planning_reply` 时，在「整理输出结果」中将实验规划输出绑定到字符串输入 `plan_summary`，并在设计分支将该文本追加到 `reply`。

报告在 `evidence` 中保存 `gate_input_scenario`、`gate_scenario` 和 `planning_states`。这份专项用例聚焦规划结构，另有需要时用默认套件独立核对设计与引用。

#### 评价配置与报告

v01 的默认套件和自定义设计用例均自动执行结构检查、设计理由检查和文献引用检查。评价命令会先读取归档中的 `semantic_review.json`，缺少时从本次归档提取评价材料，调用独立模型并将结果写回该次归档。后续复评会核对材料指纹并复用判定。更改用例判据、待评材料或希望重新调用模型时，先另存旧判定文件。

模型调用使用 `deepseek-v4.1-flash-1017`。在项目根目录的 `maas.local.json` 配置 `api_key`，之前已经在群里发过可以直接复制来使用，该文件由 Git 忽略。已设置的 `TIFORGE_MAAS_API_KEY` 优先。

```json
{"api_key":"<MaaS API Key>"}
```

`--offline` 只使用归档中已有的独立判定。已有归档可通过 `--baseline` 或 `harness.evaluate --run` 复评。在在线采集命令上加 `--offline` 时，工作流仍按正常方式调用智果。模型调用失败、判定缺失或引文无法定位时，相应检查进入待复核，已确认的失败仍计入总结果。

| 报告字段                                          | 含义                                                                                                       |
| ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `semantic.packet_sha256`、`semantic.reviewer` | 评价材料指纹及评价者标识                                                                                   |
| `semantic.judgments`                            | 逐候选结论，包含候选 ID、判据、状态、理由和引文定位                                                        |
| `criterion`                                     | `reasoning` 检查设计理由，`citation` 检查文献引用，`evidence_boundary` 检查限定范围的证据使用        |
| `quotes`                                        | `claim_field` 和 `claim_quote` 对应主张字段和原文，`source` 和 `evidence_quote` 对应证据路径和原文 |
| `rationale_composition`、`citation_claims`    | 对支持句式中的配方数值、文献工艺、指标、单位和数值的核对结果                                               |

用例也可将 `expected.route` 设为 `reference_review`，由同一评价命令检查限定范围。`scope` 取 `literature`（文献回包）或 `answer`（最终回答），`criterion` 填本用例固定的文字判据。可选的 `reference_fields` 包含来源 `record_id` 和至少一个要精确核对的字段，可用 `null` 表示来源明确缺失的数值。`allow_empty_records` 仅适用于文献回包，`require_review_summary` 仅适用于最终回答。

#### 异常处理用例

`expected.route` 填 `failure_handling`，`checks` 填非空检查数组。`workflow_status` 默认 `succeeded`，需要检查工作流是否按规定停止时可设为 `failed`。

| `checks` 项字段 | 含义                                                                                                                                                            |
| ----------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `type`          | 异常类型，可选 `hard_constraint_violation`、`out_of_domain`、`prediction_uncertainty`、`insufficient_evidence`、`tool_error`、`insufficient_budget` |
| `node`          | 要核对的节点名                                                                                                                                                  |
| `source`        | 默认读取 `outputs`，也可读取节点的 `error`                                                                                                                  |
| `field`         | 可选的目标字段，省略则检查节点输出或错误对象本身                                                                                                                |
| `where`         | 用于从目标列表字段选中唯一记录的键值条件                                                                                                                        |
| `equals`        | 要逐项匹配的预期键值                                                                                                                                            |
| `required_text` | 要求有非空文字内容的字段名数组                                                                                                                                  |

### 指定历史批次并导出提案

使用 `--batch` 复用历史归档。旧批次没有问题报告时，可用 `--cases` 指定当时使用的用例集。

```powershell
python -m harness outer-propose --batch 'logging/archive/<基线批次目录名>' --cases '<原用例文件.jsonl>'
```

### 单独生成提案、导出证据和管理 DSL

单步提案通过 `--output` 保存到基线批次。证据 MCP 的共享快照默认使用 `logging/archive/harness-evidence.json`。跨运行汇总写入 `logging/analysis/`，冒烟临时输出写入 `logging/scratch/`。直接调用 logging 产生的单次运行位于 `logging/archive/tf-*/`。

```powershell
$batch = 'logging/archive/<基线批次目录名>'
python -m harness propose $batch --cases '<用例文件.jsonl>' --output "$batch/proposal.json"
python -m harness.evidence --archives $batch --cases '<用例文件.jsonl>' --run-id '<运行ID>' --output "$batch/evidence.json"
python -m harness propose --model-agent --cases '<用例文件.jsonl>' --case '<用例ID>' --workflow-version '<工作流版本>' --run-id '<运行ID>' --evidence "$batch/evidence.json" --output "$batch/proposal-model-agent.json"
```

离线 `propose` 可接收多个归档目录，默认扫描 `logging/archive/`，按版本和问题归组。当前离线规则处理 `EMPTY_QUERY`，没有可验证根因的记录进入 `unresolved`。`--output` 指定要新建的结果文件。证据导出的 `--run-id` 可重复，取自报告中的单次运行 ID。`--archives` 和 `--cases` 可为证据导出指定其他归档根目录和用例文件。

`--model-agent` 从脱敏快照读取证据。`--agentarts` 用于调用已部署的外环提案员，通过 `TIFORGE_PROPOSER_URL` 和 `TIFORGE_PROPOSER_API_KEY` 配置地址和凭证。该模式中已挂载的只读证据 MCP 和本地核验使用同一份证据快照。智能体模式的 `--case` 指定调查的用例，`--run-id` 可限定到某一次运行，`--workflow-version` 默认取根目录配置，`--evidence` 默认取 `logging/archive/harness-evidence.json`。提案报告中的 `proposals` 是经证据核验的建议，`missing_evidence` 是还需补齐的证据。

从智果导出版本 JSONL 后，在本地保存和比较工作流配置。配置差异用于核对部署内容，回归结果来自实际运行归档。

```powershell
$baselineDsl = 'harness/snapshots/exports/<基线版本标签>/<基线原始文件名>.jsonl'
python -m harness snapshot save '<基线版本标签>' $baselineDsl
python -m harness candidate '<基线版本标签>' '<新候选版本标签>' $baselineDsl --case '<用例ID>' --run-id '<基线运行ID>' --evidence "$batch/evidence.json"
# 在智果导入、发布并部署后，把实际导出放入对应版本目录
python -m harness snapshot save '<候选版本标签>' 'harness/snapshots/exports/<候选版本标签>/<候选实际部署导出文件名>.jsonl'
python -m harness snapshot diff '<基线版本标签>' '<候选版本标签>'
```

版本标签对应控制台核对过的实际部署。同名快照和候选目录受覆盖保护。`--directory` 可为 `snapshot` 和 `candidate` 指定快照根目录，默认为 `harness/snapshots/`。快照的 `source` 保留源文件名、哈希和平台版本信息，`definition_sha256` 是归一化配置指纹。差异按节点输出 `node_changes`（提示词、绑定及其他节点配置）和 `workflow_changes`（工作流级配置）。

`candidate` 的三个位置参数依次为已保存的基线标签、新候选标签和与基线哈希一致的原始 DSL。用例、基线运行 ID 和证据快照必须对应。单独调用 `candidate` 时，自动生成覆盖受支持的空查询提示词规则。输出状态 `pending_import` 表示本地候选已生成。`dsl` 指向 `workflow-<新候选版本标签>.jsonl`，`review` 指向同目录的 `review.json`，其中有提案和差异。导入同一工作流 ID 会覆盖智果中的现有配置，导入、发布和部署分别在控制台操作。部署后重新导出实际版本并登记快照，再用相同用例验证。

### 代码位置

| 位置                                                                | 职责                                                 |
| ------------------------------------------------------------------- | ---------------------------------------------------- |
| `__main__.py`、`evaluate.py`、`evidence.py`                   | Harness 主命令、单次归档评价和证据导出的入口         |
| `engine/v00.py`、`engine/v01.py`                                | 按 Harness 版本编排采集、评价或版本比较              |
| `core/common.py`、`core/evaluate.py`                            | 读取用例和归档，执行结构、路由及异常分支检查         |
| `semantic.py`、`core/reference_review.py`                       | 整理语义评价材料、调用评价模型、核对引文和结构化主张 |
| `core/propose.py`、`core/agentarts.py`、`core/model_agent.py` | 离线和智能体提案、证据核验及 MaaS 调用               |
| `core/evidence.py`、`core/evidence_mcp.py`、`deploy/`         | 脱敏证据快照、只读 MCP 和部署文件                    |
| `core/snapshot.py`、`core/candidate.py`                         | 保存及比较工作流配置，生成待导入的候选 DSL           |
| `cases/`、`tests/`                                              | 默认用例与 Harness 单元测试                          |

### 运行单元测试

```powershell
python -B -m unittest discover -s harness/tests
```
