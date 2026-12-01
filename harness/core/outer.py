"""Export a proposal and, when supported, an importable DSL from a Harness batch."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import candidate, planning_candidate
from .common import load_batch, node_fields, read_object, read_rows, write_json
from .evaluate import load_cases
from .evidence import ARCHIVE, SCHEMA, export_run
from .propose import locate_query_failure
from .snapshot import DIRECTORY, build_snapshot, version_name
from ..engine import v01


PLANNING_FINDINGS = {"planning_gate_scenario", "planning_reply"}


def latest_batch(root):
    for batch in sorted(root.glob("harness-v01-*"), reverse=True):
        if (batch / v01.REPORT_NAME).is_file():
            return batch
    raise ValueError("找不到已保存问题报告的 v01 批次。请先运行第一步，或用 --batch 指定旧批次。")


def load_report(batch, case_file):
    report_path = batch / v01.REPORT_NAME
    if report_path.is_file():
        report = read_object(report_path)
        return report, report["case_definitions"]
    # Earlier batches did not save the case definition. Match only repository suites or an explicit suite.
    cases_dir = Path(__file__).resolve().parents[1] / "cases"
    if not batch.is_dir():
        raise ValueError(f"批次目录不存在：{batch}")
    case_ids = {read_object(path)["case_id"] for path in batch.glob("tf-*/manifest.json")}
    suites = [case_file] if case_file else [cases_dir / "v01.jsonl", cases_dir / "planning.jsonl"]
    for suite in suites:
        cases = load_cases(suite, default_semantic=True)
        if case_ids and case_ids <= cases.keys():
            cases = {key: cases[key] for key in case_ids}
            report = v01.audit(cases, batch)
            v01.save_report(batch, report, cases)
            return report, cases
    raise ValueError("无法识别旧批次的用例集，请通过 --cases 指定原用例文件。")


def verified_baseline(version, snapshots):
    version_name(version)
    snapshot_path = snapshots / f"{version}.json"
    exports = snapshots / "exports" / version
    if not snapshot_path.is_file():
        sources = sorted(exports.glob("*.jsonl"))
        if len(sources) != 1:
            raise ValueError(f"请将 {version} 的唯一原始工作流导出放入 {exports}。")
        write_json(snapshot_path, build_snapshot(sources[0], version))
    basename = read_object(snapshot_path)["source"]["file"]
    if Path(basename).name != basename:
        raise ValueError("基线快照的原始 DSL 文件名无效。")
    source = exports / basename
    if not source.is_file():
        raise ValueError(f"基线原始 DSL 缺失，请将 {basename} 放入 {exports}。")
    return source


def export_batch(batch, case_file=None, snapshots=DIRECTORY):
    report, cases = load_report(batch, case_file)
    runs, version = load_batch(batch, cases)
    suite_sha256 = sha256(json.dumps(cases, sort_keys=True).encode("utf-8")).hexdigest()
    if (report["workflow_version"] != version or report["suite_sha256"] != suite_sha256
            or report["cases"].keys() != runs.keys()
            or any(report["cases"][key]["evidence"]["run_id"] != run.name for key, (run, _) in runs.items())):
        raise ValueError("问题报告与当前批次归档不一致。")

    evidence_path = batch / "evidence.json"
    evidence = {"schema": SCHEMA, "runs": [export_run(run, manifest) for run, manifest in runs.values()]}
    # The manual evidence exporter can use the same filename. Preserve a different selection.
    if evidence_path.exists():
        existing = read_object(evidence_path)
        previous = {row["run_id"]: row for row in existing.get("runs", [])}
        current = {row["run_id"]: row for row in evidence["runs"]}
        if existing.get("schema") != SCHEMA or previous != current:
            evidence_path = batch / "outer-evidence.json"
    if not evidence_path.exists() or evidence_path.name == "outer-evidence.json":
        write_json(evidence_path, evidence)

    failures = [
        {"case_id": key, "run_id": runs[key][0].name, **finding}
        for key, result in report["cases"].items()
        for finding in result["findings"]
        if finding["status"] in {"fail", "needs_review"}
    ]
    output = batch / "outer-proposal.json"
    package = {
        "status": "needs_review" if failures else "no_changes",
        "workflow_version": version,
        "archive_directory": str(batch),
        "evidence": str(evidence_path),
        "proposals": report["proposals"],
        "findings": failures,
    }
    planning = verified_planning_findings(failures, cases, runs)
    query_run = next(
        (key for key, (run, _) in runs.items()
         if any(row["case_id"] == key and row["code"] == "literature_lookup" and row["status"] == "fail"
                for row in failures)
         and (locate_query_failure(run) or {}).get("root") == "empty_generated_query"),
        None,
    )
    if planning or query_run:
        try:
            args = argparse.Namespace(
                directory=snapshots, batch=batch, baseline=version, evidence=evidence_path,
                candidate=f"{version[:48]}-outer-{sha256(batch.name.encode()).hexdigest()[:8]}",
                dsl=verified_baseline(version, snapshots),
            )
            review_path = snapshots / "candidates" / args.candidate / "review.json"
            if review_path.is_file():
                review = read_object(review_path)
                dsl_path = review_path.with_name(f"workflow-{args.candidate}.jsonl")
                if review.get("baseline_batch") != batch.name or not dsl_path.is_file():
                    raise ValueError("候选目录与本批次不匹配或文件不完整。")
                generated = {"status": "pending_import", "candidate": args.candidate,
                             "dsl": str(dsl_path), "review": str(review_path)}
            elif planning:
                generated = planning_candidate.generate(args, planning)
            else:
                args.case, args.run_id = query_run, runs[query_run][0].name
                generated = candidate.generate(args)
            package.update(generated)
            package["covered_findings"] = sorted(planning or {"literature_lookup"})
        except (KeyError, OSError, TypeError, ValueError) as exc:
            package["generation_error"] = str(exc)
    elif failures:
        package["generation_error"] = "本次问题没有匹配的自动 DSL 修改规则，请查看 findings。"
    write_json(output, package)
    return {**package, "proposal_file": str(output)}


def verified_planning_findings(failures, cases, runs):
    supported = set()
    for finding in failures:
        key, code = finding["case_id"], finding["code"]
        expected = cases[key]["expected"].get("planning")
        if finding["status"] != "fail" or not expected or code not in PLANNING_FINDINGS:
            continue
        run, manifest = runs[key]
        if manifest.get("workflow_status") != "succeeded":
            continue
        nodes = list(read_rows(run / "nodes.jsonl"))
        if code == "planning_gate_scenario":
            task = node_fields(nodes, candidate.TARGET_NAME).get("task_type")
            routed = "low-modulus-beta-preview" if task == "low_modulus" else "pspp-general-reference"
            if not isinstance(task, str) or not task.strip() or routed != expected["gate_scenario"]:
                continue
        elif not node_fields(nodes, planning_candidate.PLANNING).get("plan_summary"):
            continue
        supported.add(code)
    return supported


def run(args, parser):
    try:
        batch = args.batch.resolve() if args.batch else latest_batch(ARCHIVE)
        report = export_batch(batch, args.cases)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(2, f"无法导出外环提案：{exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report["status"] == "needs_review" else 0


def configure(parser):
    parser.add_argument("--batch", type=Path, help="指定基线批次，默认使用最近完成的 v01 批次")
    parser.add_argument("--cases", type=Path, help="仅供未保存问题报告的旧批次指定原用例文件")
    parser.set_defaults(run=run)
