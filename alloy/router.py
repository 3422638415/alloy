"""从已揭晓账本推荐可用槽位，主力评分与探索选择独立。"""

import math
from collections import defaultdict
from collections.abc import Mapping

from . import runners
from .storage import Storage


# 顺序为胜率、一次通过率、延迟效率和资源效率；各行总和为一。
WEIGHTS = {
    "balanced": (.38, .24, .20, .18),
    "quality": (.65, .31, .02, .02),
    "speed": (.04, .03, .92, .01),
    "low_cost": (.04, .03, .01, .92),
}

HISTORY = """
WITH observations AS (
SELECT c.runner_type, c.model_name, c.reasoning_effort,
       (:category IS NULL OR e.task_category=:category) AS in_scope,
       CASE e.verdict WHEN 'win' THEN 1 WHEN 'tie' THEN 0.5 ELSE 0 END AS reward,
       e.first_pass_ok AS passed,
       CASE WHEN typeof(e.duration_ms)='integer' AND e.duration_ms>0 THEN e.duration_ms END AS ms,
       CASE WHEN typeof(e.total_tokens)='integer' AND e.total_tokens>=0 THEN e.total_tokens END AS tokens,
       CASE WHEN e.est_cost_usd BETWEEN 0 AND 1.7976931348623157e308 THEN e.est_cost_usd END AS usd
FROM ledger_entries e JOIN arena_runs r ON r.id=e.run_id
JOIN arena_candidates c ON c.run_id=r.id AND c.id=e.candidate_id
WHERE r.revealed=1 AND e.verdict IN ('win','loss','tie','discard')
)
SELECT runner_type,model_name,reasoning_effort,in_scope,count(*) AS n,sum(reward) AS wins,
       sum(passed=1) AS passed,avg(ms) AS ms,avg(tokens) AS tokens,avg(usd) AS usd,
       count(ms) AS duration_samples,count(tokens) AS token_samples,count(usd) AS cost_samples
FROM observations GROUP BY runner_type,model_name,reasoning_effort,in_scope
"""


def _wilson(wins, count):
    if not count:
        return 0.
    z = 1.96
    p = wins / count
    adjustment = z ** 2 / count
    radius = z * math.sqrt((p * (1 - p) + adjustment / 4) / count)
    return max(0., (p + adjustment / 2 - radius) / (1 + adjustment))


def _efficiency(mean, samples, anchor, prior=.5):
    if mean is None:
        return prior
    return (3 * prior + samples / (1 + mean / anchor)) / (3 + samples)


def _posterior(success, n, same_success, same_n, sibling_success, sibling_n):
    # 三组数据互斥；同强度跨类别借用最多 8 条，其他强度最多 4 条。
    same_weight = 8 / (8 + same_n)
    sibling_weight = 4 / (4 + sibling_n)
    return ((4 + success + same_weight * same_success + sibling_weight * sibling_success)
            / (8 + n + same_weight * same_n + sibling_weight * sibling_n))


def _available(inventory, keys):
    available = set()
    for backend in sorted(runners.RUNNERS):
        info = inventory.get(backend, {})
        if not info.get("available"):
            continue
        known = {k for k in keys if k[0] == backend}
        names = set(info.get("models", []))
        if backend == "ollama_http" and "models" in info:
            caps = {d["name"]: d["capabilities"] for d in info.get("model_details", [])
                    if d.get("name") and d.get("capabilities")}
            # 老版 tags 缺少模型能力，仅对已知嵌入模型名做保守排除。
            names = {n for n in names if ("completion" in caps[n] if n in caps
                     else not (n.lower().startswith("bge-") or "embed" in n.lower()))}
            known = {k for k in known if k[1] in names}
        if backend == "handoff_pack" and not names and not known:
            names.add("gemini-4-carbon")
        available.update(known)
        seen = {k[1] for k in known}
        available.update((backend, name, None) for name in names - seen)
    return available


