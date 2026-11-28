"""单游标条件 DAG。移除带额度的回退边后，剩余图必须可拓扑排序。"""

import math
import re
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from decimal import Decimal

from .models import SlotSpec


def _fields(value, required, optional=()):
    if not isinstance(value, dict) or required - value.keys() or value.keys() - required - set(optional):
        raise ValueError("流水线声明存在缺失或未知字段")


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"需要 {low} 至 {high} 之间的整数")
    return value


def _number(value, low, high):
    if type(value) not in (float, int) or not low <= value <= high or not math.isfinite(value):
        raise ValueError("预算、单价或时间范围无效")
    return value


@dataclass(frozen=True)
class Budget:
    max_total_steps: int
    max_retries_per_stage: int
    max_wall_seconds: float
    max_total_tokens: int
    max_est_cost_usd: float

    def __post_init__(self):
        _integer(self.max_total_steps, 1, 10000)
        _integer(self.max_retries_per_stage, 0, 1000)
        _number(self.max_wall_seconds, 0.01, 7 * 86400)
        _integer(self.max_total_tokens, 1, 10**9)
        _number(self.max_est_cost_usd, 0, 10**6)

    @property
    def cost_limit_micros(self):
        return int(Decimal(str(self.max_est_cost_usd)) * 1_000_000)

    def exhausted(self, steps, tokens, cost):
        if steps >= self.max_total_steps:
            return "已达全局步数上限"
        if tokens >= self.max_total_tokens:
            return "已达全局 Token 上限"
        if cost and cost >= self.cost_limit_micros:
            return "已达全局估算费用上限"
        return ""


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    timeout: float = 60
    runner_type: str | None = None
    model_name: str | None = None
    reasoning_effort: str | None = None
    max_output_tokens: int = 1024
    usd_per_million_tokens: float = 0


@dataclass(frozen=True)
class Edge:
    to: str
    max_retries: int | None = None


@dataclass
class Graph:
    entry: str
    budget: Budget
    nodes: dict[str, Node]
    routes: dict[tuple[str, str], Edge]


def template():
    model = {"runner_type": "ollama_http", "model_name": "qwen3.5:9b"}
    return {"entry": "slice", "budget": {"max_total_steps": 16, "max_retries_per_stage": 3,
            "max_wall_seconds": 900, "max_total_tokens": 32000, "max_est_cost_usd": 0},
            "nodes": [{"id": k, "kind": k, **(model if k in ("implement","fix","review") else {})}
                      for k in ("slice","implement","test","fix","review")],
            "edges": [{"from":"slice","on":"success","to":"implement"},
                      {"from":"implement","on":"success","to":"test"},
                      {"from":"test","on":"success","to":"review"},
                      {"from":"test","on":"failure","to":"fix","max_retries":2},
                      {"from":"fix","on":"success","to":"test"},
                      {"from":"review","on":"blocked","to":"fix","max_retries":1},
                      {"from":"review","on":"success","to":"completed"}]}


def _reachable(start, arcs):
    seen, pending = set(), [start]
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(arcs.get(node, ()))
    return seen


def validate(spec) -> Graph:
    _fields(spec, {"entry", "budget", "nodes", "edges"})
    _fields(spec["budget"], set(Budget.__dataclass_fields__))
    budget = Budget(**spec["budget"])
    if not isinstance(spec["nodes"], list) or not 1 <= len(spec["nodes"]) <= 128:
        raise ValueError("需要 1 到 128 个节点")
    nodes = {}
    for raw in spec["nodes"]:
        _fields(raw, {"id","kind"}, set(Node.__dataclass_fields__) - {"id","kind"})
        node_kwargs = dict(raw)
        if "timeout" not in node_kwargs and node_kwargs.get("runner_type") == "handoff_pack":
            # 人工/桌面交接节点默认跟随全局墙钟预算（上限 86400s），避免沿用自动节点 60s 误熔断
            node_kwargs["timeout"] = min(budget.max_wall_seconds, 86400)
        node = Node(**node_kwargs)
        if (not isinstance(node.id, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", node.id)
                or node.id == "completed" or node.id in nodes):
            raise ValueError("节点 ID 无效或重复")
        _number(node.timeout, 0.01, 86400)
        if node.kind in ("slice","test"):
            _fields(raw, {"id","kind"}, {"timeout"})
        elif node.kind in ("implement","fix","review"):
            if not isinstance(node.reasoning_effort, (type(None), str)):
                raise ValueError("推理强度无效")
            SlotSpec(node.runner_type, node.model_name, node.reasoning_effort)
            _integer(node.max_output_tokens, 1, 8192)
            _number(node.usd_per_million_tokens, 0, 100000)
            if node.model_name != node.model_name.strip():
                raise ValueError("模型名称首尾不能有空白")
        else:
            raise ValueError("未知节点类型")
        nodes[node.id] = node
    entry = spec["entry"]
    if not isinstance(entry, str) or entry not in nodes:
        raise ValueError("入口不存在")
    if not isinstance(spec["edges"], list) or len(spec["edges"]) > 384:
        raise ValueError("流水线边列表无效")
    routes, forward, all_arcs = {}, {}, {}
    order = TopologicalSorter()
    for raw in spec["edges"]:
        _fields(raw, {"from","on","to"}, {"max_retries"})
        src, on, dst = raw["from"], raw["on"], raw["to"]
        if not all(isinstance(s, str) for s in (src, on, dst)) or src not in nodes or (dst not in nodes and dst != "completed"):
            raise ValueError("边引用未知节点")
        allowed = {"test": ("success","failure"), "review": ("success","blocked")}
        if on not in allowed.get(nodes[src].kind, ("success",)) or (src,on) in routes:
            raise ValueError("节点出口重复或不支持此条件")
        retries = raw.get("max_retries")
        if "max_retries" in raw:
            _integer(retries, 0, 1 if on == "blocked" else 1000)
            if on not in ("failure","blocked") or dst not in nodes or nodes[dst].kind != "fix":
                raise ValueError("回退边必须从失败测试或阻断审查指向修复节点")
        else:
            order.add(dst, src)
            forward.setdefault(src, []).append(dst)
        if dst == "completed" and on != "success":
            raise ValueError("失败分支不可直接标记完成")
        all_arcs.setdefault(src, []).append(dst)
        routes[src, on] = Edge(dst, retries)
    try:
        tuple(order.static_order())
    except CycleError:
        raise ValueError("存在未受控的环路") from None
    if any((key, "success") not in routes for key in nodes):
        raise ValueError("每个节点都需要成功出口")
    if _reachable(entry, all_arcs) != set(nodes) | {"completed"}:
        raise ValueError("存在不可达节点或无法完成")
    for (src, _), edge in routes.items():
        if edge.max_retries is not None and src not in _reachable(edge.to, forward):
            raise ValueError("受控回退边没有对应的正向回路")
    return Graph(entry, budget, nodes, routes)
