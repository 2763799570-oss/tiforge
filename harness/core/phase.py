"""Validate calls to the Ti–Nb phase-equilibrium tool and their downstream handoff."""

import ast
from decimal import Decimal
import json
import math

from .common import check_composition, node_fields, read_rows


CALCULATION = "计算评估"
LOOP = "循环"
REVIEW = "候选方案审查"
SCENARIO = "ti-nb-binary-equilibrium"
RESULT_FIELDS = ("candidate_id", "status", "reason", "equilibria")
ENVIRONMENT_FIELDS = ("scenario_id", "database_version", "database_sha256", "profile_sha256")
RESULT_STATUSES = {"calculated", "needs_review", "error", "skipped"}


def fields(value):
    if isinstance(value, dict):
        result = value.get("userFields", value)
        if isinstance(result, dict):
            return result
    return {}


def read_calls(run, nodes, node_name=CALCULATION):
    """Use normalized invocations, with a raw-event fallback for v15 archives."""
    calls = [node for node in nodes if node.get("node_name") == node_name]
    if calls and all(node.get("invoke_id") and type(node.get("loop_index")) is int for node in calls):
        return calls, True
    source = run / "raw_events.jsonl" if run is not None else None
    if source is None or not source.is_file():
        return calls, not calls

    messages = {}
    complete = False
    starts = 0
    for event in read_rows(source):
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        kind = event.get("event")
        if kind == "workflow_finished":
            complete = True
        if kind == "node_started" and data.get("node_name") == node_name:
            starts += 1
        if kind != "workflow_node_message" or data.get("componentName") != node_name:
            continue
        node_id, invoke_id = data.get("componentId"), data.get("invokeId")
        if not node_id or not invoke_id:
            continue
        call = messages.setdefault((node_id, invoke_id), {
            "node_id": node_id, "invoke_id": invoke_id, "loop_index": data.get("loopIndex"),
        })
        for key in ("inputs", "outputs", "error"):
            if data.get(key):
                call[key] = data[key]
    if messages:
        return list(messages.values()), complete and starts == len(messages)
    return calls, complete and not starts and not calls


def equilibrium(row):
    if isinstance(row, str):
        if len(row) > 16384:
            raise ValueError("单个温度点的记录过长。")
        try:
            row = json.loads(row)
        except json.JSONDecodeError:
            # AgentArts v15 emits Python-style text for each nested record.
            try:
                row = ast.literal_eval(row)
            except (SyntaxError, ValueError, RecursionError) as exc:
                raise ValueError("温度点无法解析。") from exc
    if not isinstance(row, dict):
        raise ValueError("温度点必须是对象。")
    return row


def number(value):
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def phase_result(value):
    row = json.loads(value) if isinstance(value, str) else value
    if not isinstance(row, dict) or not isinstance(row.get("candidate_id"), str) or not row["candidate_id"].strip():
        raise ValueError("计算记录缺少候选编号。")
    status = row.get("status")
    if not isinstance(status, str) or status not in RESULT_STATUSES:
        raise ValueError("无法识别计算状态。")
    reason = row.get("reason")
    if reason is None and status == "calculated":
        reason = ""
    if not isinstance(reason, str) or (status != "calculated" and not reason.strip()):
        raise ValueError("未完成的计算记录缺少原因。")
    series = row.get("equilibria", [])
    if not isinstance(series, list) or (status == "calculated") != bool(series):
        raise ValueError("计算状态与温度点记录不一致。")
    series = [equilibrium(item) for item in series]
    seen = set()
    for item in series:
        temperature = item.get("temperature_k")
        fractions = item.get("phase_mole_fractions")
        if not number(temperature) or temperature <= 0 or temperature in seen:
            raise ValueError("计算温度无效或重复。")
        if (not isinstance(fractions, dict) or not fractions
                or any(not isinstance(name, str) or not name.strip() or not number(amount)
                       or not -1e-12 <= amount <= 1 + 1e-12 for name, amount in fractions.items())
                or not math.isclose(sum(fractions.values()), 1, abs_tol=1e-6)):
            raise ValueError("相摩尔分数必须在 0–1 之间并合计为 1。")
        seen.add(temperature)
    return dict(zip(RESULT_FIELDS, (row["candidate_id"], status, reason, series)))


def indexed_results(values):
    if not isinstance(values, list):
        raise ValueError("逐候选计算结果必须为数组。")
    result = {}
    for value in values:
        row = phase_result(value)
        key = row["candidate_id"]
        if key in result:
            raise ValueError(f"计算结果重复：{key}。")
        result[key] = row
    return result


def binary_composition(value):
    if not isinstance(value, str) or not check_composition(value, {"Ti", "Nb"}):
        return None
    parts = {element.strip(): Decimal(amount.strip())
             for element, amount in (part.split(":", 1) for part in value.split(","))}
    return parts if parts.keys() == {"Ti", "Nb"} else None


def requested(requirements):
    level = requirements.get("requested_validation_level")
    if level == "calphad":
        return True
    tools = requirements.get("requested_tools")
    return level == "multi_stage" and isinstance(tools, list) and any(
        isinstance(tool, str) and any(term in tool.casefold() for term in
                                      ("calphad", "thermo-calc", "相平衡"))
        for tool in tools
    )


