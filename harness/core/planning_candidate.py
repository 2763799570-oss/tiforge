"""Create a candidate for verified experiment-planning wiring failures."""

import ast
from copy import deepcopy

from .candidate import TARGET_NAME, load_baseline, prepare_candidate, publish_candidate
from .evaluate import FORMAT_REPLY, GATE_V2, PLANNING


SCENARIOS = {"low-modulus-beta-preview", "pspp-general-reference"}
ROUTER_NAME = "选择物理守门场景"
ROUTER_CODE = """def main(args: dict) -> dict:
    task_type = args.get("task_type")
    scenario = "low-modulus-beta-preview" if task_type == "low_modulus" else "pspp-general-reference"
    return {"scenario_id": scenario}
"""
REPLY_RETURN = '    return {"reply": "\\n\\n".join(section for section in sections if section)'
SUMMARY_BLOCK = '''    plan_summary = (args.get("plan_summary") or "").strip()
    if candidates and plan_summary:
        sections.append("验证计划：" + plan_summary)

'''


def unique(rows, key, value):
    matches = [row for row in rows if row.get(key) == value]
    if len(matches) != 1:
        raise ValueError(f"DSL 中无法唯一定位 {value}。")
    return matches[0]


def reference(node, field):
    return {
        "type": "ref",
        "content": {"ref_node_id": node["id"], "ref_var_name": field, "source": "user"},
        "hint": "",
    }


def add_router(dsl, requirements, gate, formatter):
    scenario = unique(gate["inputs"], "name", "scenario_id")
    if scenario["value"]["type"] != "literal" or scenario["value"]["content"] not in SCENARIOS:
        raise ValueError("守门场景已使用其他配置，请先审查基线 DSL。")
    task_type = unique(requirements["outputs"], "name", "task_type")
    if task_type["type"] != "string":
        raise ValueError("需求解析的 task_type 必须为字符串。")
    edges = [edge for edge in dsl["edges"] if edge.get("target") == gate["id"]]
    if len(edges) != 1 or "branch" in edges[0] or edges[0].get("exception_branch"):
        raise ValueError("守门入口必须有一条普通连线。")

    router_id = "node_outer_gate_scenario"
    if any(node["id"] == router_id for node in dsl["nodes"]) or router_id in dsl["layouts"]:
        raise ValueError("基线中已有物理守门路由节点。")
    gate_layout = dsl["layouts"][gate["id"]]
    router = {
        "id": router_id,
        "name": ROUTER_NAME,
        "type": "Code",
        "inputs": [deepcopy(scenario) | {"name": "task_type", "value": reference(requirements, "task_type")}],
        "outputs": [deepcopy(task_type) | {"name": "scenario_id", "description": "物理守门场景"}],
        "configs": deepcopy(formatter["configs"]) | {"code": ROUTER_CODE},
    }
    dsl["nodes"].append(router)
    dsl["layouts"][router_id] = {"x": gate_layout["x"] - 240, "y": gate_layout["y"]}
    edges[0]["target"] = router_id
    dsl["edges"].append({"source": router_id, "exception_branch": False, "target": gate["id"]})
    scenario["value"] = reference(router, "scenario_id")

    prompt = requirements["configs"]["system_prompt"]
    anchor = "1. 只记录无法可靠解析的用户原始要求。"
    if prompt.count(anchor) != 1:
        raise ValueError("无法定位需求解析的未解析需求规则。")
    requirements["configs"]["system_prompt"] = prompt.replace(
        anchor,
        anchor + "\n   low-modulus-beta-preview 和 pspp-general-reference 是已知的物理守门场景标识。"
        "明确的场景标识由工作流根据 task_type 路由，不写入 unparsed_requirements。"
        "其他确实无法解析的要求仍应保留。",
    )


def bind_summary(dsl, planning, formatter):
    summary = unique(planning["outputs"], "name", "plan_summary")
    if summary["type"] != "string" or not any(
        edge.get("source") == planning["id"] and edge.get("target") == formatter["id"]
        for edge in dsl["edges"]
    ):
        raise ValueError("缺少实验规划到整理输出结果的连线或字符串摘要。")
    code = formatter["configs"]["code"]
    if any(row.get("name") == "plan_summary" for row in formatter["inputs"]) or code.count(REPLY_RETURN) != 1:
        raise ValueError("无法安全定位整理输出结果的摘要接线或返回语句。")
    formatter["inputs"].append({
        "name": "plan_summary", "type": "string", "description": summary["description"],
        "required": False, "source": "user", "reflection": False,
        "value": reference(planning, "plan_summary"),
    })
    code = code.replace(REPLY_RETURN, SUMMARY_BLOCK + REPLY_RETURN)
    ast.parse(code)
    formatter["configs"]["code"] = code


def generate(args, issues):
    baseline, records, workflow = load_baseline(args.directory, args.baseline, args.dsl)
    dsl = workflow["dsl"]
    formatter = unique(dsl["nodes"], "name", FORMAT_REPLY)
    if formatter["type"] != "Code":
        raise ValueError("整理输出结果必须是 Code 节点。")
    changes = []
    if "planning_gate_scenario" in issues:
        requirements = unique(dsl["nodes"], "name", TARGET_NAME)
        gate = unique(dsl["nodes"], "name", GATE_V2)
        add_router(dsl, requirements, gate, formatter)
        changes.append({
            "finding": "planning_gate_scenario",
            "nodes": [TARGET_NAME, ROUTER_NAME, GATE_V2],
            "change": "按 task_type 路由守门场景，并排除已经识别的守门场景说明。",
        })
    if "planning_reply" in issues:
        planning = unique(dsl["nodes"], "name", PLANNING)
        bind_summary(dsl, planning, formatter)
        changes.append({
            "finding": "planning_reply", "nodes": [FORMAT_REPLY],
            "change": "绑定实验规划 plan_summary 并追加至设计分支 reply。",
        })
    filename, payload, diff = prepare_candidate(baseline, records, args.candidate)
    return publish_candidate(args.directory / "candidates" / args.candidate, filename, payload, {
        "stage": "pending_import", "baseline_batch": args.batch.name, "changes": changes, "diff": diff,
    })
