"""Alloy 本地核心引擎命令行入口。"""

import argparse
import json
import shlex
import sqlite3
import sys
from contextlib import nullcontext
from pathlib import Path

from alloy import runners
from alloy.arena import Arena, SLOTS
from alloy.memory import MemoryStore
from alloy.models import EFFORTS, FACT_CATEGORIES, SliceRequest, SlotSpec
from alloy.router import ModelRouter, WEIGHTS
from alloy.pipeline import Pipeline
from alloy.pipeline_models import template
from alloy.server import serve_forever
from alloy.slicer import build_slice
from alloy.storage import DATA_DIR, Storage


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, add_help=False, **kwargs)
        self._positionals.title = "位置参数"
        self._optionals.title = "选项"
        self.add_argument("-h", "--help", action="help", help="显示帮助并退出")

    def format_usage(self):
        return super().format_usage().replace("usage:", "用法：", 1)

    def format_help(self):
        return super().format_help().replace("usage:", "用法：", 1)

    def error(self, message):
        self.exit(2, self.format_usage() + f"参数错误：{message}\n")


def add_targets(parser):
    parser.add_argument("--repo", default=".", help="目标 Git 仓库根目录")
    parser.add_argument("--target", action="append", required=True, help="文件或 文件:限定符号，可重复")
    parser.add_argument("--max-chars", type=int, default=32000, help="Markdown 字符预算")
    parser.add_argument("--token-budget", type=int, default=8000, help="估算 Token 预算")


