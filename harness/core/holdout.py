"""Validate independent requirements-routing cases and compare repeated runs."""

from collections import Counter
from hashlib import sha256

from .common import read_object
from .evaluate import load_cases


SUITE = "holdout-cases.jsonl"
BUDGET_KEYS = ("llm_calls", "calphad_calls")
METRICS = ("passed", "false_clarification", "missed_conflict", "other_failure", "insufficient_evidence")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def validate(path, development):
    cases = load_cases(path)

    def query(case):
        value = case["inputs"].get("query")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{case['case_id']} 必须提供非空 query。")
        return "".join(value.casefold().split())

    used = {query(case) for case in development.values() if "query" in case["inputs"]}
    counts = Counter()
    for key, case in cases.items():
        normalized = query(case)
        if key in development or normalized in used:
            raise ValueError(f"留出用例 {key} 的 ID 或问题与已有用例重复。")
        used.add(normalized)
        expected = case["expected"]
        if expected["route"] != "requirements":
            raise ValueError(f"留出用例 {key} 必须使用 requirements 判据。")
        conflict = expected["fields"]["clarification_needed"]
        if conflict and not expected.get("reply_terms"):
            raise ValueError(f"留出冲突用例 {key} 必须声明最终澄清应包含的词。")
        budget = expected.get("budget")
        if (not isinstance(budget, dict) or set(budget) != set(BUDGET_KEYS)
                or any(type(budget[field]) is not int or budget[field] < 0 for field in BUDGET_KEYS)):
            raise ValueError(f"留出用例 {key} 必须冻结明确的 llm_calls 和 calphad_calls 非负整数预算。")
        counts[conflict] += 1
    if min(counts[True], counts[False]) < 2:
        raise ValueError("留出套件至少需要两条正常设计请求和两条硬约束冲突请求。")
    return cases


def trials(directory, repeats):
    return [directory / f"repeat-{index:02}" for index in range(1, repeats + 1)]


def run_ids(reports):
    identifiers = [row["evidence"]["run_id"] for report in reports for row in report["cases"].values()]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("留出用例的多次复跑不能复用同一次运行归档。")
    return set(identifiers)


def load_locked(batch, state, development, report_name):
    path = batch / SUITE
    if digest(path) != state["suite_sha256"]:
        raise ValueError("留出用例内容已变化，请重新采集基线。")
    cases = validate(path, development)
    paths = [folder / report_name for folder in trials(batch / "holdout-baseline", state["repeats"])]
    if [digest(path) for path in paths] != state["reports_sha256"]:
        raise ValueError("留出基线报告已变化，请重新采集基线。")
    return cases, paths, [read_object(path) for path in paths]


def outcome(case, result, blocked):
    evidence = result["evidence"]
    expected = case["expected"]
    conflict = expected["fields"]["clarification_needed"]
    actual = evidence.get("requirements", {}).get("clarification_needed")
    budget = evidence.get("requested_budget", {})
    if blocked(result) or type(actual) is not bool:
        behavior = "insufficient_evidence"
    elif conflict and (not actual or evidence["design_branch_executed"]):
        behavior = "missed_conflict"
    elif not conflict and actual:
        behavior = "false_clarification"
    else:
        behavior = "passed" if result["status"] == "pass" else "other_failure"
    return {
        "run_id": evidence["run_id"], "behavior": behavior, "budget": budget,
        "budget_status": ("matched" if budget == expected["budget"] else
                          "missing" if set(budget) != set(BUDGET_KEYS) else "different"),
        "findings": result["findings"],
    }


def compare(cases, baseline, current, blocked, *, rollback=False):
    if len(baseline) != len(current) or run_ids(baseline) & run_ids(current):
        raise ValueError("留出对照必须使用两组等次数、相互独立的运行。")
    metrics = {side: dict.fromkeys(METRICS, 0) for side in ("baseline", "current")}
    comparisons, blockers = [], []
    rejected = False
    for repetition, (old, new) in enumerate(zip(baseline, current), start=1):
        for key, case in cases.items():
            entry = {"case_id": key, "repeat": repetition, "expected_budget": case["expected"]["budget"]}
            for side, report in (("baseline", old), ("current", new)):
                row = outcome(case, report["cases"][key], blocked)
                entry[side] = row
                metrics[side][row["behavior"]] += 1
                if row["budget_status"] != "matched":
                    blockers.append({"case_id": key, "repeat": repetition, "side": side,
                                     "reason": f"holdout_budget_{row['budget_status']}"})
                if row["behavior"] == "insufficient_evidence":
                    blockers.append({"case_id": key, "repeat": repetition, "side": side,
                                     "reason": "holdout_evidence_incomplete"})
            comparisons.append(entry)
            actual = entry["current"]["behavior"]
            if rollback:
                if actual != entry["baseline"]["behavior"]:
                    blockers.append({"case_id": key, "repeat": repetition, "reason": "holdout_behavior_changed"})
            elif actual not in {"passed", "insufficient_evidence"}:
                rejected = True
    status = "reject" if rejected else "needs_review" if blockers else "pass"
    return {"status": status, "repeats": len(baseline), "metrics": metrics,
            "comparisons": comparisons, "blockers": blockers}
