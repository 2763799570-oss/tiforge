"""Create a candidate for verified experiment-planning wiring failures."""

import ast
from copy import deepcopy

from . import constraint_scope
from .candidate import TARGET_NAME, load_baseline, prepare_candidate, publish_candidate
from .evaluate import DESIGN, FORMAT_REPLY, PLANNING, gate_node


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


def route_scenario(dsl, requirements, gate, formatter):
    scenario = unique(gate["inputs"], "name", "scenario_id")
    task_type = unique(requirements["outputs"], "name", "task_type")
    if task_type["type"] != "string":
        raise ValueError("需求解析的 task_type 必须为字符串。")
    edges = [edge for edge in dsl["edges"] if edge.get("target") == gate["id"]]
    if len(edges) != 1 or "branch" in edges[0] or edges[0].get("exception_branch"):
        raise ValueError("守门入口必须有一条普通连线。")

    design = unique(dsl["nodes"], "name", DESIGN)
    existing = [node for node in dsl["nodes"] if node.get("name") == ROUTER_NAME]
    if len(existing) > 1:
        raise ValueError("基线中存在多个物理守门路由节点。")
    if scenario["type"] != "string":
        raise ValueError("守门的 scenario_id 必须为字符串。")
    value = scenario["value"]
    literal = value["type"] == "literal" and value["content"] in SCENARIOS
    if existing:
        router = existing[0]
        entry = [edge for edge in dsl["edges"] if edge.get("target") == router["id"]]
        if (router["type"] != "Code" or len(entry) != 1 or entry[0].get("source") != design["id"]
                or "branch" in entry[0] or entry[0].get("exception_branch")
                or edges[0].get("source") != router["id"]):
            raise ValueError("已有路由节点的拓扑与候选设计、物理守门的接线不一致。")
        router_input = unique(router["inputs"], "name", "task_type")
        router_output = unique(router["outputs"], "name", "scenario_id")
        if router_input["type"] != "string" or router_output["type"] != "string":
            raise ValueError("已有路由节点的 task_type 和 scenario_id 必须为字符串。")
        if ast.dump(ast.parse(router["configs"]["code"])) != ast.dump(ast.parse(ROUTER_CODE)):
            raise ValueError("已有路由节点使用自定义代码，请核对场景映射。")
        target = reference(router, "scenario_id")
        if not literal and not same_source(value, target):
            raise ValueError("守门场景引用了其他来源，请核对现有绑定。")
        desired = reference(requirements, "task_type")
        if not same_source(router_input["value"], desired):
            router_input["value"] = desired
        if not same_source(value, target):
            scenario["value"] = target
    else:
        if not literal or edges[0].get("source") != design["id"]:
            raise ValueError("守门入口或场景已有其他配置，请先审查基线 DSL。")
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
    guidance = (
        "low-modulus-beta-preview 和 pspp-general-reference 是已知的物理守门场景标识。"
        "明确的场景标识由工作流根据 task_type 路由，不写入 unparsed_requirements。"
        "其他确实无法解析的要求仍应保留。"
    )
    if guidance not in prompt:
        if prompt.count(anchor) != 1:
            raise ValueError("无法定位需求解析的未解析需求规则。")
        requirements["configs"]["system_prompt"] = prompt.replace(anchor, anchor + "\n   " + guidance)


def same_source(value, target):
    return value.get("type") == "ref" and value.get("content") == target["content"]


def bind_summary(dsl, planning, formatter):
    summary = unique(planning["outputs"], "name", "plan_summary")
    if summary["type"] != "string" or not any(
        edge.get("source") == planning["id"] and edge.get("target") == formatter["id"]
        for edge in dsl["edges"]
    ):
        raise ValueError("缺少实验规划到整理输出结果的连线或字符串摘要。")
    code = formatter["configs"]["code"]
    inputs = [row for row in formatter["inputs"] if row.get("name") == "plan_summary"]
    value = reference(planning, "plan_summary")
    if len(inputs) > 1 or (inputs and inputs[0]["type"] != "string"):
        raise ValueError("整理输出结果的 plan_summary 输入配置不明确。")
    if SUMMARY_BLOCK not in code:
        if "plan_summary" in code or code.count(REPLY_RETURN) != 1:
            raise ValueError("整理输出结果使用自定义摘要逻辑，请先审查代码。")
        code = code.replace(REPLY_RETURN, SUMMARY_BLOCK + REPLY_RETURN)
        ast.parse(code)
        formatter["configs"]["code"] = code
    if inputs:
        if not same_source(inputs[0]["value"], value):
            inputs[0]["value"] = value
    else:
        formatter["inputs"].append({
            "name": "plan_summary", "type": "string", "description": summary["description"],
            "required": False, "source": "user", "reflection": False, "value": value,
        })