def arguments():
    parser = Parser(description="Alloy 本地切片、盲评与效能账本")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR, help="数据库与交接包目录")
    groups = parser.add_subparsers(dest="command", required=True)
    groups.add_parser("health", help="只读探测本机 Codex 与 Ollama")
    slicing = groups.add_parser("slice", help="生成最小上下文")
    add_targets(slicing)
    slicing.add_argument("--error-stack", default="", help="可选报错堆栈文本")
    slicing.add_argument("--markdown", type=Path, help="另存 Markdown 文件")
    slicing.add_argument("--with-memory", action="store_true", help="按路径与符号关键词附入最多 8 条活跃项目记忆")
    slicing.add_argument("--semantic", action="store_true", help="启用本机 bge-m3 混合语义检索补充跨文件签名")
    slicing.add_argument("--query-hint", default="", help="可选自然语言语义查询提示")
    arena = groups.add_parser("arena", help="管理盲评轮次").add_subparsers(dest="action", required=True)
    create = arena.add_parser("create", help="创建双候选交接任务")
    add_targets(create)
    create.add_argument("--title", required=True, help="任务标题")
    create.add_argument("--prompt", required=True, help="任务说明")
    create.add_argument("--test-cmd", required=True, help="验收命令，通过 shlex 拆分为 argv")
    config = create.add_mutually_exclusive_group(required=True)
    config.add_argument("--model", action="append", help="候选模型，传入两次")
    config.add_argument("--models", nargs=2, help="两个交接模型")
    config.add_argument("--slot-spec", action="append", help="运行器:模型[:推理强度]，传入两次")
    status = arena.add_parser("status", help="查询盲评实时进度")
    status.add_argument("run_id", help="轮次标识")
    create.add_argument("--category", default="通用", help="账本任务类别")
    collect = arena.add_parser("collect", help="回收改动并执行验收")
    collect.add_argument("run_id", help="轮次标识")
    collect.add_argument("slot", choices=SLOTS, help="匿名槽位")
    collect.add_argument("--timeout", type=float, default=60, help="验收超时秒数")
    collect.add_argument("--output-limit", type=int, default=65536, help="验收输出字节上限")
    decide = arena.add_parser("decide", help="盲选、揭晓并导出胜者补丁")
    decide.add_argument("run_id", help="轮次标识")
    decide.add_argument("winner", choices=(*SLOTS, "tie", "discard"), help="胜者、平局或均放弃")
    apply_cmd = arena.add_parser("apply", help="安全预检或三方应用胜者补丁")
    apply_cmd.add_argument("run_id", help="轮次标识")
    apply_mode = apply_cmd.add_mutually_exclusive_group()
    apply_mode.add_argument("--dry-run", action="store_true", help="仅预检可应用性与冲突（默认）")
    apply_mode.add_argument("--confirm", action="store_true", help="确认执行三方安全应用")
    cleanup = arena.add_parser("cleanup", help="清理本轮候选工作区与分支")
    cleanup.add_argument("run_id", help="轮次标识")
    memory = groups.add_parser("memory", help="管理跨会话项目记忆").add_subparsers(dest="action", required=True)
    mem_extract = memory.add_parser("extract", help="从提交、盲评或流水线提炼项目记忆")
    mem_extract.add_argument("--repo", default=".", help="目标 Git 仓库根目录")
    mem_src = mem_extract.add_mutually_exclusive_group()
    mem_src.add_argument("--from-run", help="从已揭晓且存在胜者的盲评轮次提炼")
    mem_src.add_argument("--from-pipeline", help="从已完成的流水线提炼")
    mem_src.add_argument("--commit", help="从指定提交引用提炼（默认 HEAD）")
    mem_extract.add_argument("--use-ollama", action="store_true", help="可选启用本机 Ollama 摘要增强")
    mem_extract.add_argument("--ollama-model", default="qwen3.5:9b", help="本机 Ollama 模型名")
    mem_list = memory.add_parser("list", help="查询仓库项目记忆")
    mem_list.add_argument("--repo", default=".", help="目标 Git 仓库根目录")
    mem_list.add_argument("--category", choices=FACT_CATEGORIES, help="按记忆分类过滤")
    mem_list.add_argument("--all", dest="include_inactive", action="store_true", help="包含已停用记录")
    mem_list.add_argument("--query", default="", help="按关键词或语义查询相关项目记忆")
    mem_list.add_argument("--semantic", action="store_true", help="与 --query 搭配启用本机 bge-m3 RRF 混合检索")
    mem_export = memory.add_parser("export", help="导出精简 Markdown 项目记忆")
    mem_export.add_argument("--repo", default=".", help="目标 Git 仓库根目录")
    mem_export.add_argument("--output", type=Path, help="可选另存 Markdown 文件")
    mem_prune = memory.add_parser("prune", help="停用指定项目记忆")
    mem_prune.add_argument("fact_id", help="记忆标识")
    ledger = groups.add_parser("ledger", help="查询效能账本").add_subparsers(dest="action", required=True)
    ledger.add_parser("summary", help="按模型与任务类别汇总")
    recommend = ledger.add_parser("recommend", help="按已揭晓账本推荐主力与探索挑战者")
    recommend.add_argument("--category", help="任务类别，默认使用全部类别")
    recommend.add_argument("--bias", choices=tuple(WEIGHTS), default="balanced", help="评分偏好")
    ledger_stats = ledger.add_parser("stats", help="按类别与模型输出路由置信统计")
    ledger_stats.add_argument("--category", help="可选按任务类别过滤")
    runs = groups.add_parser("run", help="运行有预算的条件流水线").add_subparsers(dest="action", required=True)
    launch = runs.add_parser("create", help="创建并异步启动流水线")
    launch.add_argument("--repo", default=".", help="目标仓库")
    launch.add_argument("--target", action="append", required=True, help="切片目标，可重复")
    launch.add_argument("--prompt", required=True, help="任务说明")
    launch.add_argument("--test-cmd", required=True, help="验收命令")
    launch.add_argument("--definition", type=Path, help="流水线 JSON，默认使用内置闭环")
    for name, descr in (("status","查看执行记录"), ("resume","确认交接或恢复中断节点"),
                        ("cancel","取消单条流水线"), ("cleanup","安全清理隔离工作区")):
        sub = runs.add_parser(name, help=descr)
        sub.add_argument("run_id", help="流水线标识")
        if name == "status":
            sub.add_argument("--step", type=int, help="同时读取指定序号的完整 Diff")
        if name == "resume":
            sub.add_argument("--step", type=int, help="校验交接序号，避免重复确认下一节点")
            sub.add_argument("--review-result", help="人工只读审查的 JSON 结论")
    serve = groups.add_parser("serve", help="启动本地 127.0.0.1 HTTP API 与 Web 控制台")
    serve.add_argument("--host", default="127.0.0.1", help="监听回环地址（默认 127.0.0.1，禁止 0.0.0.0）")
    serve.add_argument("--port", type=int, default=8788, help="监听端口（默认 8788）")
    return parser


