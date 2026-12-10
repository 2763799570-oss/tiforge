"""Verify controlled changes in stages and record version decisions."""

from hashlib import sha256
import json
from pathlib import Path
import shutil

from . import v01, v02
from ..core import acceptance, holdout, outer, regress, snapshot
from ..core.common import load_batch, read_object, read_rows, write_json
from ..core.evaluate import load_cases
from ..core.evidence import ARCHIVE


BASE = v02.BASELINE_SNAPSHOT
SNAPSHOTS = snapshot.DIRECTORY
SCORING = ("core/common.py", "core/evaluate.py", "core/reference_review.py", "semantic.py",
           "core/model_agent.py", "engine/v01.py", "core/regress.py", "engine/v03.py",
           "core/acceptance.py", "core/holdout.py", "core/phase.py", "core/constraint_scope.py", "core/surrogate.py")
ARCHIVING = ("normalize_runtime_events.py", "generate_scientific_outcomes.py", "tool_results.py",
             "diagnose_runs.py")
PUBLIC_FAILURES = {"capture_error", "missing_workflow_status", "missing_nodes"}


def fingerprint(cases):
    return sha256(json.dumps(cases, sort_keys=True).encode("utf-8")).hexdigest()


def evaluator_lock():
    root = Path(__file__).resolve().parents[1]
    checks = {name: root / name for name in SCORING}
    checks.update({f"logging/scripts/{name}": root.parent / "logging" / "scripts" / name for name in ARCHIVING})
    return {name: sha256(path.read_bytes()).hexdigest() for name, path in checks.items()}


def llm_models(config):
    return {key: row.get("configs", {}).get("model")
            for key, row in config["definition"]["nodes"].items() if row.get("type") == "LLM"}


def round_path(requested, *, engine="v03", replay=False):
    filename = f"{engine}-round.json"
    if requested:
        path = requested.resolve()
        if (path / filename).is_file():
            return path
    else:
        root = ARCHIVE / f"{engine}-rehearsal" if replay else ARCHIVE
        states = list(root.glob(f"harness-{engine}-*/{filename}"))
        if states:
            return max(states, key=lambda path: (path.stat().st_mtime_ns, path.parent.name)).parent
    raise ValueError(f"找不到 {engine} 基线批次。先运行 run，或用 --batch 指定已有轮次。")


def replay_runs(source, dest, cases, version):
    if not source.is_dir() or source.resolve() == dest.resolve():
        raise ValueError("回放归档目录不正确。")
    selected = {}
    for manifest in source.glob("tf-*/manifest.json"):
        row = read_object(manifest)
        key = row.get("case_id")
        if key not in cases or row.get("workflow_version") != version:
            continue
        if key in selected:
            raise ValueError(f"回放归档包含重复用例：{key}。")
        selected[key] = manifest.parent
    if selected.keys() != cases.keys():
        raise ValueError(f"回放缺少 {version} 用例：{', '.join(sorted(cases.keys() - selected.keys()))}。")
    for run in selected.values():
        shutil.copytree(run, dest / run.name)


def collect(dest, cases, version, replay, engine):
    dest.mkdir(parents=True, exist_ok=True)
    case_file = dest / "comparison-cases.jsonl"
    case_file.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in cases.values()),
                         encoding="utf-8")
    if replay:
        replay_runs(replay, dest, cases, version)
    else:
        status = v01.capture(dest, case_file, None, version, harness_version=engine)
        if status not in (0, 1):
            raise ValueError(f"Runtime 归档未完成，退出码 {status}。")
    runs, label = load_batch(dest, cases)
    if label != version:
        raise ValueError("Runtime 归档的版本标签不一致。")
    return runs


def save_batch(dest, cases, runs, version, replay, engine):
    report = v01.audit_runs(cases, runs, version, auto_judge=not replay)
    report["harness_version"] = engine
    v01.save_report(dest, report, cases)
    return report


