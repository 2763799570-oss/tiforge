"""Check the v17 candidate-level surrogate response and review handoff."""

import json

from . import phase
from .common import node_fields


NODE = "代理预测"
STATES = {"ok", "review_required", "invalid_request"}
UNITS = {"UTS_MPa": "MPa", "YS_MPa": "MPa", "E_GPa": "GPa", "elong_pct": "percentage_point"}
ENVIRONMENT = ("api_version", "model_version", "data_manifest_hash")


def object_value(value):
    value = json.loads(value) if isinstance(value, str) else value
    if not isinstance(value, dict):
        raise ValueError("代理结果必须为 JSON 对象。")
    return value


def result(value):
    row = object_value(value)
    key = row.get("candidate_id")
    status = row.get("decision_status")
    recommendation = row.get("recommendation")
    predictions = row.get("predictions")
    if not isinstance(key, str) or not key.strip() or row.get("task_id") != key.strip():
        raise ValueError("代理回包中的 candidate_id 和 task_id 不一致。")
    if not isinstance(status, str) or status not in STATES or not isinstance(recommendation, str) or not recommendation:
        raise ValueError("代理回包缺少有效状态或建议。")
    if not isinstance(predictions, dict) or (status == "invalid_request" and predictions):
        raise ValueError("预测结果格式错误，或非法请求返回了预测。")
    flags = {
        "prediction_available": bool(predictions),
        "can_use_as_screening_reference": bool(predictions),
        "can_auto_enter_screening": status == "ok" and bool(predictions),
        "requires_human_review": status == "review_required",
        "needs_request_correction": status == "invalid_request",
        "screening_only": True,
        "auto_final_accept": False,
    }
    if (status == "ok" and not predictions) or any(row.get(k) is not v for k, v in flags.items()):
        raise ValueError("代理状态、初筛或复核标记与返回内容不一致。")
    if any(not isinstance(row.get(k), list) or any(not isinstance(v, str) for v in row[k])
           for k in ("quality_flags", "ood_flags", "uncertainty_flags")):
        raise ValueError("代理回包缺少有效的风险标记。")
    for target, prediction in predictions.items():
        expected_unit = UNITS.get(target)
        if (expected_unit is None or not isinstance(prediction, dict)
                or prediction.get("unit") != expected_unit):
            raise ValueError(f"{target} 的预测目标或单位不符。")
        median, interval = prediction.get("median"), prediction.get("pi90")
        if (not isinstance(interval, list) or len(interval) != 2
                or not all(phase.number(x) for x in [median, *interval])
                or not interval[0] <= median <= interval[1]):
            raise ValueError(f"{target} 的预测中位数或 90% 区间无效。")
    return row


def call_result(call):
    inputs = phase.fields(call.get("inputs"))
    outputs = phase.fields(call.get("outputs"))
    row = result(outputs.get("proxy_result"))
    if any(outputs.get(k) != row[k] for k in ("candidate_id", "decision_status", "recommendation")):
        raise ValueError("代理节点外层字段和 proxy_result 不一致。")
    if inputs.get("candidate_id") != row["candidate_id"]:
        raise ValueError("代理请求和回包的候选编号不一致。")
    return row


def by_candidate(values):
    if not isinstance(values, list):
        raise ValueError("proxy_results 必须是数组。")
    indexed = {}
    for value in values:
        row = result(value)
        key = row["candidate_id"]
        if key in indexed:
            raise ValueError(f"代理结果编号重复：{key}。")
        indexed[key] = row
    return indexed


def check(run, nodes, candidates, evidence, note):
    calls, complete = phase.read_calls(run, nodes, NODE)
    evidence["proxy_call_count"] = len(calls)
    evidence["proxy_call_trace_complete"] = complete
    observed, attempted, environments = {}, set(), set()
    for call in calls:
        inputs = phase.fields(call.get("inputs"))
        key = inputs.get("candidate_id")
        if not isinstance(key, str) or key not in candidates or key in attempted:
            note("proxy_alignment", NODE, "代理调用缺少已知的唯一候选编号。")
            continue
        attempted.add(key)
        if inputs.get("composition_wt_pct") != candidates[key].get("composition_wt_pct"):
            note("proxy_alignment", NODE, {"candidate_id": key, "reason": "代理调用的配方与候选不符"})
        if call.get("error"):
            note("proxy_result", NODE, {"candidate_id": key, "reason": "代理工具调用异常"})
        try:
            row = call_result(call)
        except ValueError as exc:
            note("proxy_result", NODE, {"candidate_id": key, "reason": str(exc)},
                 "fail" if phase.fields(call.get("outputs")) else "needs_review")
            continue
        observed[key] = row
        if inputs.get("contexts_json") in ("{}", {}) and row["decision_status"] != "invalid_request":
            if (row["decision_status"], row["recommendation"], row["prediction_available"]) != (
                "review_required", "needs_process_info", False
            ):
                note("proxy_result", NODE, {"candidate_id": key, "reason": "空工艺应要求补充信息且无预测"})
        identifiers = tuple(row.get(k) for k in ENVIRONMENT)
        if all(isinstance(x, str) and x.strip() for x in identifiers):
            environments.add(identifiers)
        else:
            note("proxy_environment", NODE, {"candidate_id": key, "reason": "代理版本或数据哈希缺失"},
                 "needs_review")

    evidence["proxy_states"] = {key: row["decision_status"] for key, row in observed.items()}
    evidence["proxy_recommendations"] = {key: row["recommendation"] for key, row in observed.items()}
    evidence["proxy_environment"] = [dict(zip(ENVIRONMENT, entry)) for entry in sorted(environments)]
    if not complete:
        note("proxy_trace", NODE, "缺少可独立核对的代理调用轨迹。", "needs_review")
    loop = node_fields(nodes, phase.LOOP)
    review = node_fields(nodes, phase.REVIEW, source="inputs")
    if "proxy_results" not in loop or "proxy_results" not in review:
        note("proxy_handoff", phase.REVIEW, "循环输出或审查输入缺少 proxy_results。", "needs_review")
        return
    try:
        aggregated = by_candidate(loop["proxy_results"])
        received = by_candidate(review["proxy_results"])
    except ValueError as exc:
        note("proxy_handoff", phase.REVIEW, str(exc))
        return
    if received != aggregated or not received.keys() <= candidates.keys() or (complete and received != observed):
        note("proxy_handoff", phase.REVIEW, "工具回包、循环聚合与审查输入的代理结果不一致。")
    loop_inputs = node_fields(nodes, phase.LOOP, source="inputs")
    items = loop_inputs.get("arrLoopVar", loop_inputs.get("arr_loop_var"))
    if complete and isinstance(items, list):
        loop_ids = {row.get("candidate_id") for row in items
                    if isinstance(row, dict) and isinstance(row.get("candidate_id"), str)}
        if loop_ids != attempted:
            note("proxy_alignment", NODE, "代理调用未覆盖循环实际收到的候选。")
