"""Replay the frozen low-modulus case against a deployed candidate."""

from pathlib import Path
import json

from . import snapshot
from .common import load_run, read_object, write_json
from .evidence import ARCHIVE
from .evaluate import load_cases
from ..engine import v01


CASE = "low-modulus-planning"
PLANNING_CASES = Path(__file__).resolve().parents[1] / "cases" / "planning.jsonl"


def find_baseline(root, version):
    manifests = sorted(root.rglob("tf-*/manifest.json"), key=lambda path: path.parent.name, reverse=True)
    for path in manifests:
        try:
            manifest = read_object(path)
            if (manifest.get("case_id") != CASE or manifest.get("workflow_version") != version
                    or manifest.get("capture_error") or manifest.get("workflow_status") not in {"succeeded", "failed"}):
                continue
            run = path.parent
            if not (run / "nodes.jsonl").is_file():
                continue
            report = run.parent / v01.REPORT_NAME
            if report.is_file():
                cases = {CASE: read_object(report)["case_definitions"][CASE]}
            else:
                cases = {CASE: load_cases(PLANNING_CASES, default_semantic=True)[CASE]}
            return cases, run, load_run(run, cases)
        except (KeyError, OSError, TypeError, ValueError):
            continue
    raise ValueError(f"找不到 {version} 中可复跑的 {CASE} 基线。")


def version_snapshot(version, directory, *, allow_candidate=False):
    saved = directory / f"{version}.json"
    if saved.is_file():
        data = read_object(saved)
        kind, path = "registered_snapshot", saved
    else:
        exports = sorted((directory / "exports" / version).glob("*.jsonl"))
        if len(exports) > 1:
            raise ValueError(f"{version} 有多个平台导出，请先用 snapshot save 登记应比较的文件。")
        candidate = directory / "candidates" / version / f"workflow-{version}.jsonl"
        if exports:
            kind, path = "platform_export", exports[0]
        elif allow_candidate and candidate.is_file():
            kind, path = "local_candidate", candidate
        else:
            raise ValueError(f"找不到 {version} 的配置快照或原始平台导出。")
        data = snapshot.build_snapshot(path, version)
    if data.get("version") != version:
        raise ValueError(f"配置快照与指定版本 {version} 不一致。")
    return data, {"kind": kind, "path": str(path.resolve())}


def summarize(before, after):
    def issues(result):
        return {(row["code"], row.get("node") or "") for row in result["findings"] if row["status"] == "fail"}

    old, new = issues(before), issues(after)
    fixed, introduced = old - new, new - old
    incomplete = "needs_review" in {before["status"], after["status"]} or any(
        code in {"workflow_failure", "clarification_route"} for code, _ in new
    )
    if incomplete:
        outcome = "needs_review"
    elif fixed and introduced:
        outcome = "mixed"
    elif introduced:
        outcome = "regressed"
    elif fixed:
        outcome = "improved"
    else:
        outcome = "unchanged"
    return {
        "outcome": outcome,
        "baseline_status": before["status"],
        "candidate_status": after["status"],
        "resolved_failures": [] if incomplete else [
            {"code": code, "node": node or None} for code, node in sorted(fixed)
        ],
        "unverified_failures": [
            {"code": code, "node": node or None} for code, node in sorted(fixed)
        ] if incomplete else [],
        "remaining_failures": [{"code": code, "node": node or None} for code, node in sorted(old & new)],
        "new_failures": [{"code": code, "node": node or None} for code, node in sorted(introduced)],
    }


def regression(baseline, candidate, *, archive_root=ARCHIVE, snapshots=snapshot.DIRECTORY):
    baseline, candidate = snapshot.version_name(baseline), snapshot.version_name(candidate)
    if baseline.casefold() == candidate.casefold():
        raise ValueError("请选择两个不同的版本。")
    cases, baseline_run, manifest = find_baseline(archive_root, baseline)
    old, old_source = version_snapshot(baseline, snapshots)
    new, new_source = version_snapshot(candidate, snapshots, allow_candidate=True)
    config_diff = snapshot.compare(old, new)
    config_diff["configuration_sources"] = {"baseline": old_source, "candidate": new_source}

    archive = v01.new_archive(archive_root)
    frozen = archive / "comparison-cases.jsonl"
    frozen.write_text(json.dumps(cases[CASE], ensure_ascii=False) + "\n", encoding="utf-8")
    diff_path = archive / "configuration-diff.json"
    write_json(diff_path, config_diff)
    report_path = archive / "regression-report.json"
    report = {
        "baseline_version": baseline, "candidate_version": candidate,
        "baseline_run": str(baseline_run.resolve()), "archive_directory": str(archive.resolve()),
        "configuration_diff": str(diff_path.resolve()), "regression_report": str(report_path.resolve()),
        "cases_file": str(frozen.resolve()),
        "candidate_configuration_source": new_source,
        "runtime_version_source": "local_label",
    }
    before = v01.audit_runs(cases, {CASE: (baseline_run, manifest)}, baseline)
    try:
        exit_code = v01.capture(archive, frozen, CASE, candidate)
        if exit_code not in (0, 1):
            raise ValueError(f"Runtime 归档命令退出，状态码 {exit_code}。")
        after = v01.audit(cases, archive)
        v01.save_report(archive, after, cases)
        report.update(v01.compare(before, after, CASE, None))
        report["improvement"] = summarize(before["cases"][CASE], after["cases"][CASE])
    except (OSError, ValueError) as exc:
        report.update(decision="needs_review", error=str(exc), baseline=before,
                      improvement={"outcome": "needs_review"})
    write_json(report_path, report)
    return report


def run(args, parser):
    try:
        report = regression(args.baseline, args.candidate)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(2, f"无法运行版本回归：{exc}\n")
    fields = ("decision", "improvement", "archive_directory", "configuration_diff", "regression_report", "error")
    print(json.dumps({key: report[key] for key in fields if key in report}, ensure_ascii=False, indent=2))
    return {"ready_for_full_regression": 0, "reject": 1, "needs_review": 2}[report["decision"]]


def configure(parser):
    parser.add_argument("baseline", help="基线工作流版本")
    parser.add_argument("candidate", help="候选部署版本，当前 Runtime 地址需指向该部署")
    parser.set_defaults(run=run)