class ModelRouter:
    def __init__(self, db: Storage | None, *, probe=None):
        self.db = db
        self.probe = probe

    def recommend(self, task_category=None, *, bias="balanced", available_runners=None):
        if not isinstance(bias, str) or bias not in WEIGHTS:
            raise ValueError("未知路由偏好")
        if task_category is not None and not isinstance(task_category, str):
            raise ValueError("任务类别必须是文本")
        category = (task_category or "").strip() or None
        notes = []
        if available_runners is None:
            try:
                available_runners = (self.probe or runners.probe_local_runners)()
            except (ValueError, OSError):
                available_runners = {}
                notes.append("本机探测失败，已降级到人工交接。")
            available_runners = {"handoff_pack": {"available": True}, **available_runners}

        if isinstance(available_runners, (set, frozenset, tuple, list)):
            available_runners = dict.fromkeys(available_runners, True)
        if not isinstance(available_runners, Mapping):
            raise ValueError("运行器可用性需要探测结果或运行器名称集合")
        inventory = {}
        for backend, info in available_runners.items():
            if isinstance(info, bool):
                info = {"available": info}
            if not isinstance(info, Mapping):
                raise ValueError("运行器探测条目无效")
            inventory[backend] = info

        local = {}
        other_categories = {}
        keys = set()
        parents = defaultdict(lambda: [0, 0., 0])
        rows = self.db.conn.execute(HISTORY, {"category": category}) if self.db else ()
        for row in rows:
            key = (row["runner_type"], row["model_name"], row["reasoning_effort"])
            keys.add(key)
            parent = parents[key[:2]]
            parent[0] += row["n"]
            parent[1] += row["wins"]
            parent[2] += row["passed"]
            if row["in_scope"]:
                local[key] = dict(row)
            else:
                other_categories[key] = dict(row)

        available = _available(inventory, keys)
        if available and all(key[0] == "handoff_pack" for key in available):
            notes.append("当前仅有人工交接候选。")
        elif keys - available or any(not inventory.get(b, {}).get("available")
                                   for b in ("ollama_http", "codex_cli")):
            notes.append("仅列出当前可用的后端和本地模型。")
        total = sum(local[k]["n"] for k in available if k in local)
        scored = []
        for key in sorted(available, key=lambda k: (k[0], k[1], k[2] or "")):
            backend, name, effort = key
            cell = local.get(key, {})
            n = cell.get("n", 0)
            wins, passed = cell.get("wins", 0.), cell.get("passed", 0)
            size, all_wins, all_pass = parents[backend, name]
            other = other_categories.get(key, {})
            other_n = other.get("n", 0)
            other_wins, other_pass = other.get("wins", 0.), other.get("passed", 0)
            siblings = size - n - other_n
            win = _posterior(wins, n, other_wins, other_n, all_wins - wins - other_wins, siblings)
            first = _posterior(passed, n, other_pass, other_n, all_pass - passed - other_pass, siblings)
            low = _wilson(wins, n)
            ms, tokens, usd = cell.get("ms"), cell.get("tokens"), cell.get("usd")
            usd = usd if usd is not None and math.isfinite(usd) else None
            durations = cell.get("duration_samples", 0)
            usages = cell.get("token_samples", 0)
            costs = cell.get("cost_samples", 0)
            speed = _efficiency(ms, durations, 10000)
            price = _efficiency(usd, costs, .02, prior=1. if backend == "ollama_http" else .5)
            resource = (_efficiency(tokens, usages, 2000) + price) / 2
            metrics = (.8 * win + .2 * low, first, speed, resource)
            score = sum(w * x for w, x in zip(WEIGHTS[bias], metrics))
            bonus = math.sqrt(2 * math.log(2 + total) / (1 + n))
            scored.append(dict(runner_type=backend, model_name=name, reasoning_effort=effort,
                               score=score, latency_efficiency=speed, resource_efficiency=resource,
                               win_rate=win, wilson_win_low=low, ucb_bonus=bonus,
                               first_pass_rate=first, avg_duration_ms=ms, avg_tokens=tokens,
                               avg_est_cost_usd=usd, duration_samples=durations, token_samples=usages,
                               cost_samples=costs, sample_count=n, global_model_count=size,
                               confidence_tier=Storage._confidence_tier(n)))

        scored.sort(key=lambda r: (-r["score"], -r["sample_count"]))
        leader = scored[0] if scored else None
        challenger = max(scored[1:], key=lambda r: r["score"] + r["ucb_bonus"], default=None)
        explore = any(r["sample_count"] < 3 for r in (leader, challenger) if r) or not scored
        if leader:
            preference = {"balanced":"均衡", "quality":"质量", "speed":"速度", "low_cost":"资源成本"}[bias]
            notes.append(f"按{preference}偏好，{leader['model_name']} 排名第一，"
                         f"当前范围有 {leader['sample_count']} 条主力记录。")
            if explore:
                notes.append("推荐组合中存在不足三条记录的候选，建议先做盲评。")
            if challenger:
                notes.append("挑战者按综合得分加探索奖励选择。")
        else:
            notes.append("没有可用候选，请检查本机运行器或启用人工交接。")
        return dict(task_category=category, bias=bias, recommended=leader, challenger=challenger,
                    candidates=scored, exploration_recommended=explore, rationale="".join(notes))
