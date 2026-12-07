"""界面文案。源语言是简体中文，窗口会通过 ARCHIVE_CLEAN_LANG 指定语言。只有简体用中文，其他语言用英文。"""

from __future__ import annotations

import os

_EN = {
    "工作区数据库": "workspace databases",
    "数据库正在被占用（%s）。请完全退出 Grok Build 后再删除。": (
        "A database is in use (%s). Quit Grok Build completely before deleting."
    ),
    "这些会话不存在，工具不会删除：": "These sessions do not exist and will not be deleted: ",
    "天数不能为负。": "The number of days cannot be negative.",
    "没有可删除的会话。": "There are no sessions to delete.",
    "Grok Build 正在运行。退出应用后才能删除。": "Grok Build is running. Quit it before deleting.",
    "无法读取 state.vscdb：%s": "Couldn't read state.vscdb: %s",
    "拒绝删除保留项或非法 id：%s": "Refusing to delete a reserved or invalid id: %s",
    "这些会话的会话库仍被打开（%s）。请完全退出 Grok Build 后再删除。": (
        "These sessions still have an open store (%s). Quit Grok Build completely before deleting."
    ),
    "备份失败，没有删除：%s": "Backup failed, so nothing was deleted: %s",
    "数据库未修改：%s": "The database was not changed: %s",
    "压缩数据库失败：%s": "Couldn't compact the database: %s",
    "Grok Build 正在运行。退出应用后再清缓存。": "Grok Build is running. Quit it before cleaning caches.",
    "无主会话记录未清理：%s": "Orphaned session records were not cleaned: %s",
    "%s：%s": "%s: %s",
    "没有可清理的缓存。": "There is no cache to clean.",
    "Grok Build 正在运行。退出应用后再压缩。": "Grok Build is running. Quit it before compacting.",
    "找不到 state.vscdb。": "Couldn't find state.vscdb.",
    "state.vscdb 没有 composerHeaders，已停止写入。": (
        "state.vscdb has no composerHeaders table, so nothing was written."
    ),
    "composerHeaders 缺少 isArchived，已停止写入。": (
        "composerHeaders is missing isArchived, so nothing was written."
    ),
    "state.vscdb 没有 cursorDiskKV，已停止写入。": (
        "state.vscdb has no cursorDiskKV table, so nothing was written."
    ),
    "工作区数据库正在被占用，未修改：%s": "A workspace database is in use and was not changed: %s",
    "工作区数据库未修改：%s：%s": "A workspace database was not changed: %s: %s",
    "目录仍在，记录已经删掉，下次打开可能再次出现：%s：%s": (
        "The folder is still there. Its record was removed and may show up again next time: %s: %s"
    ),
    "拒绝删除符号链接": "Refusing to delete a symbolic link",
    "拒绝删除根目录 %s": "Refusing to delete the root directory %s",
    "路径不在会话目录内：%s": "The path is outside the session directories: %s",
    "无法读取数据库：%s": "Couldn't read the database: %s",
    "非法会话 id。": "The session id is invalid.",
    "这个会话不存在。": "This session does not exist.",
}


def language() -> str:
    """只有简体中文用中文。其他语言用英文。未指定时保持简体。"""
    raw = os.environ.get("ARCHIVE_CLEAN_LANG", "").replace("_", "-").strip().lower()
    if not raw:
        return "zh-Hans"
    if raw == "zh" or raw.startswith(("zh-hans", "zh-cn", "zh-sg")):
        return "zh-Hans"
    return "en"


def tr(text: str) -> str:
    if language() == "en":
        return _EN.get(text, text)
    return text


_TITLES = {
    "未命名会话": "Untitled Session",
    "子会话": "Child Session",
}


def display_title(title: str) -> str:
    """占位标题随界面语言。用户自己写的标题保持原样。"""
    if language() != "en":
        return title
    return _TITLES.get(title, title)


def join_names(parts: list[str]) -> str:
    if language() == "en":
        return ", ".join(parts)
    return "、".join(parts)


def more_label(total: int, shown: int) -> str:
    """列出前几条之后的后缀。中文 N 是总数，英文 N 是没列出的条数。"""
    if language() == "en":
        return " and %d more" % (total - shown)
    return " 等 %d 条" % total