def parse_slot(value):
    kind, sep, name = value.partition(":")
    if not sep:
        raise ValueError("槽位格式为 运行器:模型[:推理强度]")
    model, sep, effort = name.rpartition(":")
    if sep and effort in EFFORTS:
        return SlotSpec(kind, model, effort)
    return SlotSpec(kind, name)


def dispatch(args, db):
    if args.command == "run":
        pipeline = Pipeline(db)
        if args.action == "create":
            spec = json.loads(args.definition.read_text(encoding="utf-8")) if args.definition else template()
            return pipeline.create(args.repo, args.target, args.prompt, shlex.split(args.test_cmd), spec)
        if args.action == "status":
            return pipeline.status(args.run_id, step=args.step)
        if args.action == "resume":
            return pipeline.resume(args.run_id, json.loads(args.review_result) if args.review_result else None,
                                   expected_step=args.step)
        if args.action == "cancel":
            return pipeline.cancel(args.run_id)
        return pipeline.cleanup(args.run_id)
    if args.command == "slice":
        query = SliceRequest(
            str(Path(args.repo).resolve()), args.target, args.error_stack,
            args.max_chars, args.token_budget,
            include_memory=args.with_memory,
            semantic_assist=args.semantic,
            query_hint=args.query_hint,
        )
        pack = build_slice(query, storage=db)
        if args.markdown:
            args.markdown.write_text(pack.to_markdown(), encoding="utf-8")
        db.save_slice(pack)
        return pack.to_dict()
    if args.command == "memory":
        store = MemoryStore(db)
        if args.action == "extract":
            return store.extract(
                args.repo,
                commit=args.commit,
                from_run=args.from_run,
                from_pipeline=args.from_pipeline,
                use_ollama=args.use_ollama,
                ollama_model=args.ollama_model,
            )
        if args.action == "list":
            return store.list(
                args.repo,
                category=args.category,
                include_inactive=args.include_inactive,
                query=args.query or None,
                use_semantic=args.semantic,
            )
        if args.action == "export":
            result = store.export(args.repo)
            if args.output:
                args.output.write_text(result["markdown"], encoding="utf-8")
            return result
        return store.prune(args.fact_id)
    if args.command == "ledger":
        if args.action == "recommend":
            return ModelRouter(db).recommend(args.category, bias=args.bias)
        if args.action == "stats":
            return db.route_stats(task_category=args.category)
        return db.ledger_summary()
    arena = Arena(db)
    if args.action == "status":
        return arena.status(args.run_id)
    if args.action == "create":
        return arena.create(args.repo, args.target, args.title, args.prompt, shlex.split(args.test_cmd),
                            args.model or args.models, slot_specs=[parse_slot(v) for v in args.slot_spec] if args.slot_spec else None,
                            category=args.category, max_chars=args.max_chars,
                            token_budget=args.token_budget)
    if args.action == "collect":
        return arena.collect(args.run_id, args.slot, timeout=args.timeout, output_limit=args.output_limit)
    if args.action == "decide":
        return arena.decide(args.run_id, args.winner)
    if args.action == "apply":
        return arena.apply_winner_patch(args.run_id, dry_run=not args.confirm)
    return arena.cleanup(args.run_id)


def main(argv=None):
    args = arguments().parse_args(argv)
    if args.command == "health":
        print(json.dumps(runners.probe_local_runners(), ensure_ascii=False, indent=2))
        return 0
    try:
        if args.command == "serve":
            return serve_forever(host=args.host, port=args.port, data_dir=args.data_dir)
        path = args.data_dir / "alloy.db"
        if args.command == "ledger" and args.action == "recommend":
            connection = Storage(path, readonly=True) if path.exists() else nullcontext(None)
        else:
            connection = Storage(path)
        with connection as db:
            print(json.dumps(dispatch(args, db), ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
