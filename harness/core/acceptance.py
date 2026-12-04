"""Freeze and verify the acceptance criteria for requirements-routing changes."""

from .evaluate import REQUIREMENTS


FILENAME = "acceptance-contract.json"
FINDING = "requirements_routing"
FIELD = "system_prompt"


def build(baseline, targets):
    """Derive the contract from the frozen baseline and its case definitions."""
    cases = baseline["case_definitions"]
    results = baseline["cases"]
    fixes = {}
    for key in targets:
        expected = cases[key]["expected"]
        if expected["route"] != "requirements" or expected["fields"]["clarification_needed"] is not False:
            continue
        for finding in results[key]["findings"]:
            if (finding["code"] == FINDING and finding["status"] == "fail"
                    and finding.get("node") == REQUIREMENTS
                    and finding["detail"] == {"clarification_needed": {"expected": False, "actual": True}}):
                fixes[key] = finding
                break
    if not fixes:
        return None

    checks = {}
    for key, case in cases.items():
        expected = case["expected"]
        if key in fixes:
            kind = "fix_false_clarification"
        elif (expected["route"] == "requirements" and expected["fields"]["clarification_needed"]
              and results[key]["status"] == "pass"):
            kind = "preserve_conflict_clarification"
        else:
            continue
        checks[key] = {
            "kind": kind,
            "expected": expected,
            "baseline_run_id": results[key]["evidence"]["run_id"],
            "baseline_status": results[key]["status"],
        }
        if key in fixes:
            checks[key]["first_deviation"] = fixes[key]
    return {
        "finding": FINDING,
        "allowed_change": {"node": REQUIREMENTS, "field": f"configs.{FIELD}"},
        "cases": checks,
    }


def check_scope(diff):
    changes = list(diff["node_changes"].values())
    if len(changes) != 1 or diff["workflow_changes"]:
        return False
    change = changes[0]
    return (change["change"] == "modified" and change["name"] == REQUIREMENTS
            and set(change["prompts"]) == {FIELD}
            and not change["inputs"] and not change["other_diff"])


def record_results(checks, results):
    for key in checks.keys() & results.keys():
        result = results[key]
        checks[key].update({
            "status": result["status"],
            "candidate_run_id": result["evidence"].get("run_id"),
            "findings": result["findings"],
        })