def capture_holdout(directory, cases, version, repeats, replay_root, engine):
    reports, paths = [], []
    for dest in holdout.trials(directory, repeats):
        replay = replay_root / dest.name if replay_root else None
        runs = collect(dest, cases, version, replay, engine)
        reports.append(save_batch(dest, cases, runs, version, replay, engine))
        paths.append(dest / v01.REPORT_NAME)
    holdout.run_ids(reports)
    return paths, reports


def start(args):
    engine = getattr(args, "harness_version", "v03")
    version = snapshot.version_name(args.workflow_version or
                                    read_object(ARCHIVE.parents[1] / "config.json")["workflow_version"])
    provided = load_cases(args.cases, default_semantic=True)
    if args.run_case and args.run_case not in provided:
        raise ValueError(f"用例不存在：{args.run_case}。")
    target = {args.run_case: provided[args.run_case]} if args.run_case else provided
    cases = provided if args.replay else v02.freeze_suite(provided)
    holdout_file = getattr(args, "holdout", None)
    holdout_replay = getattr(args, "holdout_replay", None)
    repeats = getattr(args, "holdout_repeats", None)
    if (holdout_replay and not holdout_file) or (holdout_file and bool(holdout_replay) != bool(args.replay)):
        raise ValueError("留出复跑与开发套件必须同为线上或离线。离线留出用 --holdout-replay。")
    if repeats is not None and (not holdout_file or repeats < 2):
        raise ValueError("--holdout-repeats 需要留出套件，且次数至少为 2。")
    config, raw = v02.baseline_config(version, SNAPSHOTS)
    root = ARCHIVE / f"{engine}-rehearsal" if args.replay else ARCHIVE
    batch = v01.new_archive(root, harness_version=engine)
    if holdout_file:
        frozen = batch / holdout.SUITE
        frozen.write_bytes(holdout_file.read_bytes())
        independent = holdout.validate(frozen, cases)
        holdout_sha = holdout.digest(frozen)
    write_json(batch / BASE, config)
    run_set = collect(batch, cases, version, args.replay, engine)
    report = save_batch(batch, cases, run_set, version, args.replay, engine)
    state = {
        "workflow_version": version, "target_cases": list(target), "replay": bool(args.replay),
        "baseline_replay_source": str(args.replay.resolve()) if args.replay else None,
        "configuration_source": str(raw.resolve()), "configuration_sha256": config["definition_sha256"],
        "suite_sha256": fingerprint(cases), "evaluator_sha256": evaluator_lock(),
        "baseline_report_sha256": sha256((batch / v01.REPORT_NAME).read_bytes()).hexdigest(),
        "deployment_note": args.deployment_note,
    }
    if holdout_file:
        repeats = repeats if repeats is not None else 2
        paths, _ = capture_holdout(batch / "holdout-baseline", independent, version, repeats, holdout_replay, engine)
        if holdout.digest(frozen) != holdout_sha:
            raise ValueError("留出用例在采集基线期间发生变化。")
        state["holdout"] = {"suite_sha256": holdout_sha, "repeats": repeats,
                            "reports_sha256": [holdout.digest(path) for path in paths]}
    write_json(batch / f"{engine}-round.json", state)
    statuses = {row["status"] for row in report["cases"].values()}
    status = "fail" if "fail" in statuses else "needs_review" if "needs_review" in statuses else "pass"
    return report | {"status": status, "archive_directory": str(batch), "replay": state["replay"]}


def propose(args):
    engine = getattr(args, "harness_version", "v03")
    batch = round_path(args.batch, engine=engine)
    state = read_object(batch / f"{engine}-round.json")
    if state["evaluator_sha256"] != evaluator_lock():
        raise ValueError("评分代码已变化，请重新采集本轮基线。")
    report_path = batch / v01.REPORT_NAME
    if state["baseline_report_sha256"] != sha256(report_path.read_bytes()).hexdigest():
        raise ValueError("基线报告发生变化，请重新采集本轮基线。")
    contract = acceptance.build(read_object(report_path), state["target_cases"])
    if contract:
        write_json(batch / acceptance.FILENAME, contract)
    proposal = outer.export_batch(
        batch, snapshots=batch if state["replay"] else SNAPSHOTS,
        candidate_version=args.candidate_version, case_ids=state["target_cases"],
        baseline_source=Path(state["configuration_source"]), baseline_snapshot=read_object(batch / BASE),
        allow_model=not state["replay"],
    )
    if contract:
        proposal["acceptance_contract"] = str(batch / acceptance.FILENAME)
        write_json(batch / "outer-proposal.json", {
            key: value for key, value in proposal.items() if key != "proposal_file"
        })
    return proposal


