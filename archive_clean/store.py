"""扫描并删除本地会话，也可清理可重建缓存。

默认只选已归档会话。指定 id、按天数或 --all 时，进行中的会话也可以删。
删除范围来自上次在本机验证过的位置：桌面会话目录、composerHeaders、
对应的 bubbleId / checkpointId / composerData，以及转录目录。

不删除整份 state.vscdb，不删除按哈希存放的 agentKv / composer.content。
那些块被多条对话共用，留给应用内的 Developer: GC Agent KV Blobs。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import quote

from .i18n import display_title, join_names, more_label, tr

UUID_RE_TEXT = (
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

import re

UUID_RE = re.compile(UUID_RE_TEXT)
KEEP_IDS = {"empty-state-draft"}
KV_EXACT_PREFIXES = (
    "composerData:",
    "composerConvHeaders:",
    "composerTranscriptHeightTail:",
    "composerRootWriterDiagnostic:",
)
KV_SCOPED_PREFIXES = (
    "bubbleId:",
    "checkpointId:",
    "ofsContent:",
)
POINTER_KEYS = (
    "cursor/glass.lastNonProjectAgent",
    "cursor/glass.lastRealAgent",
    "cursor/glass.lastStartedAgent",
)
TITLE_KEYS = ("name", "title", "conversationTitle", "subtitle")
CACHE_DIR_NAMES = (
    "Cache",
    "CachedData",
    "Code Cache",
    "GPUCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "logs",
    "Crashpad",
    "browser-screenshots",
)


@dataclass
class Roots:
    sessions: Path
    grok_projects: Path
    cursor_projects: Path
    state_db: Path
    daemon_db: Path
    search_db: Path
    workspace_root: Path
    backup_root: Path
    app_support: Path

    @classmethod
    def home(cls) -> "Roots":
        home = Path.home()
        app_support = home / "Library/Application Support/Cursor"
        support = app_support / "User"
        return cls(
            sessions=home / ".grok/agent-host-daemon/sessions",
            grok_projects=home / ".grok/agent-host-daemon/projects",
            cursor_projects=home / ".cursor/projects",
            state_db=support / "globalStorage/state.vscdb",
            daemon_db=home / ".grok/agent-host-daemon/data.sqlite",
            search_db=support / "globalStorage/conversation-search.db",
            workspace_root=support / "workspaceStorage",
            backup_root=home / "Library/Application Support/CursorArchiveClean/backups",
            app_support=app_support,
        )


@dataclass
class Item:
    id: str
    title: str
    source: str
    updated_ms: int
    message_count: int = 0
    checkpoint_count: int = 0
    session_dir: Optional[Path] = None
    transcript_dirs: list[Path] = field(default_factory=list)
    extra_dirs: list[Path] = field(default_factory=list)
    project_dir_if_empty: Optional[Path] = None
    # 工作区目录名。空字符串表示 Cursor 侧边栏里的「无仓库」。
    workspace: str = ""
    archived: bool = True
    # 会话数据库正被打开。侧边栏里的橙点对应这个状态，不是「未归档」。
    in_use: bool = False


@dataclass
class Scan:
    chats: list[Item]
    warnings: list[str]

    @property
    def archived(self) -> list[Item]:
        return [item for item in self.chats if item.archived]

    @property
    def active_count(self) -> int:
        return sum(1 for item in self.chats if not item.archived)


@dataclass
class Plan:
    items: list[Item]
    active_count: int
    warnings: list[str]

    @property
    def ids(self) -> list[str]:
        return [item.id for item in self.items]


@dataclass
class Result:
    wrote: bool
    blocked: str = ""
    backup_dir: str = ""
    deleted_ids: list[str] = field(default_factory=list)
    removed_kv: int = 0
    errors: list[str] = field(default_factory=list)


def default_roots() -> Roots:
    return Roots.home()


def storage_busy(roots: Roots) -> str:
    """应用还开着时，退出瞬间会把内存里的会话写回数据库。"""
    open_labels = []
    for label, path in (
        ("state.vscdb", roots.state_db),
        ("data.sqlite", roots.daemon_db),
        ("conversation-search.db", roots.search_db),
    ):
        if path.is_file() and _file_is_open(path):
            open_labels.append(label)
    workspace_open = _open_workspace_dbs(roots)
    if workspace_open:
        open_labels.append(tr("工作区数据库"))
    if not open_labels:
        return ""
    return tr("数据库正在被占用（%s）。请完全退出 Grok Build 后再删除。") % join_names(open_labels)


def _file_is_open(path: Path) -> bool:
    try:
        completed = subprocess.run(
            ["lsof", "-t", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return False
    return bool(completed.stdout.strip())


def _session_is_in_use(directory: Path) -> bool:
    """会话库被进程打开时才算进行中。残留的 wal 文件不能当成还在使用。"""
    database = directory / "session.sqlite"
    if not database.is_file():
        return False
    return _file_is_open(database)


def _state_label(item: "Item") -> str:
    if item.archived:
        return "归档"
    if item.in_use:
        return "进行中"
    return "空闲"


def scan(roots: Roots) -> Scan:
    warnings: list[str] = []
    daemon_items = _scan_daemon(roots)
    composer_items, schema_warning = _scan_composer(roots)
    if schema_warning:
        warnings.append(schema_warning)
    merged: dict[str, Item] = {}
    for item in daemon_items + composer_items:
        current = merged.get(item.id)
        if current is None:
            merged[item.id] = item
            continue
        current.updated_ms = max(current.updated_ms, item.updated_ms)
        current.message_count += item.message_count
        current.checkpoint_count += item.checkpoint_count
        if item.session_dir is not None:
            current.session_dir = item.session_dir
            # 桌面会话的归档标记以 meta.json 为准。
            current.archived = item.archived
        elif current.session_dir is None:
            current.archived = current.archived and item.archived
        current.transcript_dirs.extend(item.transcript_dirs)
        current.extra_dirs.extend(item.extra_dirs)
        if item.project_dir_if_empty is not None:
            current.project_dir_if_empty = item.project_dir_if_empty
        if current.source != item.source:
            current.source = "桌面会话"
        if current.title in ("", "未命名会话") and item.title not in ("", "未命名会话"):
            current.title = item.title
        if not current.workspace and item.workspace:
            current.workspace = item.workspace
        current.in_use = current.in_use or item.in_use
    # 子代理和侧边会话跟着父会话走，不单独出现在列表里。
    present = set(merged)
    child_parents = _daemon_child_parents(roots)
    chats = [
        item
        for item in merged.values()
        if item.id not in KEEP_IDS and not _hidden_child(item.id, child_parents, present)
    ]
    chats.sort(key=lambda item: item.updated_ms, reverse=True)
    return Scan(chats=chats, warnings=warnings)


def build_plan(
    roots: Roots,
    only_ids: Optional[Iterable[str]] = None,
    older_than_days: Optional[int] = None,
    include_active: bool = False,
) -> Plan:
    found = scan(roots)
    pool = list(found.chats)
    if only_ids is not None:
        wanted = {item_id for item_id in only_ids}
        unknown = wanted.difference(item.id for item in pool)
        if unknown:
            raise ValueError(tr("这些会话不存在，工具不会删除：") + ", ".join(sorted(unknown)))
        chosen = [item for item in pool if item.id in wanted]
    elif older_than_days is not None:
        if older_than_days < 0:
            raise ValueError(tr("天数不能为负。"))
        cutoff = int(time.time() * 1000) - older_than_days * 86_400_000
        chosen = [item for item in pool if item.updated_ms and item.updated_ms < cutoff]
    elif include_active:
        chosen = pool
    else:
        chosen = [item for item in pool if item.archived]
    return Plan(items=chosen, active_count=found.active_count, warnings=list(found.warnings))


def render_plan(plan: Plan) -> str:
    archived_count = sum(1 for item in plan.items if item.archived)
    active_in_plan = len(plan.items) - archived_count
    lines = [
        "将删除 %d 条（归档 %d，进行中 %d）。未选中的进行中会话还有 %d 条。"
        % (len(plan.items), archived_count, active_in_plan, plan.active_count - active_in_plan)
    ]
    for warning in plan.warnings:
        lines.append(warning)
    if not plan.items:
        lines.append("没有可删除的会话。")
        return "\n".join(lines)
    messages = sum(item.message_count for item in plan.items)
    checkpoints = sum(item.checkpoint_count for item in plan.items)
    transcripts = sum(len(item.transcript_dirs) + len(item.extra_dirs) for item in plan.items)
    lines.append("将删除消息行约 %d，检查点 %d，转录目录 %d。" % (messages, checkpoints, transcripts))
    lines.append("empty-state-draft 和 agentKv 哈希块保持不动。")
    for item in plan.items:
        state = _state_label(item)
        lines.append(
            "%s  %s  %s  %s  %s"
            % (item.id, state, item.source, item.title, _format_time(item.updated_ms))
        )
    return "\n".join(lines)


def apply_plan(roots: Roots, plan: Plan, backup: bool = True, vacuum: bool = False, running: Optional[bool] = None) -> Result:
    if not plan.items:
        return Result(wrote=False, blocked=tr("没有可删除的会话。"))
    if plan.warnings and roots.state_db.is_file() and _schema_problem(roots):
        return Result(wrote=False, blocked=plan.warnings[0])
    if running is None:
        running = bool(storage_busy(roots))
    if running:
        return Result(wrote=False, blocked=storage_busy(roots) or tr("Grok Build 正在运行。退出应用后才能删除。"))
    try:
        plan.items.extend(_child_items(roots, plan.ids))
    except sqlite3.Error as exc:
        return Result(wrote=False, blocked=tr("无法读取 state.vscdb：%s") % exc, errors=[str(exc)])
    for item in plan.items:
        if item.id in KEEP_IDS or not UUID_RE.match(item.id):
            return Result(wrote=False, blocked=tr("拒绝删除保留项或非法 id：%s") % item.id)
    open_sessions = _open_session_labels(roots, plan.items)
    if open_sessions:
        shown = join_names(open_sessions[:3])
        if len(open_sessions) > 3:
            shown += more_label(len(open_sessions), 3)
        return Result(
            wrote=False,
            blocked=tr("这些会话的会话库仍被打开（%s）。请完全退出 Grok Build 后再删除。") % shown,
        )

    backup_dir = ""
    if backup:
        try:
            backup_dir = str(_write_backup(roots, plan))
        except (OSError, sqlite3.Error) as exc:
            return Result(wrote=False, blocked=tr("备份失败，没有删除：%s") % exc, errors=[str(exc)])

    removed_kv = 0
    try:
        removed_kv, workspace_errors = _delete_databases(roots, plan.ids)
    except Exception as exc:
        return Result(
            wrote=False,
            blocked=tr("数据库未修改：%s") % exc,
            backup_dir=backup_dir,
            errors=[str(exc)],
        )

    errors = workspace_errors + _delete_files(roots, plan)
    if vacuum and roots.state_db.is_file():
        try:
            _vacuum(roots.state_db)
        except Exception as exc:
            errors.append(tr("压缩数据库失败：%s") % exc)
    return Result(
        wrote=True,
        backup_dir=backup_dir,
        deleted_ids=list(plan.ids),
        removed_kv=removed_kv,
        errors=errors,
    )


@dataclass
class CacheTarget:
    label: str
    path: Path
    size: int


def cache_targets(roots: Roots) -> list[CacheTarget]:
    """可重建的缓存。不含 state.vscdb、设置和登录数据。"""
    found: list[CacheTarget] = []
    if not roots.app_support.exists():
        return found
    for name in CACHE_DIR_NAMES:
        path = roots.app_support / name
        if path.exists():
            found.append(CacheTarget(name, path, _tree_size(path)))
    backup = roots.app_support / "User/globalStorage/state.vscdb.backup"
    if backup.is_file():
        found.append(CacheTarget("state.vscdb.backup", backup, backup.stat().st_size))
    return found


def render_caches(roots: Roots) -> str:
    targets = cache_targets(roots)
    orphan = _orphan_key_count(roots)
    lines = ["可清理缓存 %d 项，约 %d 字节。无主会话记录 %d 条。" % (
        len(targets),
        sum(item.size for item in targets),
        orphan,
    )]
    for item in targets:
        lines.append("%s  %d" % (item.label, item.size))
    lines.append("不删除 state.vscdb、设置、登录数据，也不删除仍被会话引用的 agentKv。")
    return "\n".join(lines)


def clean_caches(roots: Roots, running: Optional[bool] = None) -> Result:
    if running is None:
        running = bool(storage_busy(roots))
    if running:
        return Result(wrote=False, blocked=storage_busy(roots) or tr("Grok Build 正在运行。退出应用后再清缓存。"))
    errors: list[str] = []
    removed_any = False
    for target in cache_targets(roots):
        try:
            _remove_tree(target.path, [roots.app_support])
            removed_any = True
        except OSError as exc:
            errors.append(tr("%s：%s") % (target.label, exc))
    orphan_removed = 0
    try:
        orphan_removed = _delete_orphan_kv(roots)
        removed_any = removed_any or orphan_removed > 0
    except sqlite3.Error as exc:
        errors.append(tr("无主会话记录未清理：%s") % exc)
    if not removed_any and not errors:
        return Result(wrote=False, blocked=tr("没有可清理的缓存。"))
    return Result(wrote=removed_any, removed_kv=orphan_removed, errors=errors)


def vacuum_database(roots: Roots, running: Optional[bool] = None) -> Result:
    if running is None:
        running = bool(storage_busy(roots))
    if running:
        return Result(wrote=False, blocked=storage_busy(roots) or tr("Grok Build 正在运行。退出应用后再压缩。"))
    if not roots.state_db.is_file():
        return Result(wrote=False, blocked=tr("找不到 state.vscdb。"))
    problem = _schema_problem(roots)
    if problem:
        return Result(wrote=False, blocked=problem)
    try:
        _vacuum(roots.state_db)
    except Exception as exc:
        return Result(wrote=False, blocked=tr("压缩数据库失败：%s") % exc, errors=[str(exc)])
    return Result(wrote=True)


def _scan_daemon(roots: Roots) -> list[Item]:
    items: list[Item] = []
    if not roots.sessions.is_dir():
        return items
    for directory in sorted(roots.sessions.iterdir()):
        meta_path = directory / "meta.json"
        if not directory.is_dir() or not meta_path.is_file():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        session_id = str(meta.get("sessionId") or directory.name)
        if session_id in KEEP_IDS or not UUID_RE.match(session_id):
            continue
        items.append(
            Item(
                id=session_id,
                title=str(meta.get("title") or "未命名会话"),
                source="桌面会话",
                updated_ms=int(meta.get("updatedAtMs") or 0),
                session_dir=directory,
                transcript_dirs=_transcript_dirs(roots, session_id),
                extra_dirs=_unrooted_archive_dirs(roots, session_id),
                project_dir_if_empty=_unrooted_project(roots, session_id),
                archived=bool(meta.get("isArchived")),
                in_use=_session_is_in_use(directory),
                workspace=_workspace_label(meta),
            )
        )
    return items


def _scan_composer(roots: Roots) -> tuple[list[Item], str]:
    problem = _schema_problem(roots)
    if problem:
        return [], problem
    if not roots.state_db.is_file():
        return [], ""
    items: list[Item] = []
    try:
        connection = _connect(roots.state_db, readonly=True)
    except sqlite3.Error as exc:
        return [], tr("无法读取 state.vscdb：%s") % exc
    try:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(composerHeaders)")}
        query = "SELECT composerId, lastUpdatedAt, isArchived, 0, value FROM composerHeaders"
        if "isSubagent" in columns:
            query = "SELECT composerId, lastUpdatedAt, isArchived, isSubagent, value FROM composerHeaders"
        rows = connection.execute(query).fetchall()
        for composer_id, updated_at, is_archived, is_subagent, value in rows:
            if composer_id in KEEP_IDS or not UUID_RE.match(str(composer_id)):
                continue
            # 子会话不单列，删除父会话时一并清掉。
            if int(is_subagent or 0):
                continue
            message_count = connection.execute(
                "SELECT count(*) FROM cursorDiskKV WHERE key LIKE ?",
                ("bubbleId:%s:%%" % composer_id,),
            ).fetchone()[0]
            checkpoint_count = connection.execute(
                "SELECT count(*) FROM cursorDiskKV WHERE key LIKE ?",
                ("checkpointId:%s:%%" % composer_id,),
            ).fetchone()[0]
            items.append(
                Item(
                    id=str(composer_id),
                    title=_title_from_header(value),
                    source="旧聊天库",
                    updated_ms=int(updated_at or 0),
                    message_count=int(message_count),
                    checkpoint_count=int(checkpoint_count),
                    transcript_dirs=_transcript_dirs(roots, str(composer_id)),
                    archived=bool(is_archived),
                )
            )
    except sqlite3.Error as exc:
        return [], tr("无法读取 state.vscdb：%s") % exc
    finally:
        connection.close()
    return items, ""


def _child_items(roots: Roots, parent_ids: list[str]) -> list[Item]:
    """子会话不单列，但会随父会话一起删掉。"""
    if not parent_ids:
        return []
    items: list[Item] = []
    seen = set(parent_ids)
    if roots.state_db.is_file() and not _schema_problem(roots):
        connection = _connect(roots.state_db, readonly=True)
        try:
            children = _subagent_ids(connection, "main", set(parent_ids))
        finally:
            connection.close()
        # 仍作为独立桌面会话存在的，不从旧聊天库这边顺带删掉。
        active_ids = {item.id for item in _scan_daemon(roots) if not item.archived}
        for child_id in children:
            if child_id in seen or child_id in KEEP_IDS or child_id in active_ids:
                continue
            seen.add(child_id)
            items.append(
                Item(
                    id=child_id,
                    title="子会话",
                    source="旧聊天库",
                    updated_ms=0,
                    transcript_dirs=_transcript_dirs(roots, child_id),
                )
            )
    daemon_by_id = {item.id: item for item in _scan_daemon(roots)}
    for child_id in _descendant_ids(_daemon_child_parents(roots), seen):
        if child_id in seen or child_id in KEEP_IDS:
            continue
        seen.add(child_id)
        existing = daemon_by_id.get(child_id)
        if existing is not None:
            items.append(existing)
            continue
        items.append(
            Item(
                id=child_id,
                title="子会话",
                source="桌面会话",
                updated_ms=0,
                session_dir=roots.sessions / child_id if (roots.sessions / child_id).is_dir() else None,
                transcript_dirs=_transcript_dirs(roots, child_id),
            )
        )
    return items


def _hidden_child(session_id: str, child_parents: dict[str, str], present: set[str]) -> bool:
    """父会话还在时，子会话不单独显示。父会话已经没了，就留在列表里方便清理。"""
    parent_id = child_parents.get(session_id, "")
    return bool(parent_id) and parent_id != session_id and parent_id in present


def _descendant_ids(child_parents: dict[str, str], parent_ids: set[str]) -> list[str]:
    children_of: dict[str, list[str]] = {}
    for child_id, parent_id in child_parents.items():
        children_of.setdefault(parent_id, []).append(child_id)
    found: list[str] = []
    stack = list(parent_ids)
    seen = set(parent_ids)
    while stack:
        current = stack.pop()
        for child_id in children_of.get(current, []):
            if child_id in seen or child_id in KEEP_IDS:
                continue
            seen.add(child_id)
            found.append(child_id)
            stack.append(child_id)
    return found


def _daemon_child_parents(roots: Roots) -> dict[str, str]:
    """子会话 id -> 父会话 id。来自 daemon 的 parent 和 sideChat。"""
    found: dict[str, str] = {}
    if not roots.daemon_db.is_file():
        return found
    try:
        connection = _connect(roots.daemon_db, readonly=True)
    except sqlite3.Error:
        return found
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "ItemTable" not in tables:
            return found
        rows = connection.execute(
            """
            SELECT key, value FROM ItemTable
            WHERE key LIKE 'agentHostDaemon:execConfig:%'
               OR key LIKE 'agentHostDaemon:subagentChild:%'
            """
        ).fetchall()
    except sqlite3.Error:
        return found
    finally:
        connection.close()
    for key, value in rows:
        text_key = str(key)
        if text_key.startswith("agentHostDaemon:subagentChild:"):
            parts = text_key.split(":")
            if len(parts) < 3 or not UUID_RE.match(parts[2]):
                continue
            child_id = _json_session_id(_as_text(value))
            if child_id and child_id != parts[2]:
                found.setdefault(child_id, parts[2])
            continue
        child_id = text_key[len("agentHostDaemon:execConfig:") :]
        if not UUID_RE.match(child_id):
            continue
        parent_id = _exec_parent_id(_as_text(value))
        if parent_id and parent_id != child_id:
            found[child_id] = parent_id
    return found


def _exec_parent_id(text: str) -> str:
    try:
        payload = json.loads(text or "{}")
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict):
        return ""
    parent = payload.get("parent")
    if isinstance(parent, dict):
        parent_id = str(parent.get("parentSessionId") or parent.get("rootSessionId") or "")
        if UUID_RE.match(parent_id):
            return parent_id
    side = payload.get("sideChat")
    if isinstance(side, dict):
        parent_id = str(side.get("parentSessionId") or "")
        if UUID_RE.match(parent_id):
            return parent_id
    return ""


def _json_session_id(text: str) -> str:
    try:
        payload = json.loads(text or "")
    except json.JSONDecodeError:
        payload = text.strip().strip('"')
    if isinstance(payload, str) and UUID_RE.match(payload):
        return payload
    return ""


def _schema_problem(roots: Roots) -> str:
    if not roots.state_db.is_file():
        return ""
    try:
        connection = _connect(roots.state_db, readonly=True)
    except sqlite3.Error as exc:
        return tr("无法读取 state.vscdb：%s") % exc
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "composerHeaders" not in tables:
            return tr("state.vscdb 没有 composerHeaders，已停止写入。")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(composerHeaders)")}
        if "composerId" not in columns or "isArchived" not in columns:
            return tr("composerHeaders 缺少 isArchived，已停止写入。")
        if "cursorDiskKV" not in tables:
            return tr("state.vscdb 没有 cursorDiskKV，已停止写入。")
    except sqlite3.Error as exc:
        return tr("无法读取 state.vscdb：%s") % exc
    finally:
        connection.close()
    return ""


def _title_from_header(value: str) -> str:
    try:
        payload = json.loads(value or "{}")
    except json.JSONDecodeError:
        return "未命名会话"
    if not isinstance(payload, dict):
        return "未命名会话"
    for key in TITLE_KEYS:
        text = payload.get(key)
        if isinstance(text, str) and text.strip():
            return text.strip()[:80]
    return "未命名会话"


def _parent_ids(payload: object) -> set[str]:
    found: set[str] = set()

    def walk(node: object, key_name: str = "") -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                walk(child, key)
            return
        if isinstance(node, list):
            for child in node:
                walk(child, key_name)
            return
        if isinstance(node, str) and "parent" in key_name.lower() and UUID_RE.match(node):
            found.add(node)

    walk(payload)
    return found


def _transcript_dirs(roots: Roots, session_id: str) -> list[Path]:
    found = []
    for root in (roots.cursor_projects, roots.grok_projects):
        if not root.is_dir():
            continue
        for project in root.iterdir():
            candidate = project / "agent-transcripts" / session_id
            if candidate.is_dir() and not candidate.is_symlink():
                found.append(candidate)
    return found


def _unrooted_project(roots: Roots, session_id: str) -> Optional[Path]:
    project = roots.grok_projects / ("unrooted-%s" % session_id)
    if project.is_dir() and not project.is_symlink():
        return project
    return None


def describe_session(roots: Roots, session_id: str) -> dict:
    """一条会话的子代理和占用的文件。只读，不删除。"""
    if not UUID_RE.match(session_id):
        raise ValueError(tr("非法会话 id。"))
    found = scan(roots)
    item = next((chat for chat in found.chats if chat.id == session_id), None)
    if item is None:
        raise ValueError(tr("这个会话不存在。"))
    meta = _read_session_meta(item)
    files, total_bytes, truncated = _session_files(item)
    stats = _session_database_stats(item.session_dir)
    return {
        "id": item.id,
        "title": item.title,
        "source": item.source,
        "archived": item.archived,
        "inUse": item.in_use,
        "createdMs": int(meta.get("createdAtMs") or 0),
        "updatedMs": item.updated_ms,
        "workspace": _workspace_text(meta),
        "workspacePaths": _workspace_paths(meta),
        "messages": int(item.message_count),
        "transcriptLines": _transcript_message_count(item),
        "checkpoints": int(item.checkpoint_count or stats["checkpoints"]),
        "turns": stats["turns"],
        "prompts": stats["prompts"],
        "blobCount": stats["blobCount"],
        "blobBytes": stats["blobBytes"],
        "subagents": _describe_subagents(roots, item, files),
        "files": files,
        "totalBytes": total_bytes,
        "touched": _touched_files(item.session_dir),
        "truncated": truncated,
    }


def _read_session_meta(item: Item) -> dict:
    if item.session_dir is None:
        return {}
    path = item.session_dir / "meta.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _workspace_paths(meta: dict) -> list[str]:
    paths = meta.get("workspacePaths")
    if not isinstance(paths, list):
        return []
    return [str(path) for path in paths if isinstance(path, str) and path]


def _workspace_text(meta: dict) -> str:
    return join_names(_workspace_paths(meta))


def _workspace_label(meta: dict) -> str:
    """和 Cursor 侧边栏一样，用工作区路径的最后一段当分组名。"""
    paths = meta.get("workspacePaths")
    if not isinstance(paths, list):
        return ""
    for path in paths:
        if not isinstance(path, str) or not path.strip():
            continue
        name = Path(path).name.strip()
        if name:
            return name
    return ""


def _session_files(item: Item) -> tuple[list[dict], int, bool]:
    roots: list[Path] = []
    if item.session_dir is not None:
        roots.append(item.session_dir)
    covered: list[Path] = []
    if item.project_dir_if_empty is not None:
        roots.append(item.project_dir_if_empty)
        covered.append(item.project_dir_if_empty)
    for path in list(item.transcript_dirs) + list(item.extra_dirs):
        if any(_is_under(path, parent) for parent in covered):
            continue
        roots.append(path)
        covered.append(path)
    records: list[dict] = []
    total = 0
    truncated = False
    seen: set[str] = set()
    for root in roots:
        if not root.exists() or root.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if not (Path(dirpath) / name).is_symlink()]
            for name in filenames:
                path = Path(dirpath) / name
                if path.is_symlink():
                    continue
                key = str(path)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    stat = path.stat()
                except OSError:
                    continue
                total += stat.st_size
                if len(records) >= 400:
                    truncated = True
                    continue
                created = getattr(stat, "st_birthtime", stat.st_ctime)
                records.append(
                    {
                        "name": path.name,
                        "path": str(path),
                        "bytes": stat.st_size,
                        "createdMs": int(created * 1000),
                        "updatedMs": int(stat.st_mtime * 1000),
                        "kind": _file_kind(path, item.session_dir),
                    }
                )
    records.sort(key=lambda row: (row["kind"], -row["bytes"], row["name"]))
    return records, total, truncated


def _file_kind(path: Path, session_dir: Optional[Path]) -> str:
    if session_dir is not None and _is_under(path, session_dir):
        return "会话数据"
    parts = set(path.parts)
    if "subagents" in parts:
        return "子代理"
    if "agent-transcripts" in parts:
        return "转录"
    if "agent-tools" in parts:
        return "工具输出"
    if "assets" in parts:
        return "附件"
    return "其他"


def _is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except (OSError, ValueError):
        return False
    return True


def _describe_subagents(roots: Roots, item: Item, files: list[dict]) -> list[dict]:
    found: dict[str, dict] = {}
    for record in files:
        if record["kind"] != "子代理" or not str(record["name"]).endswith(".jsonl"):
            continue
        path = Path(record["path"])
        child_id = path.stem
        found[child_id] = {
            "id": child_id,
            "title": _title_from_jsonl(path),
            "bytes": record["bytes"],
            "createdMs": record["createdMs"],
            "updatedMs": record["updatedMs"],
            "messages": _count_lines(path),
            "path": record["path"],
        }
    for extra in _composer_subagents(roots, item.id) + _daemon_subagents(roots, item.id):
        current = found.get(extra["id"])
        if current is None:
            found[extra["id"]] = extra
            continue
        if current["title"] in ("", "子代理", "子会话") and extra["title"]:
            current["title"] = extra["title"]
    return sorted(found.values(), key=lambda row: row.get("updatedMs") or 0, reverse=True)


def _composer_subagents(roots: Roots, parent_id: str) -> list[dict]:
    if not roots.state_db.is_file() or _schema_problem(roots):
        return []
    try:
        connection = _connect(roots.state_db, readonly=True)
    except sqlite3.Error:
        return []
    try:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(composerHeaders)")}
        if "isSubagent" not in columns:
            return []
        rows = []
        for child_id in _subagent_ids(connection, "main", {parent_id}):
            header = connection.execute(
                "SELECT lastUpdatedAt, isArchived, value FROM composerHeaders WHERE composerId = ?",
                (child_id,),
            ).fetchone()
            if header is None:
                continue
            updated_at, _is_archived, value = header
            rows.append(
                {
                    "id": child_id,
                    "title": _title_from_header(value),
                    "bytes": 0,
                    "createdMs": 0,
                    "updatedMs": int(updated_at or 0),
                    "messages": 0,
                    "path": "",
                }
            )
        return rows
    except sqlite3.Error:
        return []
    finally:
        connection.close()


def _daemon_subagents(roots: Roots, parent_id: str) -> list[dict]:
    """列表里不单列的子代理和侧边会话，打开父会话时还能看到。"""
    rows = []
    for child_id, linked_parent in _daemon_child_parents(roots).items():
        if linked_parent != parent_id:
            continue
        directory = roots.sessions / child_id
        meta: dict = {}
        meta_path = directory / "meta.json"
        if meta_path.is_file():
            try:
                payload = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = {}
            if isinstance(payload, dict):
                meta = payload
        rows.append(
            {
                "id": child_id,
                "title": str(meta.get("title") or "子会话"),
                "bytes": _tree_size(directory) if directory.is_dir() else 0,
                "createdMs": int(meta.get("createdAtMs") or 0),
                "updatedMs": int(meta.get("updatedAtMs") or 0),
                "messages": 0,
                "path": str(directory) if directory.is_dir() else "",
            }
        )
    return rows


def _title_from_jsonl(path: Path) -> str:
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict) or payload.get("role") != "user":
                    continue
                text = _message_text(payload.get("message"))
                title = _user_query_text(text)
                if title:
                    return title[:80]
    except OSError:
        return "子代理"
    return "子代理"


def _message_text(message: object) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _user_query_text(text: str) -> str:
    match = re.search(r"<user_query>\s*(.*?)\s*</user_query>", text, re.S)
    body = match.group(1) if match else text
    return " ".join(body.split())


def _count_lines(path: Path) -> int:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            return sum(1 for line in handle if line.strip())
    except OSError:
        return 0


def _transcript_message_count(item: Item) -> int:
    total = 0
    for directory in item.transcript_dirs:
        if not directory.is_dir() or directory.is_symlink():
            continue
        for path in directory.glob("*.jsonl"):
            if path.is_file() and not path.is_symlink():
                total += _count_lines(path)
    return total


def _session_database_stats(session_dir: Optional[Path]) -> dict:
    empty = {"turns": 0, "prompts": 0, "blobCount": 0, "blobBytes": 0, "checkpoints": 0}
    if session_dir is None:
        return empty
    database = session_dir / "session.sqlite"
    if not database.is_file():
        return empty
    try:
        connection = _connect_snapshot(database)
    except sqlite3.Error:
        return empty
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "cursorDiskKV" not in tables:
            return empty
        turns = connection.execute(
            "SELECT count(*) FROM cursorDiskKV WHERE key LIKE 'agentHost:turns:%'"
        ).fetchone()[0]
        prompts = connection.execute(
            "SELECT count(*) FROM cursorDiskKV WHERE key LIKE 'agentHost:prompt:%'"
        ).fetchone()[0]
        blob_count, blob_bytes = connection.execute(
            "SELECT count(*), coalesce(sum(length(value)), 0) FROM cursorDiskKV WHERE key LIKE 'agentKv:%'"
        ).fetchone()
        checkpoints = 0
        if "ItemTable" in tables:
            checkpoints = connection.execute(
                "SELECT count(*) FROM ItemTable WHERE key LIKE 'agentHost:checkpoints:%'"
            ).fetchone()[0]
        return {
            "turns": int(turns or 0),
            "prompts": int(prompts or 0),
            "blobCount": int(blob_count or 0),
            "blobBytes": int(blob_bytes or 0),
            "checkpoints": int(checkpoints or 0),
        }
    except sqlite3.Error:
        return empty
    finally:
        connection.close()


def _touched_files(session_dir: Optional[Path]) -> list[dict]:
    if session_dir is None:
        return []
    database = session_dir / "session.sqlite"
    if not database.is_file():
        return []
    try:
        connection = _connect_snapshot(database)
    except sqlite3.Error:
        return []
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "ItemTable" not in tables:
            return []
        found: list[dict] = []
        seen: set[str] = set()
        rows = connection.execute(
            "SELECT value FROM ItemTable WHERE key LIKE 'agentHost:checkpoints:%'"
        ).fetchall()
        for (value,) in rows:
            try:
                payload = json.loads(_as_text(value) or "{}")
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            path_text = payload.get("path")
            if not isinstance(path_text, str) or not path_text or path_text in seen:
                continue
            seen.add(path_text)
            file = Path(path_text)
            exists = file.is_file() and not file.is_symlink()
            size = 0
            if exists:
                try:
                    size = file.stat().st_size
                except OSError:
                    exists = False
            found.append({"path": path_text, "bytes": size, "exists": exists})
            if len(found) >= 80:
                break
        return found
    except sqlite3.Error:
        return []
    finally:
        connection.close()


def _unrooted_archive_dirs(roots: Roots, session_id: str) -> list[Path]:
    project = _unrooted_project(roots, session_id)
    if project is None:
        return []
    dirs = []
    for name in ("agent-transcripts", "agent-tools"):
        candidate = project / name
        if candidate.is_dir() and not candidate.is_symlink():
            dirs.append(candidate)
    return dirs


def _write_backup(roots: Roots, plan: Plan) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    directory = roots.backup_root / stamp
    directory.mkdir(parents=True, mode=0o700, exist_ok=False)
    os.chmod(directory, 0o700)
    manifest = {
        "createdAt": stamp,
        "ids": plan.ids,
        "titles": {item.id: item.title for item in plan.items},
    }
    (directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    for item in plan.items:
        if item.session_dir is not None and item.session_dir.is_dir():
            shutil.copytree(item.session_dir, directory / "sessions" / item.id)
    if roots.state_db.is_file():
        _backup_rows(roots, plan.ids, directory / "deleted-rows.sqlite")
    return directory


def _backup_rows(roots: Roots, ids: list[str], destination: Path) -> None:
    source = _connect(roots.state_db, readonly=True)
    backup = sqlite3.connect(str(destination))
    try:
        backup.execute(
            "CREATE TABLE composer_headers (composerId TEXT PRIMARY KEY, isArchived INTEGER, lastUpdatedAt INTEGER, value TEXT)"
        )
        backup.execute("CREATE TABLE cursor_disk_kv (key TEXT PRIMARY KEY, value BLOB)")
        for session_id in ids:
            row = source.execute(
                "SELECT composerId, isArchived, lastUpdatedAt, value FROM composerHeaders WHERE composerId = ?",
                (session_id,),
            ).fetchone()
            if row:
                backup.execute("INSERT INTO composer_headers VALUES (?, ?, ?, ?)", row)
            for key, value in _kv_rows(source, session_id):
                backup.execute("INSERT OR REPLACE INTO cursor_disk_kv VALUES (?, ?)", (key, value))
        backup.commit()
    finally:
        backup.close()
        source.close()
    os.chmod(destination, 0o600)


def _delete_databases(roots: Roots, ids: list[str]) -> int:
    if not roots.state_db.is_file() and not roots.daemon_db.is_file():
        _delete_search(roots, ids)
        return 0, _scrub_workspaces(roots, ids)
    main_path = roots.state_db if roots.state_db.is_file() else roots.daemon_db
    connection = _connect(main_path, readonly=False)
    attached = []
    try:
        if roots.state_db.is_file() and main_path != roots.state_db:
            connection.execute("ATTACH DATABASE ? AS statedb", (str(roots.state_db),))
            attached.append("statedb")
            state_sql = "statedb"
        elif roots.state_db.is_file():
            state_sql = "main"
        else:
            state_sql = ""
        if roots.daemon_db.is_file() and main_path != roots.daemon_db:
            connection.execute("ATTACH DATABASE ? AS daemon", (str(roots.daemon_db),))
            attached.append("daemon")
            daemon_sql = "daemon"
        elif roots.daemon_db.is_file():
            daemon_sql = "main"
        else:
            daemon_sql = ""
        if roots.search_db.is_file():
            connection.execute("ATTACH DATABASE ? AS searchdb", (str(roots.search_db),))
            attached.append("searchdb")
        connection.execute("BEGIN IMMEDIATE")
        removed = 0
        if state_sql:
            removed += _delete_state(connection, state_sql, ids)
            _scrub_global_pointers(connection, state_sql, ids)
        if daemon_sql:
            _delete_daemon_index(connection, daemon_sql, ids)
        if roots.search_db.is_file():
            _delete_search_sql(connection, "searchdb", ids)
        connection.commit()
        workspace_errors = _scrub_workspaces(roots, ids)
        return removed, workspace_errors
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _delete_state(connection: sqlite3.Connection, schema: str, ids: list[str]) -> int:
    removed = 0
    child_ids = list(ids)
    for session_id in ids:
        connection.execute(
            "DELETE FROM %s.composerHeaders WHERE composerId = ?" % schema,
            (session_id,),
        )
        removed += _delete_kv(connection, schema, session_id)
    # 归档会话带出来的子会话也从索引里去掉。
    extra = _subagent_ids(connection, schema, set(ids))
    for session_id in extra:
        if session_id in child_ids or session_id in KEEP_IDS:
            continue
        connection.execute(
            "DELETE FROM %s.composerHeaders WHERE composerId = ?" % schema,
            (session_id,),
        )
        removed += _delete_kv(connection, schema, session_id)
        child_ids.append(session_id)
    _scrub_ui_keys(connection, schema, child_ids)
    return removed


def _subagent_ids(connection: sqlite3.Connection, schema: str, parent_ids: set[str]) -> list[str]:
    rows = connection.execute(
        "SELECT composerId, value FROM %s.composerHeaders WHERE isSubagent = 1" % schema
    ).fetchall()
    found = []
    for composer_id, value in rows:
        if not UUID_RE.match(str(composer_id)):
            continue
        try:
            payload = json.loads(value or "{}")
        except json.JSONDecodeError:
            continue
        if _parent_ids(payload).intersection(parent_ids):
            found.append(str(composer_id))
    return found


def _delete_kv(connection: sqlite3.Connection, schema: str, session_id: str) -> int:
    removed = 0
    for prefix in KV_EXACT_PREFIXES:
        exact = prefix + session_id
        cursor = connection.execute(
            "DELETE FROM %s.cursorDiskKV WHERE key = ? OR key LIKE ?" % schema,
            (exact, exact + ":%"),
        )
        removed += cursor.rowcount
    for prefix in KV_SCOPED_PREFIXES:
        scoped = prefix + session_id + ":"
        cursor = connection.execute(
            "DELETE FROM %s.cursorDiskKV WHERE key LIKE ?" % schema,
            (scoped + "%",),
        )
        removed += cursor.rowcount
    return removed


def _kv_rows(connection: sqlite3.Connection, session_id: str) -> list[tuple[str, bytes]]:
    rows: list[tuple[str, bytes]] = []
    for prefix in KV_EXACT_PREFIXES:
        exact = prefix + session_id
        rows.extend(
            connection.execute(
                "SELECT key, value FROM cursorDiskKV WHERE key = ? OR key LIKE ?",
                (exact, exact + ":%"),
            ).fetchall()
        )
    for prefix in KV_SCOPED_PREFIXES:
        scoped = prefix + session_id + ":"
        rows.extend(
            connection.execute(
                "SELECT key, value FROM cursorDiskKV WHERE key LIKE ?",
                (scoped + "%",),
            ).fetchall()
        )
    return rows


def _delete_daemon_index(connection: sqlite3.Connection, schema: str, ids: list[str]) -> None:
    tables = {
        row[0]
        for row in connection.execute("SELECT name FROM %s.sqlite_master WHERE type = 'table'" % schema)
    }
    if "ItemTable" not in tables:
        return
    for session_id in ids:
        connection.execute(
            "DELETE FROM %s.ItemTable WHERE instr(key, ?) > 0" % schema,
            (session_id,),
        )


def _delete_search(roots: Roots, ids: list[str]) -> None:
    if not roots.search_db.is_file():
        return
    connection = _connect(roots.search_db, readonly=False)
    try:
        connection.execute("BEGIN IMMEDIATE")
        _delete_search_sql(connection, "main", ids)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _delete_search_sql(connection: sqlite3.Connection, schema: str, ids: list[str]) -> None:
    tables = {
        row[0]
        for row in connection.execute("SELECT name FROM %s.sqlite_master WHERE type = 'table'" % schema)
    }
    if "conversations" not in tables:
        return
    for session_id in ids:
        row_ids = [
            row[0]
            for row in connection.execute(
                "SELECT fts_rowid FROM %s.conversations WHERE id = ?" % schema,
                (session_id,),
            ).fetchall()
        ]
        connection.execute("DELETE FROM %s.conversations WHERE id = ?" % schema, (session_id,))
        if "conversation_fts" in tables:
            for row_id in row_ids:
                connection.execute(
                    "DELETE FROM %s.conversation_fts WHERE rowid = ?" % schema,
                    (row_id,),
                )
        if "conversation_search_candidates" in tables:
            connection.execute(
                "DELETE FROM %s.conversation_search_candidates WHERE id = ?" % schema,
                (session_id,),
            )


def _has_table(connection: sqlite3.Connection, schema: str, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM %s.sqlite_master WHERE type = 'table' AND name = ?" % schema,
        (name,),
    ).fetchone()
    return row is not None


def _scrub_global_pointers(connection: sqlite3.Connection, schema: str, ids: list[str]) -> None:
    if not _has_table(connection, schema, "ItemTable"):
        return
    id_set = set(ids)
    for key in POINTER_KEYS:
        row = connection.execute(
            "SELECT value FROM %s.ItemTable WHERE key = ?" % schema,
            (key,),
        ).fetchone()
        if row is None:
            continue
        text = _as_text(row[0]).strip().strip('"')
        if text in id_set:
            _put_item(connection, schema, key, row[0], "")
    prefix = "cursor/glass.localStartFromScratchAgents.v1.%"
    for key, value in connection.execute(
        "SELECT key, value FROM %s.ItemTable WHERE key LIKE ?" % schema,
        (prefix,),
    ).fetchall():
        try:
            payload = json.loads(_as_text(value) or "[]")
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, list):
            continue
        filtered = [
            entry
            for entry in payload
            if not (isinstance(entry, dict) and entry.get("agentId") in id_set)
        ]
        if len(filtered) != len(payload):
            _put_item(connection, schema, key, value, json.dumps(filtered, ensure_ascii=False, separators=(",", ":")))
    row = connection.execute(
        "SELECT value FROM %s.ItemTable WHERE key = 'composer.thinkTime.turnEnds'" % schema
    ).fetchone()
    if row is not None:
        try:
            payload = json.loads(_as_text(row[0]) or "[]")
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, list):
            filtered = [
                entry
                for entry in payload
                if not (isinstance(entry, dict) and entry.get("composerId") in id_set)
            ]
            if len(filtered) != len(payload):
                _put_item(
                    connection,
                    schema,
                    "composer.thinkTime.turnEnds",
                    row[0],
                    json.dumps(filtered, ensure_ascii=False, separators=(",", ":")),
                )


def _scrub_ui_keys(connection: sqlite3.Connection, schema: str, ids: list[str]) -> None:
    if not _has_table(connection, schema, "ItemTable"):
        return
    id_set = set(ids)
    rows = connection.execute(
        "SELECT key, value FROM %s.ItemTable WHERE key LIKE 'cursor/glass.%%' OR key LIKE 'glass/cursor.editorPanelVisibility.agent/%%'"
        % schema
    ).fetchall()
    for key, value in rows:
        parts = str(key).split("/")
        if any(part in id_set for part in parts):
            connection.execute("DELETE FROM %s.ItemTable WHERE key = ?" % schema, (key,))
            continue
        if not str(key).endswith("/state.json") or "glass.tabs.v2" not in str(key):
            continue
        try:
            payload = json.loads(_as_text(value) or "{}")
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and _scrub_tabs(payload, id_set):
            _put_item(connection, schema, key, value, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def _scrub_tabs(payload: dict, ids: set[str]) -> bool:
    changed = False

    def keep(tab: object) -> bool:
        if not isinstance(tab, dict):
            return True
        tab_id = str(tab.get("id") or "")
        props = tab.get("props") if isinstance(tab.get("props"), dict) else {}
        agent_id = str(props.get("agentId") or "")
        if tab.get("kind") == "agentChat" or tab_id.startswith("agent-chat:"):
            agent_id = agent_id or tab_id.split("agent-chat:")[-1]
            return agent_id not in ids
        return True

    for field_name in ("workspaceTabs", "stableTabs"):
        tabs = payload.get(field_name)
        if isinstance(tabs, list):
            filtered = [tab for tab in tabs if keep(tab)]
            if len(filtered) != len(tabs):
                payload[field_name] = filtered
                changed = True
    active = payload.get("activeTarget")
    if isinstance(active, dict) and str(active.get("tabId") or "").startswith("agent-chat:"):
        agent_id = str(active.get("tabId")).split("agent-chat:")[-1]
        if agent_id in ids:
            payload["activeTarget"] = {}
            changed = True
    return changed


def _open_workspace_dbs(roots: Roots) -> list[Path]:
    if not roots.workspace_root.is_dir():
        return []
    opened = []
    for child in roots.workspace_root.iterdir():
        database = child / "state.vscdb"
        if database.is_file() and _file_is_open(database):
            opened.append(database)
    return opened


def _open_session_labels(roots: Roots, items: list[Item]) -> list[str]:
    """删除前再看一遍会话库。列表上的 inUse 可能是刷新之前的旧值。"""
    labels = []
    seen = set()
    for item in items:
        directory = item.session_dir
        if directory is None:
            candidate = roots.sessions / item.id
            if candidate.is_dir():
                directory = candidate
        if directory is None:
            continue
        key = str(directory)
        if key in seen:
            continue
        seen.add(key)
        if _session_is_in_use(directory):
            labels.append(display_title(item.title) if item.title else item.id)
    return labels


def _scrub_workspaces(roots: Roots, ids: list[str]) -> list[str]:
    errors = []
    if not roots.workspace_root.is_dir():
        return errors
    id_set = set(ids)
    for child in roots.workspace_root.iterdir():
        database = child / "state.vscdb"
        if not database.is_file():
            continue
        if _file_is_open(database):
            errors.append(tr("工作区数据库正在被占用，未修改：%s") % child.name)
            continue
        try:
            connection = _connect(database, readonly=False)
        except sqlite3.Error as exc:
            errors.append(tr("工作区数据库未修改：%s：%s") % (child.name, exc))
            continue
        try:
            row = connection.execute(
                "SELECT value FROM ItemTable WHERE key = 'composer.composerData'"
            ).fetchone()
            if row is None:
                continue
            payload = json.loads(_as_text(row[0]) or "{}")
            if not isinstance(payload, dict):
                continue
            changed = False
            for field_name in ("selectedComposerIds", "lastFocusedComposerIds"):
                values = payload.get(field_name)
                if isinstance(values, list):
                    filtered = [item for item in values if item not in id_set]
                    if len(filtered) != len(values):
                        payload[field_name] = filtered
                        changed = True
            if changed:
                _put_item(connection, "main", "composer.composerData", row[0], json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
                connection.commit()
        except (sqlite3.Error, json.JSONDecodeError) as exc:
            connection.rollback()
            errors.append(tr("工作区数据库未修改：%s：%s") % (child.name, exc))
        finally:
            connection.close()
    return errors


def _delete_files(roots: Roots, plan: Plan) -> list[str]:
    errors = []
    allowed = [roots.sessions, roots.grok_projects, roots.cursor_projects]
    seen = set()
    for item in plan.items:
        targets = []
        if item.session_dir is not None:
            targets.append(item.session_dir)
        targets.extend(item.transcript_dirs)
        targets.extend(item.extra_dirs)
        for target in targets:
            key = str(target)
            if key in seen:
                continue
            seen.add(key)
            try:
                _remove_tree(target, allowed)
            except OSError as exc:
                errors.append(tr("目录仍在，记录已经删掉，下次打开可能再次出现：%s：%s") % (target, exc))
        project = item.project_dir_if_empty
        if project is not None:
            try:
                _remove_if_empty(project, allowed)
            except OSError as exc:
                errors.append("%s：%s" % (project, exc))
    return errors


def _remove_tree(path: Path, allowed_roots: list[Path]) -> None:
    if not path.exists() and not path.is_symlink():
        return
    checked = _assert_under(path, allowed_roots)
    if checked.is_symlink():
        raise OSError(tr("拒绝删除符号链接"))
    if checked.is_dir():
        shutil.rmtree(checked)
    else:
        checked.unlink()


def _remove_if_empty(path: Path, allowed_roots: list[Path]) -> None:
    checked = _assert_under(path, allowed_roots)
    if checked.is_symlink() or not checked.is_dir():
        return
    if any(checked.iterdir()):
        return
    checked.rmdir()


def _assert_under(path: Path, allowed_roots: list[Path]) -> Path:
    resolved = path.resolve()
    for root in allowed_roots:
        if not root.exists():
            continue
        root_resolved = root.resolve()
        if resolved == root_resolved:
            raise OSError(tr("拒绝删除根目录 %s") % root)
        try:
            resolved.relative_to(root_resolved)
            return resolved
        except ValueError:
            continue
    raise OSError(tr("路径不在会话目录内：%s") % path)


def _put_item(connection: sqlite3.Connection, schema: str, key: str, original: object, text: str) -> None:
    payload: object = text.encode() if isinstance(original, bytes) else text
    connection.execute(
        "UPDATE %s.ItemTable SET value = ? WHERE key = ?" % schema,
        (payload, key),
    )


def _as_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


def _file_uri(path: Path, query: str) -> str:
    return "file:%s?%s" % (quote(str(path), safe="/"), query)


def _connect_snapshot(path: Path) -> sqlite3.Connection:
    # 应用开着时，刚提交的内容在 wal 里，mode=ro 才能读到。
    # 退出后 wal 被收掉，mode=ro 会在第一次查询时报 unable to open database file，
    # 这时改读已经写回主文件的 immutable 快照，并且不会新建 wal / shm。
    connection = sqlite3.connect(_file_uri(path, "mode=ro"), uri=True, timeout=30)
    try:
        connection.execute("SELECT 1 FROM sqlite_master LIMIT 1")
    except sqlite3.OperationalError as exc:
        connection.close()
        if "unable to open database file" not in str(exc).lower():
            raise
        connection = sqlite3.connect(_file_uri(path, "mode=ro&immutable=1"), uri=True, timeout=30)
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


def _connect(path: Path, readonly: bool) -> sqlite3.Connection:
    if readonly:
        connection = _connect_snapshot(path)
    else:
        connection = sqlite3.connect(str(path), timeout=30)
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


def _vacuum(path: Path) -> None:
    connection = _connect(path, readonly=False)
    try:
        connection.execute("VACUUM")
    finally:
        connection.close()


def _tree_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total


def _session_id_from_key(key: str) -> Optional[str]:
    for prefix in KV_SCOPED_PREFIXES + KV_EXACT_PREFIXES:
        if not key.startswith(prefix):
            continue
        session_id = key[len(prefix):].split(":", 1)[0]
        if UUID_RE.match(session_id):
            return session_id
    return None


def _live_ids(roots: Roots) -> set[str]:
    """仍存在的会话。目录名和 meta.json 里的 sessionId 都算，两者可能不一样。"""
    live = set(KEEP_IDS)
    if roots.sessions.is_dir():
        for directory in roots.sessions.iterdir():
            if not directory.is_dir():
                continue
            if UUID_RE.match(directory.name):
                live.add(directory.name)
            meta_path = directory / "meta.json"
            if not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            session_id = str(meta.get("sessionId") or "")
            if UUID_RE.match(session_id):
                live.add(session_id)
    if roots.state_db.is_file() and not _schema_problem(roots):
        connection = _connect(roots.state_db, readonly=True)
        try:
            for (composer_id,) in connection.execute("SELECT composerId FROM composerHeaders"):
                live.add(str(composer_id))
        finally:
            connection.close()
    return live


def _orphan_key_count(roots: Roots) -> int:
    if not roots.state_db.is_file() or _schema_problem(roots):
        return 0
    try:
        live = _live_ids(roots)
        connection = _connect(roots.state_db, readonly=True)
    except sqlite3.Error:
        # 读不到就不能判断哪些是无主记录，按 0 条返回，避免把整次清理打成报错。
        return 0
    try:
        count = 0
        for (key,) in connection.execute("SELECT key FROM cursorDiskKV"):
            session_id = _session_id_from_key(str(key))
            if session_id and session_id not in live:
                count += 1
        return count
    except sqlite3.Error:
        return 0
    finally:
        connection.close()


def _delete_orphan_kv(roots: Roots) -> int:
    if not roots.state_db.is_file() or _schema_problem(roots):
        return 0
    live = _live_ids(roots)
    connection = _connect(roots.state_db, readonly=False)
    try:
        connection.execute("BEGIN IMMEDIATE")
        removed = 0
        keys = [row[0] for row in connection.execute("SELECT key FROM cursorDiskKV")]
        for key in keys:
            session_id = _session_id_from_key(str(key))
            if session_id and session_id not in live:
                connection.execute("DELETE FROM cursorDiskKV WHERE key = ?", (key,))
                removed += 1
        connection.commit()
        return removed
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _format_time(updated_ms: int) -> str:
    if not updated_ms:
        return "-"
    return datetime.fromtimestamp(updated_ms / 1000).strftime("%Y-%m-%d %H:%M")
