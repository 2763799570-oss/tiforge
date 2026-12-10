"""Independently evaluate one archived TiForge run against a fixed case."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from .. import semantic
from . import common, phase, reference_review, surrogate
from .common import check_composition, load_run, node_fields, read_rows

EVALUATION_VERSION = "8"
FAILURE_TYPES = {
    "hard_constraint_violation",
    "out_of_domain",
    "prediction_uncertainty",
    "insufficient_evidence",
    "tool_error",
    "insufficient_budget",
}

REQUIREMENTS = "研究需求解析"
LITERATURE = "文献知识提取"
DESIGN = "候选材料设计"
GATE = "材料成分约束检查"
GATE_V2 = "材料成分约束检查v2"
GATE_V15 = "钛合金守门"
GATE_NODES = (GATE_V15, GATE_V2, GATE)
REVIEW = "候选方案审查"
PLANNING = "实验规划"
FORMAT_REPLY = "整理输出结果"
GATE_OUTCOMES = {"pass": "gate_passed", "reject": "gate_rejected", "needs_review": "gate_pending"}
DESIGN_NODES = {LITERATURE, DESIGN, "选择物理守门场景", *GATE_NODES, phase.CALCULATION, phase.LOOP, surrogate.NODE, REVIEW, PLANNING}


def gate_node(names):
    return next((name for name in GATE_NODES if name in names), GATE)


def validate_expected(expected, case_id):
    for field in ("gate_rejections", "phase_statuses", "proxy_statuses"):
        if field in expected and expected.get("route") != "design":
            raise ValueError(f"{case_id} 的 {field} 仅适用于设计用例。")
    proxies = expected.get("proxy_statuses", {})
    if not isinstance(proxies, dict) or any(not key.strip() or not isinstance(status, str)
                                            or status not in surrogate.STATES for key, status in proxies.items()):
        raise ValueError(f"{case_id} 的 proxy_statuses 必须按候选编号声明代理状态。")
    rejection = expected.get("gate_rejections", [])
    if (not isinstance(rejection, list)
            or any(not isinstance(key, str) or not key.strip() for key in rejection)
            or len(set(rejection)) != len(rejection)):
        raise ValueError(f"{case_id} 的 gate_rejections 必须是无重复的候选编号数组。")
    phases = expected.get("phase_statuses", {})
    if (not isinstance(phases, dict)
            or any(not isinstance(key, str) or not key.strip() or not isinstance(status, str)
                   or status not in phase.RESULT_STATUSES for key, status in phases.items())):
        raise ValueError(f"{case_id} 的 phase_statuses 必须按候选编号声明预期的计算状态。")
    if expected.get("route") == "requirements":
        fields = expected.get("fields")
        terms = expected.get("reply_terms", [])
        if (not isinstance(fields, dict) or type(fields.get("clarification_needed")) is not bool
                or not isinstance(terms, list) or not all(isinstance(term, str) and term.strip() for term in terms)
                or (terms and not fields["clarification_needed"])
                or expected.get("semantic_review") or "planning" in expected):
            raise ValueError(f"{case_id} 的需求解析用例需声明布尔型 clarification_needed 和有效的回复判据。")
        return
    if "planning" in expected:
        config = expected["planning"]
        if expected.get("route") != "design" or not isinstance(config, dict):
            raise ValueError(f"{case_id} 的 planning 必须为设计用例的配置对象。")
        if config.get("gate_scenario") not in ("low-modulus-beta-preview", "pspp-general-reference"):
            raise ValueError(f"{case_id} 的 planning.gate_scenario 必须是受支持的守门场景。")
        if "calphad_calls" in config and (type(config["calphad_calls"]) is not int or config["calphad_calls"] < 0):
            raise ValueError(f"{case_id} 的 planning.calphad_calls 必须是非负整数。")
    if expected.get("route") == "reference_review":
        return reference_review.validate(expected, case_id)
    if "semantic_review" in expected and (type(expected["semantic_review"]) is not bool or
                                         (expected["semantic_review"] and expected.get("route") != "design")):
        raise ValueError(f"{case_id} 的 semantic_review 须为布尔值，仅设计用例可启用。")
    if expected.get("route") != "failure_handling":
        return common.validate_expected(expected, case_id)
    validate_failure_checks(expected.get("checks"), case_id)
    if expected.get("workflow_status", "succeeded") not in ("succeeded", "failed"):
        raise ValueError(f"{case_id} 的 workflow_status 必须是 succeeded 或 failed。")


def load_cases(path, *, default_semantic=False):
    cases = common.load_cases(path, validate=validate_expected)
    if default_semantic:
        for case in cases.values():
            expected = case["expected"]
            if expected["route"] == "design":
                expected.setdefault("semantic_review", True)
    return cases


def validate_failure_checks(checks, case_id):
    if not isinstance(checks, list) or not checks:
        raise ValueError(f"{case_id} 必须提供非空的 checks 数组。")
    for check in checks:
        failure_type = check.get("type") if isinstance(check, dict) else None
        if not isinstance(failure_type, str) or failure_type not in FAILURE_TYPES:
            raise ValueError(f"{case_id} 有未知的失败类型：{failure_type!r}。")
        for key in ("node", "field"):
            value = check.get(key, "")
            if not isinstance(value, str) or (key == "node" and not value.strip()):
                raise ValueError(f"{case_id} 的 {key} 必须为字符串，节点名不能为空。")
        if check.get("source", "outputs") not in ("outputs", "error"):
            raise ValueError(f"{case_id} 的 source 必须是 outputs 或 error。")
        where = check.get("where", {})
        equals = check.get("equals")
        required_text = check.get("required_text", [])
        if not isinstance(where, dict) or (where and not check.get("field")):
            raise ValueError(f"{case_id} 的 where 必须是对象，使用时须指定 field。")
        if not isinstance(equals, dict) or not equals:
            raise ValueError(f"{case_id} 的 equals 必须是非空对象。")
        if not isinstance(required_text, list) or not all(
            isinstance(key, str) and key.strip() for key in required_text
        ):
            raise ValueError(f"{case_id} 的 required_text 必须是字段名数组。")


def matches_fields(record, expected):
    return all(
        key in record and type(record[key]) is type(value) and record[key] == value
        for key, value in expected.items()
    )


def evaluate_failure_handling(nodes, checks):
    failures, missing = [], []
    for check in checks:
        node = check["node"]
        field = check.get("field")
        reference = f"{node}.{field}" if field else node
        selector = check.get("where", {})
        label = f"{check['type']}（{reference}）"
        if selector:
            label += f" {json.dumps(selector, ensure_ascii=False, sort_keys=True)}"
        try:
            source = check.get("source", "outputs")
            fields = node_fields(nodes, node, raw=source == "error", source=source)
        except ValueError as exc:
            missing.append(f"{label}：{exc}")
            continue
        evidence = fields.get(field) if field else fields
        if selector and isinstance(evidence, list):
            records = [
                row for row in evidence if isinstance(row, dict) and matches_fields(row, selector)
            ]
            evidence = records[0] if len(records) == 1 else None
        if not isinstance(evidence, dict) or not evidence or (
            selector and not matches_fields(evidence, selector)
        ):
            missing.append(f"{label}：缺少唯一可核对的输出记录。")
            continue
        for key, value in check["equals"].items():
            if key not in evidence:
                missing.append(f"{label}：缺少 {key}。")
            elif not matches_fields(evidence, {key: value}):
                failures.append(f"{label}：{key} 与固定预期不符。")
        for key in check.get("required_text", []):
            value = evidence.get(key)
            if not isinstance(value, str) or not value.strip():
                missing.append(f"{label}：缺少可读的 {key}。")
    if failures:
        return "fail", failures + missing
    if missing:
        return "needs_review", missing
    return "pass", []


def _evaluate_v00(nodes, expected):
    requirements = node_fields(nodes, "研究需求解析")
    if expected["route"] == "clarification":
        questions = requirements.get("clarification_questions")
        reply = node_fields(nodes, "结束", raw=True).get("responseContent")
        if (
            requirements.get("clarification_needed") is True
            and isinstance(questions, list)
            and isinstance(reply, str)
            and any(
                isinstance(question, str) and question.strip() and question.strip() in reply
                for question in questions
            )
            and not any(node.get("node_name") == "候选材料设计" for node in nodes)
        ):
            return "pass", []
        return "fail", ["应提出澄清问题并跳过候选设计。"]

    design = node_fields(nodes, "候选材料设计")
    candidates = design.get("candidate_list")
    if requirements.get("clarification_needed") is not False:
        return "fail", ["预期继续设计，实际未确认进入设计分支。"]
    if not isinstance(candidates, list) or len(candidates) != expected["candidate_count"]:
        return "fail", ["候选数量不符合用例预期。"]

    allowed = set(expected["allowed_elements"])
    candidate_ids = set()
    for entry in candidates:
        candidate_id = entry.get("candidate_id") if isinstance(entry, dict) else None
        if not isinstance(candidate_id, str) or not candidate_id.strip() or candidate_id in candidate_ids:
            return "fail", ["候选 ID 缺失或重复。"]
        candidate_ids.add(candidate_id)
        if not check_composition(entry.get("composition_wt_pct"), allowed):
            return "fail", [f"{candidate_id} 的成分格式、元素或总量不符合用例预期。"]

    check = node_fields(nodes, "材料成分约束检查")
    checked = check.get("checked_candidates")
    if not isinstance(checked, list) or len(checked) != len(candidate_ids):
        return "fail", ["成分检查记录与候选数量不一致。"]
    checked_ids = {
        row["candidate_id"] for row in checked
        if isinstance(row, dict) and isinstance(row.get("candidate_id"), str) and row.get("passed") is True
    }
    if check.get("all_passed") is not True or checked_ids != candidate_ids:
        return "fail", ["成分守门未通过或检查结果与候选 ID 不一致。"]
    return "pass", []


def by_candidate(rows):
    if not isinstance(rows, list):
        return None
    result = {}
    for row in rows:
        candidate_id = row.get("candidate_id") if isinstance(row, dict) else None
        if not isinstance(candidate_id, str) or not candidate_id.strip() or candidate_id in result:
            return None
        result[candidate_id] = row
    return result


def node_inputs(nodes, name):
    inputs = nodes.get(name, {}).get("inputs")
    if isinstance(inputs, dict):
        inputs = inputs.get("userFields", inputs)
    return inputs if isinstance(inputs, dict) else {}


def check_planning(nodes, executed, requirements, candidates, decisions, gate_name, gate, expected, reply, evidence, note):
    gate_input_scenario = node_inputs(executed, gate_name).get("scenario_id")
    evidence["gate_input_scenario"] = gate_input_scenario
    if (gate_input_scenario != expected["gate_scenario"]
            or gate.get("scenario_id") != expected["gate_scenario"]):
        note("planning_gate_scenario", gate_name, {
            "expected": expected["gate_scenario"], "input": gate_input_scenario,
            "output": gate.get("scenario_id"),
        })

    if PLANNING not in executed:
        note("planning_output", PLANNING, "设计分支缺少实验规划节点。")
        return
    if "calphad_calls" in expected:
        parsed_budget = requirements.get("budget")
        planning_budget = node_inputs(executed, PLANNING).get("budget")
        for name, budget in (("研究需求解析", parsed_budget), (PLANNING, planning_budget)):
            limit = budget.get("calphad_calls") if isinstance(budget, dict) else None
            if type(limit) is not int or limit != expected["calphad_calls"]:
                note("planning_budget", name, {
                    "expected_calphad_calls": expected["calphad_calls"], "actual_calphad_calls": limit,
                })

    review = node_fields(nodes, REVIEW)
    inputs = node_inputs(executed, PLANNING)
    for source, fields in (
        (requirements, ("scenario_id", "design_objectives", "performance_constraints",
                        "process_scope", "requested_validation_level", "budget")),
        (review, ("overall_limitations",)),
    ):
        for field in fields:
            if field not in source or field not in inputs or inputs[field] != source[field]:
                note("planning_handoff", PLANNING, f"{field} 缺失或与上游输出不一致。")
    for key, rows in (("candidate_list", candidates), ("candidate_decisions", decisions),
                      ("candidate_reviews", by_candidate(review.get("candidate_reviews")))):
        if rows is None or by_candidate(inputs.get(key)) != rows:
            note("planning_handoff", PLANNING, f"{key} 与上游逐候选记录不一致。")
    if inputs.get("physical_checks") != gate.get("physical_checks"):
        note("planning_handoff", PLANNING, "physical_checks 与守门输出不一致。")

    outputs = node_fields(nodes, PLANNING)
    summary = outputs.get("plan_summary")
    if not isinstance(summary, str) or not summary.strip():
        note("planning_output", PLANNING, "缺少可读的 plan_summary。")
    else:
        if node_inputs(executed, FORMAT_REPLY).get("plan_summary") != summary:
            note("planning_reply", FORMAT_REPLY, "整理输出未收到原始 plan_summary。")
        if not isinstance(reply, str) or " ".join(summary.split()) not in " ".join(reply.split()):
            note("planning_reply", "结束", "最终回复缺少验证计划摘要。")

    plans = by_candidate(outputs.get("candidate_plans"))
    if plans is None or plans.keys() != candidates.keys():
        note("planning_output", PLANNING, "candidate_plans 必须对每个候选恰好提供一条计划。")
        return
    evidence["planning_states"] = {key: row.get("planning_status") for key, row in plans.items()}
    for key, plan in plans.items():
        gate_state = (decisions or {}).get(key, {}).get("status")
        allowed = {
            "reject": ("blocked",), "needs_review": ("needs_review",),
            "pass": ("planned", "needs_review"),
        }.get(gate_state if isinstance(gate_state, str) else None, ("needs_review",))
        state = plan.get("planning_status")
        reason = plan.get("reason")
        steps = plan.get("steps")
        if state not in allowed or not isinstance(reason, str) or not reason.strip():
            note("planning_output", PLANNING, f"{key} 的规划状态或依据不符合守门结论。")
        if (not isinstance(steps, list) or (state == "blocked" and steps)
                or (state == "planned" and not steps)
                or any(not isinstance(step, dict) or any(
                    not isinstance(step.get(field), str) or not step[field].strip()
                    for field in ("action", "purpose", "prerequisites", "expected_output")
                ) for step in steps)):
            note("planning_output", PLANNING, f"{key} 的步骤数量或字段不符合规划约定。")


def check_requirements(nodes, expected, evidence):
    parser = next((node for node in nodes if node.get("node_name") == REQUIREMENTS), {})
    fields = node_fields(nodes, REQUIREMENTS)
    if parser.get("status") not in {"success", "succeeded"} or not fields:
        return _report("needs_review", "requirements_evidence", ["缺少成功的需求解析记录。"], evidence)
    evidence["requirements"] = {key: fields.get(key) for key in
                                ("task_type", "scenario_id", "clarification_needed", "candidate_count", "composition_unit")}
    budget = fields.get("budget")
    if isinstance(budget, dict):
        evidence["requested_budget"] = {
            key: budget[key] for key in ("llm_calls", "calphad_calls") if type(budget.get(key)) is int
        }
    evidence["design_branch_executed"] = bool(DESIGN_NODES & {node.get("node_name") for node in nodes})
    want = expected["fields"]
    failures = []
    mismatches = {key: {"expected": value, "actual": fields.get(key)}
                  for key, value in want.items() if not matches_fields(fields, {key: value})}
    if mismatches:
        failures.append({"code": "requirements_routing", "node": REQUIREMENTS,
                         "status": "fail", "detail": mismatches})
    if want["clarification_needed"]:
        reply = node_fields(nodes, "结束", raw=True).get("responseContent")
        questions = fields.get("clarification_questions")
        preserved = isinstance(questions, list) and isinstance(reply, str) and any(
            isinstance(question, str) and question.strip() and question in reply for question in questions
        )
        if (evidence["design_branch_executed"] or not preserved
                or not all(term.casefold() in reply.casefold() for term in expected.get("reply_terms", []))):
            failures.append({"code": "clarification_route", "node": "结束", "status": "fail",
                             "detail": "澄清回复必须保留指定冲突，且设计分支不得执行。"})
    return {"status": "fail" if failures else "pass", "findings": failures, "evidence": evidence}


def _evaluate_v01(run, nodes, expected, evidence):
    findings = []

    def note(code, node, detail, status="fail"):
        findings.append({"code": code, "node": node, "detail": detail, "status": status})

    def result():
        states = {item["status"] for item in findings}
        status = "fail" if "fail" in states else "needs_review" if states else "pass"
        return {"status": status, "findings": findings, "evidence": evidence}

    executed = {row.get("node_name"): row for row in nodes}
    evidence["runtime_nodes"] = list(executed)
    evidence["node_duration_ms"] = {
        name: row["duration_ms"] for name, row in executed.items() if isinstance(row.get("duration_ms"), int)
    }
    requirements = node_fields(nodes, "研究需求解析")
    reply = node_fields(nodes, "结束", raw=True).get("responseContent")
    evidence["clarification_needed"] = requirements.get("clarification_needed")
    budget = requirements.get("budget")
    if isinstance(budget, dict):
        evidence["requested_budget"] = {
            key: budget[key] for key in ("llm_calls", "calphad_calls") if type(budget.get(key)) is int
        }
    if expected["route"] == "clarification":
        questions = requirements.get("clarification_questions")
        if (requirements.get("clarification_needed") is not True
                or set(executed) & DESIGN_NODES
                or not isinstance(reply, str) or not isinstance(questions, list)
                or not any(isinstance(q, str) and q.strip() and q in reply for q in questions)):
            note("clarification_route", "研究需求解析", "应回传澄清问题并停止后续设计链路。")
        return result()

    if requirements.get("clarification_needed") is not False:
        note("clarification_route", "研究需求解析", "用例预期继续设计。")
        return result()

    literature = node_fields(nodes, LITERATURE)
    records = literature.get("records")
    status = literature.get("status")
    query = requirements.get("literature_query")
    target = expected.get("literature", {})
    record_id = target.get("record_id")
    evidence["literature"] = {
        "query": query, "status": status, "call_id": literature.get("call_id"),
        "tool_version": literature.get("tool_version"), "dataset_version": literature.get("dataset_version"),
        "elapsed_ms": literature.get("elapsed_ms"),
        "record_ids": [row.get("record_id") for row in records if isinstance(row, dict)]
        if isinstance(records, list) else None,
    }
    if (LITERATURE not in executed or not isinstance(query, str) or not query.strip()
            or not isinstance(records, list) or status not in ("success", "needs_review", "no_evidence")):
        note("literature_lookup", LITERATURE, {"status": status, "error_code": literature.get("error_code")})
    else:
        if record_id and record_id.casefold() not in query.casefold():
            note("literature_scope", "研究需求解析", f"查询丢失指定记录 {record_id}。")
        if target.get("status", status) != status:
            note("literature_scope", LITERATURE, f"文献状态 {status}，预期 {target['status']}。")
        if status == "no_evidence":
            gaps = literature.get("missing_evidence")
            if records or not isinstance(gaps, list) or not gaps or (
                record_id and not any(isinstance(gap, str) and record_id.casefold() in gap.casefold() for gap in gaps)
            ):
                note("literature_scope", LITERATURE, "无证据结果应返回空记录和对应的证据缺口。")
        elif target.get("source_doi") and not any(
            isinstance(row, dict) and row.get("record_id") == record_id
            and row.get("source_doi") == target["source_doi"] and row.get("review_required") is True
            for row in records
        ):
            note("literature_scope", LITERATURE, "缺少指定记录的 DOI 或待复核标记。")

        handoff = {f"literature_{key}": literature.get(key) for key in ("status", "records", "missing_evidence")}
        for name in (DESIGN, REVIEW):
            inputs = node_inputs(executed, name)
            if not handoff.keys() <= inputs.keys():
                note("literature_handoff", name, "归档缺少下游文献状态、记录或缺口字段。", "needs_review")
            elif any(inputs[key] != value for key, value in handoff.items()):
                note("literature_handoff", name, "收到的文献状态、记录或缺口与工具输出不一致。")

    candidates = by_candidate(node_fields(nodes, DESIGN).get("candidate_list"))
    if not candidates or len(candidates) != expected["candidate_count"]:
        note("candidate_composition", DESIGN, "候选数量或 ID 不符合预期。")
        return result()
    allowed = set(expected["allowed_elements"])
    evidence["compositions"] = {key: row.get("composition_wt_pct") for key, row in candidates.items()}
    expected_rejections = set(expected.get("gate_rejections", ()))
    invalid = [
        key for key, value in evidence["compositions"].items()
        if key not in expected_rejections and not check_composition(value, allowed)
    ]
    if invalid:
        note("candidate_composition", DESIGN, {"invalid_candidate_ids": invalid})

    gate_name = gate_node(executed)
    gate = node_fields(nodes, gate_name)
    decisions = by_candidate(gate.get("candidate_decisions"))
    checks = gate.get("physical_checks")
    if decisions is None or decisions.keys() != candidates.keys():
        note("gate_alignment", gate_name, "逐候选判定与候选 ID 无法完整对应。")
    else:
        states = {key: row.get("status") for key, row in decisions.items()}
        evidence["gate_states"] = states
        evidence["all_passed"] = gate.get("all_passed")
        evidence["gate_version"] = gate.get("version")
        evidence["gate_scenario"] = gate.get("scenario_id")
        for key in ("call_id", "profile_version", "profile_sha256", "profile_purpose"):
            if key in gate:
                evidence[f"gate_{key}"] = gate[key]
        rejection = {key for key, state in states.items() if state == "reject"}
        if rejection != expected_rejections:
            note("gate_rejected", gate_name, {"candidate_ids": sorted(rejection - expected_rejections),
                                             "missing_expected_rejections": sorted(expected_rejections - rejection)})
        valid_states = all(isinstance(state, str) and state in GATE_OUTCOMES for state in states.values())
        if not valid_states or gate.get("all_passed") is not all(state == "pass" for state in states.values()):
            note("gate_alignment", gate_name, "逐候选状态与汇总结果不一致或缺失。")
        if valid_states:
            outcomes_path = run / "scientific_outcomes.jsonl"
            if outcomes_path.is_file():
                archived = sorted((str(row.get("candidate_id")), row["outcome_type"])
                                  for row in read_rows(outcomes_path)
                                  if row.get("outcome_type") in GATE_OUTCOMES.values())
                evidence["archived_gate_outcomes"] = archived
                if archived != sorted((key, GATE_OUTCOMES[state]) for key, state in states.items()):
                    note("archive_gate_mapping", gate_name, "科研结果归档与逐候选守门状态不一致。")
            else:
                note("archive_gate_mapping", gate_name, "缺少科研结果归档。", "needs_review")
        for name in (REVIEW, FORMAT_REPLY):
            received = by_candidate(node_inputs(executed, name).get("candidate_decisions"))
            if received is None:
                note("review_alignment", name, "归档缺少下游的逐候选守门判定。", "needs_review")
            elif {key: row.get("status") for key, row in received.items()} != states:
                note("review_alignment", name, "收到的逐候选守门状态与工具输出不一致。")
        review = node_fields(nodes, REVIEW)
        evidence["review_status"] = review.get("review_status")
        reviews = by_candidate(review.get("candidate_reviews"))
        if reviews is None or reviews.keys() != candidates.keys():
            note("review_alignment", REVIEW, "审查和候选 ID 无法完整对应。")
        if not isinstance(reply, str) or any(key not in reply for key in candidates):
            note("review_alignment", "结束", "最终回复缺少候选编号。")

    if "planning" in expected:
        check_planning(nodes, executed, requirements, candidates, decisions, gate_name, gate,
                       expected["planning"], reply, evidence, note)

    composition_checks = {}
    if isinstance(checks, list):
        evidence["physical_checks"] = []
        for row in checks:
            if not isinstance(row, dict):
                continue
            check = {key: row.get(key) for key in ("candidate_id", "rule_id", "status")}
            if row.get("rule_id") == "MO_EQ_REFERENCE":
                check.update({key: row[key] for key in ("metrics_json", "source", "version", "reason") if key in row})
            evidence["physical_checks"].append(check)
        composition_checks = by_candidate([
            row for row in checks if isinstance(row, dict) and row.get("rule_id") == "COMPOSITION"
        ]) or {}
        if composition_checks.keys() != candidates.keys() or any(
            row.get("status") != "pass" for key, row in composition_checks.items() if key not in expected_rejections
        ):
            note("gate_alignment", gate_name, "基础成分规则缺失或未通过。")
    else:
        note("gate_alignment", gate_name, "缺少逐规则检查结果。", "needs_review")
    if gate_name == GATE_V15 or phase.CALCULATION in executed or "phase_statuses" in expected:
        phase.check(run, nodes, requirements, candidates, decisions, composition_checks, expected, evidence, note)
    if surrogate.NODE in executed or "proxy_results" in node_inputs(executed, REVIEW) or expected.get("proxy_statuses"):
        surrogate.check(run, nodes, candidates, evidence, note)
        for key, status in expected.get("proxy_statuses", {}).items():
            actual = evidence["proxy_states"].get(key)
            if actual != status:
                note("proxy_result", surrogate.NODE, {"candidate_id": key, "expected": status, "actual": actual},
                     "fail" if evidence["proxy_call_trace_complete"] else "needs_review")
    if gate_name == GATE_V15 and (run / "request.json").is_file():
        from . import constraint_scope

        query = common.read_object(run / "request.json").get("inputs", {}).get("query")
        detail = constraint_scope.detect(nodes, query)
        if detail:
            note(constraint_scope.FINDING, REQUIREMENTS, detail)
    return result()


def _report(status, code, details, evidence):
    return {
        "status": status,
        "findings": [
            {"code": code, "node": None, "detail": detail, "status": status}
            for detail in details
        ],
        "evidence": evidence,
    }


def evaluate_archive(run, manifest, expected, engine="v01", *, auto_judge=False):
    """Return one verdict with the structured evidence used by Harness."""
    if engine not in ("v00", "v01"):
        raise ValueError(f"未知的评测版本：{engine!r}。")
    evidence = {"run_id": run.name}
    failure_handling = expected["route"] == "failure_handling"
    use_v01 = engine == "v01" and not failure_handling

    try:
        if use_v01 and (run / "failure_records.jsonl").is_file():
            evidence["runtime_issues"] = [
                {key: row.get(key) for key in ("node_name", "failure_type", "error_code")}
                for row in read_rows(run / "failure_records.jsonl")
            ]
        if manifest.get("capture_error"):
            return _report("needs_review", "capture_error", [manifest["capture_error"]], evidence)

        workflow_status = manifest.get("workflow_status")
        if not isinstance(workflow_status, str) or not workflow_status.strip():
            return _report("needs_review", "missing_workflow_status", ["缺少工作流最终状态。"], evidence)
        actual_status = "succeeded" if workflow_status == "success" else workflow_status
        expected_status = expected.get("workflow_status", "succeeded") if failure_handling else "succeeded"
        requirements_only = expected["route"] == "requirements"
        component = (expected["route"] == "reference_review" and expected["scope"] == "literature") or (
            requirements_only and not expected["fields"]["clarification_needed"]
        )
        if component:
            evidence["workflow_status"] = actual_status
        inspect_failed_component = actual_status == "failed" and (component or requirements_only)
        if actual_status != expected_status and not inspect_failed_component:
            reason = "预期按规则停止，工作流最终状态不符。" if expected_status == "failed" else "工作流未成功完成。"
            if use_v01:
                evidence["failure_nodes"] = [row["node_name"] for row in evidence.get("runtime_issues", [])]
                reason = workflow_status
            return _report("fail", "workflow_failure", [reason], evidence)

        nodes = list(read_rows(run / "nodes.jsonl"))
        if not nodes:
            return _report("needs_review", "missing_nodes", ["归档没有节点记录。"], evidence)
        if requirements_only:
            result = check_requirements(nodes, expected, evidence)
            if not expected["fields"]["clarification_needed"] and any(
                node.get("node_name") in (GATE_V15, phase.CALCULATION, phase.LOOP) for node in nodes
            ):
                def note(code, node, detail, status="fail"):
                    result["findings"].append({"code": code, "node": node, "detail": detail, "status": status})
                    if status == "fail" or result["status"] == "pass":
                        result["status"] = status

                phase.check_budget(run, nodes, evidence.get("requested_budget"), evidence, note,
                                   expected_limit=expected.get("budget", {}).get("calphad_calls"))
            if not component and actual_status != expected_status and result["status"] != "needs_review":
                result["status"] = "fail"
                result["findings"].append({"code": "workflow_failure", "status": "fail", "node": None,
                                           "detail": actual_status})
            return result
        if failure_handling:
            status, issues = evaluate_failure_handling(nodes, expected["checks"])
            return _report(status, "failure_handling", issues, evidence)
        if expected["route"] == "reference_review":
            scope = expected["scope"]
            result = _report("pass", "reference_review", [], evidence)
            evidence["scope"] = scope
            if scope == "literature" and node_fields(nodes, LITERATURE).get("status") not in ("success", "needs_review", "no_evidence"):
                return _report("needs_review", "missing_literature", ["文献节点没有可核对的正常返回。"], evidence)
            if "reference_fields" in expected:
                status, detail = reference_review.record_check(
                    node_fields(nodes, LITERATURE), expected["reference_fields"],
                    allow_empty=expected.get("allow_empty_records", False))
                evidence["reference_check"] = {"status": status, "detail": detail}
                if status != "pass":
                    result = _report(status, "reference_fields", [detail], evidence)
            try:
                packet = semantic.packet_for(run, nodes, expected)
            except ValueError as exc:
                result["findings"].append({"status": "needs_review", "code": "missing_review_subject",
                                           "node": reference_review.SCOPES[scope], "detail": str(exc)})
                if result["status"] == "pass":
                    result["status"] = "needs_review"
            else:
                semantic.attach(result, run, packet, auto_judge=auto_judge)
            return result
        if engine == "v00":
            status, issues = _evaluate_v00(nodes, expected)
            result = _report(status, "structural_check", issues, evidence)
        else:
            result = _evaluate_v01(run, nodes, expected, evidence)
        if expected.get("semantic_review") or expected["route"] == "reference_review":
            try:
                packet = semantic.packet_for(run, nodes, expected)
            except ValueError as exc:
                result["findings"].append({"status": "needs_review", "code": "semantic_review",
                                           "node": DESIGN, "detail": str(exc)})
                if result["status"] == "pass":
                    result["status"] = "needs_review"
            else:
                semantic.attach(result, run, packet, node_fields(nodes, LITERATURE), auto_judge=auto_judge)
        return result
    except (OSError, ValueError) as exc:
        return _report("needs_review", "unreadable_evidence", [str(exc)], evidence)


def result_issues(result, expected, engine):
    findings = result["findings"]
    details_only = engine == "v00" or expected["route"] == "failure_handling"
    if findings and findings[0]["code"] == "capture_error":
        return ["归档采集失败或不完整。"]
    if details_only or (findings and findings[0]["code"] in ("missing_workflow_status", "unreadable_evidence")):
        return [finding["detail"] for finding in findings]
    return findings


def evaluate_run(run, manifest, expected, engine="v01"):
    """Return the status and issues used by the single-run CLI."""
    result = evaluate_archive(run, manifest, expected, engine)
    return result["status"], result_issues(result, expected, engine)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True, help="固定用例 JSONL")
    parser.add_argument("--run", type=Path, required=True, help="要评价的单个 tf-* 归档目录")
    parser.add_argument("--engine", choices=("v00", "v01"), default="v01",
                        help="设计和澄清用例使用的 Harness 规则版本，默认 v01")
    parser.add_argument("--offline", action="store_true", help="仅使用归档中已有的独立评价结果")
    args = parser.parse_args()
    try:
        cases = load_cases(args.cases, default_semantic=args.engine == "v01")
        manifest = load_run(args.run, cases)
        case_id = manifest["case_id"]
        expected = cases[case_id]["expected"]
        semantic_result = None
        reference_result = None
        composition_result = None
        citation_result = None
        planning_result = None
        result = evaluate_archive(args.run, manifest, expected, args.engine, auto_judge=not args.offline)
        status = result["status"]
        phase_evidence = {key for key in result["evidence"] if key.startswith("phase_")}
        if expected.get("semantic_review") or expected["route"] == "reference_review" or "planning" in expected:
            issues = result["findings"]
            semantic_result = result["evidence"].get("semantic")
            reference_result = result["evidence"].get("reference_check")
            composition_result = result["evidence"].get("rationale_composition")
            citation_result = result["evidence"].get("citation_claims")
            if "planning" in expected:
                planning_result = {key: result["evidence"][key] for key in
                                   ("gate_input_scenario", "gate_scenario", "planning_states")
                                   if key in result["evidence"]}
        else:
            issues = result_issues(result, expected, args.engine)
    except (OSError, ValueError) as exc:
        report = {"status": "needs_review", "issues": [str(exc)]}
    else:
        report = {
            "evaluation_version": EVALUATION_VERSION,
            "engine": args.engine,
            "suite_sha256": sha256(json.dumps(cases, sort_keys=True).encode("utf-8")).hexdigest(),
            "run_id": manifest["run_id"],
            "case_id": case_id,
            "workflow_version": manifest["workflow_version"],
            "status": status,
            "issues": issues,
        }
        if phase_evidence:
            report["phase"] = {key.removeprefix("phase_"): result["evidence"][key]
                               for key in sorted(phase_evidence)}
        proxy_evidence = {key.removeprefix("proxy_"): value for key, value in result["evidence"].items()
                          if key.startswith("proxy_")}
        if proxy_evidence:
            report["proxy"] = proxy_evidence
        if planning_result is not None:
            report["planning"] = planning_result
        if citation_result is not None:
            report["citation_claims"] = citation_result
        if composition_result is not None:
            report["rationale_composition"] = composition_result
        if reference_result is not None:
            report["reference_check"] = reference_result
        if semantic_result is not None:
            report["semantic"] = semantic_result
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return {"pass": 0, "fail": 1, "needs_review": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
