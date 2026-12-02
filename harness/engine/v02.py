"""Run, propose, and verify one controlled Harness round."""

from hashlib import sha256
import json
from pathlib import Path

from . import v01
from ..core import candidate, outer, regress, snapshot
from ..core.common import load_batch, read_object, write_json
from ..core.evidence import ARCHIVE
from ..core.evaluate import load_cases


ROUND = "v02-round.json"
BASELINE_SNAPSHOT = "baseline-configuration.json"
VERIFICATION = "v02-verification.json"
CASES = Path(__file__).resolve().parents[1] / "cases"
SNAPSHOTS = snapshot.DIRECTORY
EXIT_CODES = {"ready_for_promotion": 0, "pending_import": 0, "no_changes": 0,
              "pass": 0, "reject": 1, "fail": 1, "needs_review": 2}


def find_round(root, requested):
    if requested is not None:
        batch = requested.resolve()
        if not (batch / ROUND).is_file():
            raise ValueError(f"找不到 v02 轮次记录：{batch}")
        return batch
    for batch in sorted(root.glob("harness-v02-*"), reverse=True):
        if (batch / ROUND).is_file():
            return batch
    raise ValueError("找不到已完成第一步的 v02 批次。")


def freeze_suite(target):
    suite = dict(target)
    for filename in ("planning.jsonl", "v01.jsonl"):
        for key, case in load_cases(CASES / filename, default_semantic=True).items():
            if key in suite and suite[key] != case:
                raise ValueError(f"自定义用例 {key} 与固定用例同名但定义不同，请使用独立用例 ID。")
            suite[key] = case
    return suite


def baseline_config(version, snapshots):
    data, provenance = regress.version_snapshot(version, snapshots, allow_candidate=True)
    raw = Path(provenance["path"])
    if provenance["kind"] == "registered_snapshot":
        name = data["source"]["file"]
        if Path(name).name != name:
            raise ValueError("快照的原始文件名无效。")
        raw = snapshots / "exports" / version / name
        local = snapshots / "candidates" / version / f"workflow-{version}.jsonl"
        if not raw.is_file() and local.is_file():
            raw = local
    candidate.load_baseline(snapshots, version, raw, baseline_snapshot=data)
    return data, raw


def capture_suite(archive, cases, version):
    case_file = archive / "comparison-cases.jsonl"
    case_file.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases.values()),
                         encoding="utf-8")
    code = v01.capture(archive, case_file, None, version, harness_version="v02")
    if code not in (0, 1):
        raise ValueError(f"Runtime 归档命令退出，状态码 {code}。运行目录：{archive}")
    report = v01.audit(cases, archive, auto_judge=True)
    if report["workflow_version"] != version:
        raise ValueError("归档版本与当前轮次不一致。")
    report["harness_version"] = "v02"
    v01.save_report(archive, report, cases)
    return report


def run_round(args, *, root=ARCHIVE, snapshots=SNAPSHOTS):
    version = args.workflow_version or read_object(ARCHIVE.parents[1] / "config.json").get("workflow_version")
    if not isinstance(version, str):
        raise ValueError("请在 config.json 中设置 workflow_version，或显式指定版本。")
    version = snapshot.version_name(version)
    target = load_cases(args.cases, default_semantic=True)
    if args.run_case is not None:
        if args.run_case not in target:
            raise ValueError(f"用例文件中找不到 {args.run_case}。")
        target = {args.run_case: target[args.run_case]}
    cases = freeze_suite(target)
    baseline, source = baseline_config(version, snapshots)
    archive = v01.new_archive(root, harness_version="v02")
    write_json(archive / BASELINE_SNAPSHOT, baseline)
    report = capture_suite(archive, cases, version)
    write_json(archive / ROUND, {"workflow_version": version, "target_cases": list(target),
                                 "configuration_source": str(source.resolve())})
    statuses = {result["status"] for result in report["cases"].values()}
    status = "fail" if "fail" in statuses else "needs_review" if "needs_review" in statuses else "pass"
    return report | {"status": status, "archive_directory": str(archive)}


def propose_round(args, *, root=ARCHIVE, snapshots=SNAPSHOTS):
    batch = find_round(root, args.batch)
    state = read_object(batch / ROUND)
    frozen = read_object(batch / BASELINE_SNAPSHOT)
    return outer.export_batch(
        batch, snapshots=snapshots, candidate_version=args.candidate_version,
        case_ids=state["target_cases"],
        baseline_source=Path(state["configuration_source"]), baseline_snapshot=frozen,
    )


