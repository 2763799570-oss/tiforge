"""Detect candidate-specific composition targets leaking into shared gate rules."""

from decimal import Decimal, InvalidOperation
import re

from .common import node_fields
from .evaluate import DESIGN, GATE_V15 as GATE, REQUIREMENTS, by_candidate


FINDING = "candidate_composition_constraint_scope"
SOURCE_TARGET = re.compile(
    r"\s*(C\d+)\s*(?:为|[:：])?\s*([A-Z][a-z]?)\s*[:：]?\s*(\d+(?:\.\d+)?)",
    re.ASCII,
)


def detect(nodes, query):
    requirements = node_fields(nodes, REQUIREMENTS)
    constraints = requirements.get("element_constraints")
    if (not isinstance(query, str) or requirements.get("clarification_needed") is not False
            or not isinstance(constraints, list)
            or constraints != node_fields(nodes, GATE, source="inputs").get("element_constraints")):
        return None

    candidates = by_candidate(node_fields(nodes, DESIGN).get("candidate_list")) or {}
    gate = node_fields(nodes, GATE)
    decisions = by_candidate(gate.get("candidate_decisions")) or {}
    physical_checks = gate.get("physical_checks")
    if not isinstance(physical_checks, list):
        return None
    compositions = by_candidate([
        row for row in physical_checks
        if isinstance(row, dict) and row.get("rule_id") == "COMPOSITION"
    ]) or {}
    targets = {}
    for constraint in constraints:
        if (not isinstance(constraint, dict) or constraint.get("strength") != "hard"
                or constraint.get("constraint_type") != "target"):
            continue
        source = constraint.get("source_text")
        match = SOURCE_TARGET.match(source) if isinstance(source, str) else None
        if not match:
            continue
        candidate_id, element, text_value = match.groups()
        if (element != constraint.get("element") or not re.search(rf"\b{candidate_id}\b", query)
                or decisions.get(candidate_id, {}).get("status") != "reject"
                or compositions.get(candidate_id, {}).get("status") != "reject"):
            continue
        composition = candidates.get(candidate_id, {}).get("composition_wt_pct")
        if not isinstance(composition, str):
            continue
        try:
            parts = dict(part.strip().split(":", 1) for part in composition.split(","))
            value = Decimal(text_value)
            if Decimal(constraint.get("target_value")) != value or Decimal(parts[element].strip()) != value:
                continue
        except (InvalidOperation, KeyError, TypeError, ValueError):
            continue
        targets.setdefault(element, {})[candidate_id] = text_value
    conflicts = {
        element: values for element, values in targets.items()
        if len({Decimal(value) for value in values.values()}) > 1
    }
    return {"candidate_targets_in_global_constraints": conflicts} if conflicts else None


def update_prompt(node, replacements):
    prompt = node["configs"]["system_prompt"]
    if node["type"] != "LLM" or any(prompt.count(anchor) != 1 for anchor in replacements):
        raise ValueError(f"无法唯一定位 {node['name']} 的候选成分约束规则。")
    for anchor, replacement in replacements.items():
        prompt = prompt.replace(anchor, replacement, 1)
    node["configs"]["system_prompt"] = prompt


def repair(requirements, design):
    update_prompt(requirements, {
        "识别用户提出的各元素含量限制，填写 element_constraints。": (
            "element_constraints 只填写作用于所有候选的元素含量约束。"
            "先确定作用对象，再判断硬性或软性。"
            "按候选编号、名称或顺序给定的配方是待处理输入；明确只作用于某个候选的要求只属于该候选。"
            "两者均不得写入全局 element_constraints。没有共同含量约束时返回 []。\n"
            "例如，原样审查 C01 为 Ti 63.5、Nb 36.5 和 C02 为 Ti 72、Nb 28，各配方由候选设计"
            "节点从同一个原始 query 分别读取。额外指定“所有候选 Nb 至少 25 wt.%”时，只提取这条共同下限。"
            "已明确归属的配方和限制不写入 unparsed_requirements。"
        ),
        "8. 同一元素存在多个约束时，分别记录并检查冲突。": (
            "8. 同一元素存在多个约束时，按作用对象检查冲突。"
            "对每个候选，核对全局约束及该候选自己的约束；不同候选的数值差异不构成冲突。"
        ),
        "1. 用户明确提出的硬性成分约束相互矛盾。": (
            "1. 用户提出且作用于同一候选的硬性成分约束相互矛盾。"
            "独立待审查配方数值不同不构成冲突；给定配方与验收规则不符是守门应报告的检查结果。"
        ),
    })
    heading = "## 三、元素选择与成分设计\n\n"
    update_prompt(design, {heading: heading + (
        "element_constraints 是整轮共同约束；仅适用于某个候选的要求应从原始 query 按编号或顺序读取，"
        "只用于该候选。\n"
        "用户明确要求原样审查、核验或计算给定配方时，将各配方分别写入 candidate_list，"
        "保留原编号和成分数值，遵照接口单位和格式。不得合并、归一化、补余量或更换成分。"
        "当某个原始配方与检查规则不符时，仍将原值交给守门，只作为待审核输入。"
        "以下构造配方的规则用于生成新候选；真正需要澄清时仍遵从澄清字段。\n\n"
    )})