def blocked_by_evidence(result):
    return result["status"] == "needs_review" or any(
        row["code"] in PUBLIC_FAILURES or (
            isinstance(row.get("detail"), dict)
            and row["detail"].get("error_code") == "PSPP_RUNTIME_ERROR"
        ) for row in result["findings"]
    )


def stage_status(results):
    if any(row["status"] == "fail" and not blocked_by_evidence(row) for row in results.values()):
        return "reject"
    if any(blocked_by_evidence(row) for row in results.values()):
        return "needs_review"
    return "pass"


def environment_checks(cases, before, after, note, *, allow_route_change=True):
    changes, blockers = [], []
    for key, case in cases.items():
        if case["expected"]["route"] != "design":
            continue
        old = before[key]["evidence"]
        new = after[key]["evidence"]
        old_budget = old.get("requested_budget", {})
        new_budget = new.get("requested_budget", {})
        for key_name in sorted(old_budget.keys() | new_budget.keys()):
            left, right = old_budget.get(key_name), new_budget.get(key_name)
            if left != right:
                blockers.append({"case_id": key, "field": f"budget.{key_name}",
                                 "reason": "budget_changed" if left is not None and right is not None
                                           else "missing_evidence",
                                 "before": left, "after": right})
        old_phase, new_phase = old.get("phase_environment"), new.get("phase_environment")
        if old_phase and new_phase and old_phase != new_phase:
            change = {"case_id": key, "field": "phase_environment", "before": old_phase, "after": new_phase}
            changes.append(change)
            blockers.append(change | {"reason": "environment_changed"})
        old_proxy, new_proxy = old.get("proxy_environment"), new.get("proxy_environment")
        if old_proxy and new_proxy and old_proxy != new_proxy:
            change = {"case_id": key, "field": "proxy_environment", "before": old_proxy, "after": new_proxy}
            changes.append(change)
            blockers.append(change | {"reason": "environment_changed"})
        expected = case["expected"].get("planning", {}).get("gate_scenario")
        route_change = allow_route_change and expected and old.get("gate_scenario") != expected == new.get("gate_scenario")
        for field in ("gate_scenario", "gate_version", "gate_profile_version", "gate_profile_sha256",
                      "tool_version", "dataset_version"):
            left, right = (row.get("literature", {}).get(field) if field in ("tool_version", "dataset_version")
                           else row.get(field) for row in (old, new))
            if not left or not right:
                blockers.append({"case_id": key, "field": field, "reason": "missing_evidence"})
            elif left != right:
                change = {"case_id": key, "field": field, "before": left, "after": right}
                changes.append(change)
                if not (route_change and note and field in
                        {"gate_scenario", "gate_profile_version", "gate_profile_sha256"}):
                    blockers.append(change | {"reason": "environment_changed"})
    return changes, blockers


def ledger(batch, state, report, action, reason):
    path = (batch if state["replay"] else ARCHIVE) / "v03-version-state.json"
    lock = path.with_suffix(".lock")
    with lock.open("x", encoding="utf-8"):
        pass
    try:
        saved = read_object(path) if path.is_file() else {
            "accepted_version": report["baseline_version"], "history": [],
        }
        current = saved["accepted_version"]
        if action in {"approved", "rolled_back"} and current not in {
            report["baseline_version"], report["candidate_version"]
        }:
            raise ValueError("当前接受版本已变化，请先核对版本档案。")
        if action == "approved":
            saved["accepted_version"] = report["candidate_version"]
        if action == "rolled_back":
            saved["accepted_version"] = report["baseline_version"]
        entry = {
            "action": action, "reason": reason, "baseline_version": report["baseline_version"],
            "candidate_version": report["candidate_version"], "report": report["verification_report"],
            "from_version": current, "accepted_version": saved["accepted_version"],
        }
        saved["history"].append(entry)
        write_json(path, saved)
        return entry | {"version_state": str(path)}
    finally:
        lock.unlink()