def verify_round(args, *, root=ARCHIVE, snapshots=SNAPSHOTS):
    batch = find_round(root, args.batch)
    state = read_object(batch / ROUND)
    baseline = read_object(batch / BASELINE_SNAPSHOT)
    saved = read_object(batch / v01.REPORT_NAME)
    cases = saved["case_definitions"]
    baseline_runs, original_version = load_batch(batch, cases)
    if (state["workflow_version"] != original_version or saved["workflow_version"] != original_version
            or saved["cases"].keys() != baseline_runs.keys()
            or any(saved["cases"][key]["evidence"]["run_id"] != run.name
                   for key, (run, _) in baseline_runs.items())):
        raise ValueError("基线的版本和轮次记录不一致。")

    proposal = read_object(batch / "outer-proposal.json")
    if proposal.get("status") != "pending_import" or proposal.get("workflow_version") != original_version:
        raise ValueError("请先完成第二步并生成候选 DSL。")
    version = snapshot.version_name(proposal["candidate"])
    folder = snapshots / "candidates" / version
    local_dsl = folder / f"workflow-{version}.jsonl"
    review = read_object(folder / "review.json")
    if review.get("baseline_batch") != batch.name:
        raise ValueError("候选审查记录与基线批次不匹配。")
    raw = local_dsl.read_bytes()
    checked = snapshot.snapshot_export(raw, local_dsl.name, version)
    reviewed = review["diff"]
    if (sha256(raw).hexdigest() != reviewed["candidate"]["source"]["sha256"]
            or reviewed["baseline"]["definition_sha256"] != baseline["definition_sha256"]):
        raise ValueError("候选 DSL 或基线配置在生成后发生了变化。")
    configuration = snapshot.compare(baseline, checked)
    configuration["configuration_sources"] = {
        "baseline": {"kind": "frozen_baseline", "path": str(batch / BASELINE_SNAPSHOT)},
        "candidate": {"kind": "local_candidate", "path": str(local_dsl)},
    }

    archive = v01.new_archive(root, harness_version="v02")
    diff_path = archive / "configuration-diff.json"
    write_json(diff_path, configuration)
    report = {
        "baseline_archive": str(batch), "archive_directory": str(archive),
        "baseline_version": original_version, "candidate_version": version,
        "target_cases": state["target_cases"], "configuration_diff": str(diff_path),
        "runtime_version_source": "local_label",
    }
    try:
        after = capture_suite(archive, cases, version)
        result = v01.compare(saved, after, state["target_cases"][0], None)
        changes = {key: regress.summarize(row, after["cases"][key])
                   for key, row in saved["cases"].items()}
        environment = result.get("gate_environment_differences", [])
        decision = result["decision"]
        if decision == "ready_for_full_regression" or (
            environment and args.review_note and args.review_note.strip() and all(row["status"] == "pass" for row in after["cases"].values())
        ):
            decision = "ready_for_promotion"
        report.update(result, decision=decision, case_improvements=changes)
        if args.review_note and environment:
            report["gate_review_note"] = args.review_note
    except (OSError, ValueError) as exc:
        report.update(decision="needs_review", error=str(exc), baseline=saved)
    path = archive / VERIFICATION
    write_json(path, report)
    return {**report, "verification_report": str(path)}


def run(args, parser):
    try:
        result = args.action(args)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(2, f"Harness v02 无法完成：{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return EXIT_CODES[result["decision"] if "decision" in result else result["status"]]


def configure(parser):
    steps = parser.add_subparsers(dest="step", required=True)
    start = steps.add_parser("run", help="运行目标用例和固定套件，冻结基线并定位问题")
    start.add_argument("--cases", type=Path, default=CASES / "planning.jsonl")
    start.add_argument("--run-case", help="指定本轮要修复的目标用例")
    start.add_argument("--workflow-version", help="当前基线部署的版本标签")
    start.set_defaults(action=run_round, run=run)

    propose = steps.add_parser("propose", help="生成当前轮次的候选工作流")
    propose.add_argument("--batch", type=Path, help="默认使用最新已完成的 v02 基线批次")
    propose.add_argument("--candidate-version", help="自定义候选版本名")
    propose.set_defaults(action=propose_round, run=run)

    verify = steps.add_parser("verify", help="部署后复跑冻结套件，导出差异与裁决")
    verify.add_argument("--batch", type=Path, help="默认使用最新已完成的 v02 基线批次")
    verify.add_argument("--review-note", help="人工核对守门配置变化后的结论")
    verify.set_defaults(action=verify_round, run=run)