def check_budget(run, nodes, budget, evidence, note, *, expected_limit=None):
    calls, complete = read_calls(run, nodes)
    evidence["phase_call_count"] = len(calls)
    evidence["phase_call_trace_complete"] = complete
    evidence["phase_calls"] = [{
        "candidate_id": fields(call.get("inputs")).get("candidate_id"),
        "invoke_id": call.get("invoke_id"),
        "loop_index": call.get("loop_index"),
        "status": fields(call.get("outputs")).get("status"),
    } for call in calls]
    declared = budget.get("calphad_calls") if isinstance(budget, dict) else None
    limits = [limit for limit in (declared, expected_limit) if type(limit) is int and limit >= 0]
    if limits and len(calls) > min(limits):
        note("phase_budget", CALCULATION, {"limit": min(limits), "observed_calls": len(calls)})
    if not complete:
        note("phase_trace", CALCULATION, "归档缺少可独立计数的计算调用轨迹。", "needs_review")
    return calls, complete


def check(run, nodes, requirements, candidates, decisions, composition_checks, expected, evidence, note):
    budget = requirements.get("budget")
    expected_limit = expected.get("planning", {}).get("calphad_calls")
    calls, complete = check_budget(run, nodes, budget, evidence, note, expected_limit=expected_limit)
    states = {key: row.get("status") for key, row in (decisions or {}).items()}
    compositions = {key: binary_composition(row.get("composition_wt_pct")) for key, row in candidates.items()}
    eligible = {
        key for key, composition in compositions.items()
        if composition and states.get(key) in ("pass", "needs_review")
        and composition_checks.get(key, {}).get("status") == "pass"
    }
    allowed = requested(requirements)
    declared = budget.get("calphad_calls") if isinstance(budget, dict) else None
    limit = min((n for n in (declared, expected_limit) if type(n) is int and n >= 0), default=len(eligible))
    invalid_budget = type(declared) is not int or declared < -1
    if allowed and invalid_budget:
        note("phase_budget", CALCULATION, "相平衡任务缺少有效的 CALPHAD 预算字段。", "needs_review")

    observed, attempted, environment = {}, set(), set()
    for call in calls:
        inputs, outputs = fields(call.get("inputs")), fields(call.get("outputs"))
        key = inputs.get("candidate_id")
        if not isinstance(key, str) or key not in candidates:
            note("phase_alignment", CALCULATION, "实际计算调用缺少已知的候选编号。")
            continue
        if key in attempted:
            note("phase_admission", CALCULATION, {"candidate_id": key, "reason": "重复调用"})
        attempted.add(key)
        if not allowed or invalid_budget or not limit or key not in eligible:
            reasons = []
            if not allowed:
                reasons.append("本轮未请求相平衡计算")
            if invalid_budget or not limit:
                reasons.append("预算不允许调用")
            if key not in eligible:
                reasons.append("守门、基础成分或 Ti–Nb 适用域未通过")
            note("phase_admission", CALCULATION, {"candidate_id": key, "reasons": reasons})
        formula = inputs.get("composition_wt_pct")
        original = candidates[key].get("composition_wt_pct")
        same = formula == original or (compositions[key] is not None and binary_composition(formula) == compositions[key])
        if not same or inputs.get("scenario_id") != SCENARIO:
            note("phase_alignment", CALCULATION, {"candidate_id": key, "reason": "计算配方或场景与候选不符"})
        if call.get("error") or fields(call.get("outputs")).get("status") == "error":
            note("phase_tool", CALCULATION, {"candidate_id": key, "reason": outputs.get("reason") or "计算工具异常"})
        try:
            row = phase_result(outputs)
            if row["candidate_id"] != key or row["status"] == "skipped":
                raise ValueError("真实调用的回包编号或状态与调用不一致。")
        except ValueError as exc:
            note("phase_alignment", CALCULATION, {"candidate_id": key, "reason": str(exc)},
                 "fail" if outputs else "needs_review")
            continue
        observed[key] = row
        if row["status"] == "calculated":
            identifiers = tuple(outputs.get(field) for field in ENVIRONMENT_FIELDS)
            if all(isinstance(value, str) and value for value in identifiers) and identifiers[0] == SCENARIO:
                environment.add(identifiers)
            else:
                note("phase_environment", CALCULATION, {"candidate_id": key, "reason": "缺少或无法确认计算环境指纹"},
                     "needs_review")

    if complete and allowed and not invalid_budget and len(attempted & eligible) < min(limit, len(eligible)):
        note("phase_admission", CALCULATION, {"eligible_candidate_ids": sorted(eligible),
                                             "attempted_candidate_ids": sorted(attempted), "limit": limit})

    evidence["phase_states"] = {key: row["status"] for key, row in observed.items()}
    evidence["phase_environment"] = [dict(zip(ENVIRONMENT_FIELDS, row)) for row in sorted(environment)]
    for key, status in expected.get("phase_statuses", {}).items():
        actual = evidence["phase_states"].get(key, "skipped" if key not in attempted else None)
        if key not in candidates or status != actual:
            note("phase_result", CALCULATION, {"candidate_id": key, "expected": status, "actual": actual},
                 "fail" if complete else "needs_review")

    loop = node_fields(nodes, LOOP).get("equilibria_by_candidate")
    review = node_fields(nodes, REVIEW, source="inputs").get("phase_results")
    try:
        received = indexed_results(review)
        aggregated = indexed_results(loop) if loop is not None else {}
    except ValueError as exc:
        note("phase_handoff", REVIEW, str(exc), "needs_review" if review is None else "fail")
        return
    received_calls = {key: value for key, value in received.items() if value["status"] != "skipped"}
    if (not received.keys() <= candidates.keys()
            or any(key in attempted for key in received.keys() - received_calls.keys())
            or (received != aggregated and (loop is not None or received_calls))
            or (complete and received_calls != observed)):
        note("phase_handoff", REVIEW, "审查、循环聚合或逐次工具回包的候选与结果不一致。")