def compare_case_signatures(before, after):
    def signature(row):
        return row["status"], {(f["code"], f.get("node"), f["status"]) for f in row["findings"]}

    return [key for key in before if signature(before[key]) != signature(after[key])]


def verify(args):
    engine = getattr(args, "harness_version", "v03")
    batch = round_path(args.batch, engine=engine)
    state = read_object(batch / f"{engine}-round.json")
    filename = f"{engine}-verification.json"
    if bool(args.replay) != state["replay"]:
        raise ValueError("基线与验证必须同为线上或离线回放。")
    if (args.approve or args.rollback) and not (args.reason and args.reason.strip()):
        raise ValueError("批准或回退需要 --reason 记录决定依据。")
    saved = read_object(batch / v01.REPORT_NAME)
    cases = saved["case_definitions"]
    baseline = read_object(batch / BASE)
    old = state["workflow_version"]
    proposal = read_object(batch / "outer-proposal.json")
    if proposal.get("status") != "pending_import" or proposal.get("workflow_version") != old:
        raise ValueError("请先完成本轮 propose 并生成候选文件。")
    new = snapshot.version_name(proposal["candidate"])
    root = ARCHIVE / f"{engine}-rehearsal" if state["replay"] else ARCHIVE
    output = v01.new_archive(root, harness_version=engine)
    report = {
        "harness_version": engine, "baseline_archive": str(batch), "archive_directory": str(output),
        "baseline_version": old, "candidate_version": new, "replay": state["replay"],
        "replay_source": str(args.replay.resolve()) if args.replay else None,
        "verification_report": str(output / filename), "decision": "needs_review",
        "stages": {}, "blockers": [], "deployment_note": args.deployment_note,
    }
    try:
        if (state["evaluator_sha256"] != evaluator_lock() or state["suite_sha256"] != fingerprint(cases)
                or state["baseline_report_sha256"] != sha256((batch / v01.REPORT_NAME).read_bytes()).hexdigest()
                or state["configuration_sha256"] != baseline["definition_sha256"]):
            raise ValueError("判据、评分代码或基线配置发生变化，请重新采集基线。")
        folder = (batch if state["replay"] else SNAPSHOTS) / "candidates" / new
        source = folder / f"workflow-{new}.jsonl"
        review = read_object(folder / "review.json")
        checked = snapshot.build_snapshot(source, new)
        reviewed = review["diff"]
        if (review.get("baseline_batch") != batch.name
                or reviewed["baseline"]["definition_sha256"] != baseline["definition_sha256"]
                or reviewed["candidate"]["source"]["sha256"] != checked["source"]["sha256"]):
            raise ValueError("候选 DSL、审查记录与本轮基线不匹配。")
        if llm_models(baseline) != llm_models(checked):
            raise ValueError("候选改变了冻结的模型配置。")
        diff = snapshot.compare(baseline, checked)
        write_json(output / "configuration-diff.json", diff)
        report["configuration_diff"] = str(output / "configuration-diff.json")
        if not state["replay"] and not all(str(note or "").strip() for note in
                                          (state.get("deployment_note"), args.deployment_note)):
            raise ValueError("请先核对平台基线和当前部署，在 run 和 verify 中填写 --deployment-note。")

        holdout_state = state.get("holdout")
        holdout_replay = getattr(args, "holdout_replay", None)
        if (holdout_replay and not holdout_state) or (holdout_state and bool(holdout_replay) != state["replay"]):
            raise ValueError("留出验证与基线必须同为线上或离线。离线留出用 --holdout-replay。")
        if args.rollback:
            restore(batch, state, saved, cases, args, output, report)
        else:
            contract = acceptance.build(saved, state["target_cases"])
            if contract:
                path = batch / acceptance.FILENAME
                if read_object(path) != contract:
                    raise ValueError("验收约定与冻结基线不一致，请重新执行 propose。")
                scope_passed = acceptance.check_scope(diff)
                report["acceptance_contract"] = {
                    "file": str(path),
                    "scope_status": "pass" if scope_passed else "fail",
                    "cases": {key: row | {"status": "pending"} for key, row in contract["cases"].items()},
                }
                if not scope_passed:
                    raise ValueError("候选改动超出验收约定允许的需求解析系统提示词范围。")
            verify_stages(state, saved, cases, args, output, report, proposal)

        successful = report["decision"] in {"ready_for_promotion", "approved", "rolled_back"}
        if successful and holdout_state:
            verify_holdout(batch, holdout_state, cases, args, output, report, holdout_replay)
        elif successful and "acceptance_contract" in report:
            report["stages"]["holdout"] = {"status": "not_configured"}
            report["decision"] = "needs_review"
            report["blockers"].append("需求解析候选晋升需要独立留出验证，请在 run 阶段提供 --holdout。")
    except (KeyError, OSError, TypeError, ValueError) as exc:
        report["blockers"].append(str(exc))
        report["decision"] = "needs_review"

    write_json(output / filename, report)
    action = {"approved": "approved", "reject": "rejected", "rolled_back": "rolled_back"}.get(report["decision"])
    if action:
        try:
            report["version_decision"] = ledger(
                batch, state, report, action, args.reason or "候选未通过分级回归，保留基线。",
            )
        except (OSError, ValueError) as exc:
            report["decision"] = "needs_review"
            report["blockers"].append(str(exc))
        write_json(output / filename, report)
    return report


