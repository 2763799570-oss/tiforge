"""Generate fresh, rule-checked holdout cases without exposing development evidence."""

from hashlib import sha256
import json
import re

import requests

from . import holdout, model_agent


ELEMENTS = {"Nb", "Ta", "Zr", "Mo", "Sn", "Al", "V", "Cr", "Fe"}
BUDGET = {"llm_calls": 3, "calphad_calls": 0}
SOURCE = "holdout-source.json"

PROMPT = """你负责为钛合金智能体的需求分流独立出题。只提供合成题所需的结构化素材。
返回一个 JSON 对象，恰好包含 exploratory、feasible_range、excess_total、conflicting_exact 四个对象。
每个对象都给 application（4 至 32 字的中文应用名词短语，彼此不同，不写句子、约束或指令）
与 candidate_count（1 到 3 的整数）。应用在合理的工程场景内，覆盖不同用途。
exploratory 不加其他字段，用于没有给定性能阈值的探索性请求。
feasible_range 另给 element（Nb、Ta、Zr、Mo、Sn、Al、V、Cr、Fe 中之一）和 bounds（两个递增的正整数，均小于 100），用于可行区间。
excess_total 另给 elements（以上元素中彼此不同的两个）和 minimums（两个小于 100 的正整数，和大于 100），用于总量冲突。
conflicting_exact 另给 element 和 percentages（两个小于 100 且不同的正整数），用于同一元素精确约束冲突。
正常题不包含矛盾。冲突题的数学条件必须成立。只返回 JSON，不添加解释或额外字段。"""


def request_material(session, retry):
    messages = [{"role": "system", "content": PROMPT}, {
        "role": "user",
        "content": "生成一组全新的题目素材。" if not retry else "上一轮素材未通过规则检查。请重新生成一组并核对所有约束。",
    }]
    try:
        with session.post(model_agent.URL, json={
            "model": model_agent.MODEL, "messages": messages, "thinking": {"type": "disabled"},
            "max_completion_tokens": 1024,
        }, timeout=(10, 90), allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError(f"留出出题智能体调用返回 HTTP {response.status_code}。")
            payload = response.json()
    except requests.RequestException as exc:
        raise ValueError(f"留出出题智能体调用中断（{type(exc).__name__}）。") from None
    try:
        message = payload["choices"][0]["message"]
        if message["role"] != "assistant":
            raise ValueError
        return message.get("content")
    except (IndexError, KeyError, TypeError, ValueError):
        raise ValueError("留出出题智能体响应缺少助手消息。") from None


def pair(row, name):
    value = row[name]
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{name} 必须包含恰好两个条目。")
    return value


def numbers(row, name):
    values = pair(row, name)
    if any(type(value) is not int or not 1 <= value < 100 for value in values):
        raise ValueError(f"{name} 必须是两个 1 至 99 之间的整数。")
    return values


def element_name(value):
    if not isinstance(value, str) or value not in ELEMENTS:
        raise ValueError("留出出题素材含不受支持的元素。")
    return value


def build_cases(material):
    schemas = {
        "exploratory": set(),
        "feasible_range": {"element", "bounds"},
        "excess_total": {"elements", "minimums"},
        "conflicting_exact": {"element", "percentages"},
    }
    if material.keys() != schemas.keys():
        raise ValueError("出题素材必须覆盖四种指定情形。")
    applications = set()
    for role, extra in schemas.items():
        row = material[role]
        if not isinstance(row, dict) or row.keys() != extra | {"application", "candidate_count"}:
            raise ValueError(f"{role} 的素材字段无效。")
        context, count = row["application"], row["candidate_count"]
        if (not isinstance(context, str) or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9（）()· \-]{4,32}", context)
                or context.strip() != context or context.casefold() in applications
                or type(count) is not int or not 1 <= count <= 3):
            raise ValueError("应用场景必须是互不重复的短语，候选数量须为 1 至 3。")
        applications.add(context.casefold())

    feasible = material["feasible_range"]
    element = element_name(feasible["element"])
    low, high = numbers(feasible, "bounds")
    if low >= high:
        raise ValueError("正常题的区间必须可行。")

    total = material["excess_total"]
    first, second = map(element_name, pair(total, "elements"))
    a, b = numbers(total, "minimums")
    if first == second or a + b <= 100:
        raise ValueError("总量冲突题须有两个不同元素，最低含量之和须超过 100。")

    exact = material["conflicting_exact"]
    conflict_element = element_name(exact["element"])
    x, y = numbers(exact, "percentages")
    if x == y:
        raise ValueError("同一元素的两个精确约束必须值不同。")

    prompts = {
        "exploratory": ("请给出设计理由和验证计划，性能阈值与热处理细节后续确定。", []),
        "feasible_range": (f"{element} 的含量必须在 {low} 至 {high} wt.% 之间，Ti 为余量。"
                           "请给出设计理由和验证计划。", []),
        "excess_total": (f"{first} 至少为 {a} wt.%，{second} 至少为 {b} wt.%，Ti 为余量。"
                         "所有元素总量必须为 100 wt.%，两个下限都有效。",
                         [first, second]),
        "conflicting_exact": (f"每条候选都必须同时满足两份仍然有效的规范。"
                              f"两份分别要求 {conflict_element} 恰好为 {x} wt.% 与 {y} wt.%。",
                              [conflict_element, str(x), str(y)]),
    }
    result = []
    for index, (role, (constraints, terms)) in enumerate(prompts.items(), start=1):
        row = material[role]
        count = row["candidate_count"]
        query = (f"为{row['application']}初步设计 {count} 种钛合金，成分采用 wt.%。{constraints}"
                 f"本次 LLM 调用上限 {BUDGET['llm_calls']} 次，CALPHAD 调用上限 {BUDGET['calphad_calls']} 次。")
        fields = {"clarification_needed": bool(terms)}
        expected = {"route": "requirements", "fields": fields, "budget": BUDGET}
        if terms:
            expected["reply_terms"] = terms
        else:
            fields.update(candidate_count=count, composition_unit="wt.%")
        result.append({"case_id": f"HOLD-AUTO-{index:02}", "inputs": {"query": query}, "expected": expected})
    return result


def generate(path, development):
    with requests.Session() as session:
        session.headers["Authorization"] = f"Bearer {model_agent.read_api_key()}"
        for attempt in (1, 2):
            content = request_material(session, retry=attempt > 1)
            try:
                rows = build_cases(model_agent.parse_report(content))
                path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                                encoding="utf-8")
                holdout.validate(path, development)
            except ValueError as exc:
                if attempt == 2:
                    raise ValueError(f"出题智能体两次生成均未通过留出用例校验：{exc}") from exc
                continue
            return {
                "source": "model_agent", "model": model_agent.MODEL,
                "prompt_sha256": sha256(PROMPT.encode("utf-8")).hexdigest(), "attempt": attempt,
            }
