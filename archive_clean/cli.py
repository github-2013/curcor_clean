"""命令行入口。不加 --yes 时只预览，不写数据库。"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from typing import Optional

from archive_clean import __version__
from archive_clean.i18n import tr
from archive_clean.store import (
    _format_time,
    apply_plan,
    build_plan,
    cache_targets,
    clean_caches,
    default_roots,
    describe_session,
    render_caches,
    render_plan,
    storage_busy,
    vacuum_database,
)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="archive-clean",
        description="清理 Grok Build（原 Cursor）的本地会话和可重建缓存。默认只预览已归档会话。",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    list_parser = sub.add_parser("list", help="列出全部会话")
    list_parser.add_argument("--json", action="store_true", help="给窗口程序读的 JSON")
    detail_parser = sub.add_parser("detail", help="查看一条会话的子代理和文件")
    detail_parser.add_argument("--id", required=True)
    detail_parser.add_argument("--json", action="store_true")
    sub.add_parser("gui", help="打开小窗口")

    delete_parser = sub.add_parser("delete", help="删除会话。默认只预览已归档的")
    delete_parser.add_argument("--json", action="store_true", help="给窗口程序读的 JSON")
    delete_parser.add_argument("--yes", action="store_true", help="确认写入。不加这个参数不会删除")
    delete_parser.add_argument("--no-backup", action="store_true", help="删除前不备份")
    delete_parser.add_argument("--vacuum", action="store_true", help="删除后压缩 state.vscdb")
    delete_parser.add_argument("--id", action="append", default=[], help="删除指定会话，进行中的也可以，可重复")
    delete_parser.add_argument("--older-than", type=int, default=None, help="删除超过这么多天没更新的会话，含进行中")
    delete_parser.add_argument("--all", action="store_true", help="删除全部会话，含进行中")

    cache_parser = sub.add_parser("caches", help="清理可重建缓存和无主会话记录。默认只预览")
    cache_parser.add_argument("--json", action="store_true")
    cache_parser.add_argument("--yes", action="store_true", help="确认清理")

    sub.add_parser("vacuum", help="只压缩 state.vscdb，不删除会话")

    args = parser.parse_args(argv)
    if args.command == "gui":
        from archive_clean.gui import run

        return run()

    roots = default_roots()
    try:
        if args.command == "list":
            plan = build_plan(roots, include_active=True)
            if args.json:
                _emit_json(_plan_payload(roots, plan))
                return 0
            print(render_plan(plan))
            return 0
        if args.command == "detail":
            payload = describe_session(roots, args.id)
            if args.json:
                _emit_json(payload)
            else:
                print(_render_detail(payload))
            return 0
        if args.command == "caches":
            if not args.yes:
                text = render_caches(roots)
                if args.json:
                    _emit_json(_cache_payload(roots, wrote=False, blocked=""))
                else:
                    print(text)
                    print("未写入。确认清理请加 --yes。")
                return 0
            result = clean_caches(roots)
            return _finish(result, as_json=args.json)
        if args.command == "vacuum":
            result = vacuum_database(roots)
            return _finish(result, as_json=False)
        only_ids = args.id or None
        plan = build_plan(
            roots,
            only_ids,
            older_than_days=args.older_than,
            include_active=args.all,
        )
        if not args.yes:
            if args.json:
                payload = _plan_payload(roots, plan)
                payload["wrote"] = False
                _emit_json(payload)
            else:
                print(render_plan(plan))
                print("未写入。确认删除请加 --yes。")
            return 0
        result = apply_plan(roots, plan, backup=not args.no_backup, vacuum=args.vacuum)
        return _finish(result, as_json=args.json)
    except ValueError as exc:
        if getattr(args, "json", False):
            _emit_json({"wrote": False, "blocked": str(exc), "errors": [str(exc)]})
        else:
            print(str(exc), file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        # 只留一句原因。完整 traceback 会直接出现在窗口的错误对话框里。
        message = tr("无法读取数据库：%s") % exc
        if getattr(args, "json", False):
            _emit_json({"wrote": False, "blocked": message, "errors": [message], "chats": [], "warnings": [message], "busy": ""})
        else:
            print(message, file=sys.stderr)
        return 2


def _render_detail(payload: dict) -> str:
    lines = [
        "%s  文件 %d  约 %d 字节  子代理 %d"
        % (payload["title"], len(payload["files"]), payload["totalBytes"], len(payload["subagents"]))
    ]
    for child in payload["subagents"]:
        lines.append("子代理  %s  %s" % (child["id"], child["title"]))
    for item in payload["files"]:
        lines.append("%s  %d  %s" % (item["kind"], item["bytes"], item["path"]))
    return "\n".join(lines)


def _chat_payload(item) -> dict:
    return {
        "id": item.id,
        "title": item.title,
        "source": item.source,
        "updated": _format_time(item.updated_ms),
        "updatedMs": item.updated_ms,
        "archived": item.archived,
        "inUse": item.in_use,
        "messages": item.message_count,
        "checkpoints": item.checkpoint_count,
        "transcripts": len(item.transcript_dirs) + len(item.extra_dirs),
        "workspace": item.workspace,
    }


def _plan_payload(roots, plan) -> dict:
    chats = [_chat_payload(item) for item in plan.items]
    return {
        "chats": chats,
        "archived": [item for item in chats if item["archived"]],
        "activeCount": plan.active_count,
        "warnings": plan.warnings,
        "busy": storage_busy(roots),
    }


def _cache_payload(roots, wrote: bool, blocked: str) -> dict:
    targets = cache_targets(roots)
    return {
        "wrote": wrote,
        "blocked": blocked,
        "busy": storage_busy(roots),
        "targets": [{"label": item.label, "bytes": item.size} for item in targets],
    }


def _emit_json(payload: dict) -> None:
    json.dump(payload, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")


def _finish(result, as_json: bool = False) -> int:
    if as_json:
        _emit_json(
            {
                "wrote": result.wrote,
                "blocked": result.blocked,
                "backupDir": result.backup_dir,
                "deleted": result.deleted_ids,
                "removedKv": result.removed_kv,
                "errors": result.errors,
            }
        )
        if result.blocked:
            return 2
        if not result.wrote:
            return 0
        return 1 if result.errors else 0
    if result.blocked:
        print(result.blocked, file=sys.stderr)
        if result.backup_dir:
            print("备份留在 %s" % result.backup_dir)
        return 2
    if not result.wrote:
        print("没有写入。")
        return 0
    print("已删除 %d 条。" % len(result.deleted_ids))
    if result.backup_dir:
        print("备份：%s" % result.backup_dir)
    if result.removed_kv:
        print("已去掉 %d 条按会话编号存放的记录。agentKv 哈希块还在。" % result.removed_kv)
        print("重新打开 Grok Build 后，可运行 Developer: GC Agent KV Blobs 回收剩余空间。")
    for error in result.errors:
        print(error, file=sys.stderr)
    return 1 if result.errors else 0