def verify_stages(state, baseline, cases, args, output, report, proposal):
    before = baseline["cases"]
    targets = state["target_cases"]
    covered = set(proposal.get("covered_findings", []))
    if not any(row["status"] == "fail" and row["code"] in covered
               for key in targets for row in before[key]["findings"]):
        raise ValueError("基线目标未复现候选声称修复的问题。")
    groups = [
        ("target", {key: cases[key] for key in targets}),
        ("full", {key: cases[key] for key in cases if key not in targets}),
    ]
    report["case_improvements"] = {}
    report["environment_changes"] = []
    for name, suite in groups:
        if not suite:
            report["stages"][name] = {"status": "covered_by_target", "cases": []}
            continue
        dest = output / name
        version = report["candidate_version"]
        engine = report["harness_version"]
        runs = collect(dest, suite, version, args.replay, engine)
        after = save_batch(dest, suite, runs, version, args.replay, engine)["cases"]
        report["case_improvements"].update({key: regress.summarize(before[key], after[key]) for key in suite})
        if "acceptance_contract" in report:
            acceptance.record_results(report["acceptance_contract"]["cases"], after)
        status = stage_status(after)
        changes, blockers = environment_checks(suite, before, after, args.review_note)
        report["environment_changes"].extend(changes)
        report["blockers"].extend(blockers)
        if status == "pass" and blockers:
            status = "needs_review"
        report["stages"][name] = {"status": status, "cases": list(suite),
                                  "report": str(dest / v01.REPORT_NAME)}
        if status != "pass":
            report["decision"] = status
            return
    if args.review_note and report["environment_changes"]:
        report["gate_review_note"] = args.review_note
    report["decision"] = "approved" if args.approve else "ready_for_promotion"


def verify_holdout(batch, state, development, args, output, report, replay):
    cases, baseline_paths, baseline = holdout.load_locked(batch, state, development, v01.REPORT_NAME)
    version = report["baseline_version"] if args.rollback else report["candidate_version"]
    paths, current = capture_holdout(output / "holdout", cases, version, state["repeats"], replay,
                                     report["harness_version"])
    result = holdout.compare(cases, baseline, current, blocked_by_evidence, rollback=args.rollback)
    result.update({
        "current_version": version, "baseline_reports": [str(path) for path in baseline_paths],
        "current_reports": [str(path) for path in paths], "suite_sha256": state["suite_sha256"],
    })
    path = output / "holdout-comparison.json"
    write_json(path, result)
    report["stages"]["holdout"] = {
        "status": result["status"], "report": str(path), "metrics": result["metrics"],
    }
    report["blockers"].extend(result["blockers"])
    if result["status"] != "pass":
        report["decision"] = result["status"]