def permit_exploratory_design(requirements):
    prompt = requirements["configs"]["system_prompt"]
    replacements = {
        "6. 用户只要求设计钛合金，却没有提出任何具体设计目标时，设置为 unspecified，并要求用户澄清。":
            "6. 未给出性能目标时，task_type 仍为 unspecified。若应用、候选数量与成分单位明确，"
            "用户要求候选及设计理由或验证计划，且无硬约束冲突，则继续初步设计。"
            "将假设和待确认的性能目标写入 assumptions，不虚构性能阈值。",
        "6. 设计任务无法识别，无法确定需要执行哪类钛合金设计。":
            "6. 缺少必要信息且无法在明确假设下给出初步候选时，需要澄清。"
            "已具备上述初步设计条件时，task_type=unspecified 本身不阻断；真实硬约束冲突仍须澄清。",
    }
    if any(prompt.count(anchor) != 1 for anchor in replacements):
        raise ValueError("需求解析提示词与已核对的两处澄清规则不一致。")
    for before, after in replacements.items():
        prompt = prompt.replace(before, after)
    requirements["configs"]["system_prompt"] = prompt


def generate(args, issues):
    baseline, records, workflow = load_baseline(
        args.directory, args.baseline, args.dsl, baseline_snapshot=getattr(args, "baseline_snapshot", None),
    )
    changes = []
    unapplied = {}
    for issue in sorted(issues):
        before = workflow["dsl"]
        dsl = deepcopy(before)
        try:
            if issue == "requirements_routing":
                requirements = unique(dsl["nodes"], "name", TARGET_NAME)
                if requirements["type"] != "LLM":
                    raise ValueError("研究需求解析必须是 LLM 节点。")
                permit_exploratory_design(requirements)
                nodes = [TARGET_NAME]
                action = "允许约束明确的初步候选设计继续，保留硬约束冲突澄清。"
            elif issue == constraint_scope.FINDING:
                requirements = unique(dsl["nodes"], "name", TARGET_NAME)
                design = unique(dsl["nodes"], "name", DESIGN)
                constraint_scope.repair(requirements, design)
                nodes = [TARGET_NAME, DESIGN]
                action = "保留逐候选原始配方，仅将共同成分约束传给守门。"
            else:
                formatter = unique(dsl["nodes"], "name", FORMAT_REPLY)
                if formatter["type"] != "Code":
                    raise ValueError("整理输出结果必须是 Code 节点。")
                if issue == "planning_gate_scenario":
                    requirements = unique(dsl["nodes"], "name", TARGET_NAME)
                    gate_name = gate_node({node["name"] for node in dsl["nodes"]})
                    gate = unique(dsl["nodes"], "name", gate_name)
                    route_scenario(dsl, requirements, gate, formatter)
                    nodes = [TARGET_NAME, ROUTER_NAME, gate_name]
                    action = "按 task_type 路由守门场景，并排除已经识别的守门场景说明。"
                else:
                    planning = unique(dsl["nodes"], "name", PLANNING)
                    bind_summary(dsl, planning, formatter)
                    nodes = [FORMAT_REPLY]
                    action = "绑定实验规划 plan_summary 并追加至设计分支 reply。"
        except (KeyError, SyntaxError, TypeError, ValueError) as exc:
            unapplied[issue] = str(exc)
            continue
        if dsl == before:
            unapplied[issue] = "基线已包含该接线和代码，请核对部署版本及实际节点输入输出。"
            continue
        workflow["dsl"] = dsl
        changes.append({"finding": issue, "nodes": nodes, "change": action})

    if not changes:
        return {
            "status": "needs_review", "unapplied_findings": unapplied, "covered_findings": [],
            "generation_error": "当前基线没有可自动应用的改动，请查看 unapplied_findings。",
        }
    filename, payload, diff = prepare_candidate(baseline, records, args.candidate)
    review = {
        "stage": "pending_import", "baseline_batch": args.batch.name, "changes": changes,
        "unapplied_findings": unapplied, "diff": diff,
    }
    result = publish_candidate(args.directory / "candidates" / args.candidate, filename, payload, review)
    return result | {"covered_findings": [row["finding"] for row in changes], "unapplied_findings": unapplied}