def restore(batch, state, saved, cases, args, output, report):
    root = output.parent
    previous = []
    engine = report["harness_version"]
    filename = Path(report["verification_report"]).name
    for path in root.glob(f"harness-{engine}-*/{filename}"):
        old = read_object(path)
        if (old.get("baseline_archive") == str(batch) and old.get("candidate_version") == report["candidate_version"]
                and "version_decision" in old):
            previous.append((path, old))
    previous.sort(key=lambda item: item[0].stat().st_mtime_ns, reverse=True)
    if not previous or previous[0][1]["decision"] != "reject":
        raise ValueError("找不到本轮已登记的最近拒绝记录，无法确认回退。")
    report["rejected_report"] = str(previous[0][0])
    dest = output / "rollback"
    version = report["baseline_version"]
    runs = collect(dest, cases, version, args.replay, engine)
    restored = save_batch(dest, cases, runs, version, args.replay, engine)["cases"]
    different = compare_case_signatures(saved["cases"], restored)
    changes, blockers = environment_checks(cases, saved["cases"], restored, None, allow_route_change=False)
    if different:
        blockers.append({"reason": "baseline_behavior_changed", "cases": different})
    if any(blocked_by_evidence(item) for item in restored.values()):
        blockers.append({"reason": "rollback_evidence_incomplete"})
    report["environment_changes"] = changes
    report["blockers"].extend(blockers)
    report["stages"]["rollback"] = {"status": "needs_review" if blockers else "pass",
                                    "cases": list(cases), "report": str(dest / v01.REPORT_NAME)}
    if not blockers:
        report["decision"] = "rolled_back"


def cli(args, parser):
    try:
        result = args.action(args)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        engine = getattr(args, "harness_version", "v03")
        parser.exit(2, f"Harness {engine} 无法完成：{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return {"fail": 1, "reject": 1, "needs_review": 2}.get(result.get("decision", result.get("status")), 0)


def configure(parser):
    steps = parser.add_subparsers(dest="step", required=True)
    first = steps.add_parser("run", help="采集目标及固定套件基线，锁定评分环境")
    first.add_argument("--cases", type=Path, default=v02.CASES / "planning.jsonl")
    first.add_argument("--run-case")
    first.add_argument("--workflow-version")
    first.add_argument("--deployment-note", help="记录已核对的基线部署与 Runtime 端点")
    first.add_argument("--replay", type=Path, help="离线回放指定批次及 --cases 中完整用例")
    first.add_argument("--holdout", type=Path, help="提案前冻结的独立需求解析用例 JSONL")
    first.add_argument("--holdout-repeats", type=int, help="基线及候选分别复跑的次数，默认 2")
    first.add_argument("--holdout-replay", type=Path, help="离线留出基线的 repeat-01 等归档的父目录")
    first.set_defaults(run=cli, action=start)
    second = steps.add_parser("propose", help="生成候选工作流")
    second.add_argument("--batch", type=Path)
    second.add_argument("--candidate-version")
    second.set_defaults(run=cli, action=propose)
    third = steps.add_parser("verify", help="分级验收，或记录批准与回退验证")
    third.add_argument("--batch", type=Path)
    third.add_argument("--replay", type=Path)
    third.add_argument("--deployment-note", help="记录已核对的候选部署，回退时填写已恢复的基线部署")
    third.add_argument("--review-note", help="人工核对预期中的场景切换与对应守门规则配置")
    third.add_argument("--reason", help="批准或回退的理由")
    choice = third.add_mutually_exclusive_group()
    choice.add_argument("--approve", action="store_true", help="测试通过后批准并登记接受版本")
    choice.add_argument("--rollback", action="store_true", help="部署已恢复到基线后复跑验收回退")
    third.add_argument("--holdout-replay", type=Path, help="离线候选或恢复部署的留出复跑归档父目录")
    third.set_defaults(run=cli, action=verify)
