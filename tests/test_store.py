"""用临时目录验证：只删归档，未归档、哈希块和保留草稿都还在。"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import time

from archive_clean.store import (
    Roots,
    _connect,
    apply_plan,
    build_plan,
    clean_caches,
    describe_session,
    render_caches,
    render_plan,
    scan,
)

ARCHIVED = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ACTIVE = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
CHILD = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"


def _roots(path: Path) -> Roots:
    return Roots(
        sessions=path / "sessions",
        grok_projects=path / "grok-projects",
        cursor_projects=path / "cursor-projects",
        state_db=path / "state.vscdb",
        daemon_db=path / "data.sqlite",
        search_db=path / "conversation-search.db",
        workspace_root=path / "workspaceStorage",
        backup_root=path / "backups",
        app_support=path / "CursorSupport",
    )


def _write_meta(directory: Path, session_id: str, archived: bool, title: str) -> None:
    directory.mkdir(parents=True)
    (directory / "meta.json").write_text(
        json.dumps(
            {
                "sessionId": session_id,
                "title": title,
                "isArchived": archived,
                "updatedAtMs": 1796260000000,
            }
        ),
        encoding="utf-8",
    )
    (directory / "session.sqlite").write_bytes(b"session")


def _build_state(path: Path) -> None:
    connection = sqlite3.connect(str(path))
    connection.execute(
        """
        CREATE TABLE composerHeaders (
            composerId TEXT PRIMARY KEY,
            workspaceId TEXT,
            createdAt INTEGER,
            lastUpdatedAt INTEGER,
            isArchived INTEGER,
            isSubagent INTEGER,
            recency INTEGER,
            checkpointAt INTEGER,
            value TEXT,
            subagentTypeName TEXT
        )
        """
    )
    connection.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value BLOB)")
    connection.execute("CREATE TABLE ItemTable (key TEXT UNIQUE, value BLOB)")
    connection.execute(
        "INSERT INTO composerHeaders VALUES (?, '', 1, 10, 1, 0, 10, NULL, ?, '')",
        (ARCHIVED, json.dumps({"name": "审查回归风险", "composerId": ARCHIVED})),
    )
    connection.execute(
        "INSERT INTO composerHeaders VALUES (?, '', 1, 11, 0, 0, 11, NULL, ?, '')",
        (ACTIVE, json.dumps({"name": "当前对话", "composerId": ACTIVE})),
    )
    connection.execute(
        "INSERT INTO composerHeaders VALUES ('empty-state-draft', '', 1, 12, 0, 0, 12, NULL, '{}', '')"
    )
    connection.execute(
        "INSERT INTO composerHeaders VALUES (?, '', 1, 9, 0, 1, 9, NULL, ?, '')",
        (CHILD, json.dumps({"name": "子会话", "parentComposerId": ARCHIVED})),
    )
    connection.executemany(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        [
            ("bubbleId:%s:1" % ARCHIVED, b"old"),
            ("checkpointId:%s:1" % ARCHIVED, b"cp"),
            ("composerData:%s" % ARCHIVED, b"meta"),
            ("bubbleId:%s:1" % ACTIVE, b"live"),
            ("agentKv:blob:deadbeef", b"shared"),
            ("composer.content.abc", b"shared-content"),
            ("inlineDiff:workspace:1", b"editor"),
        ],
    )
    connection.execute(
        "INSERT INTO ItemTable VALUES (?, ?)",
        (
            "cursor/glass.tabs.v2/workspace/state.json",
            json.dumps(
                {
                    "workspaceTabs": [
                        {"id": "agent-chat:%s" % ARCHIVED, "kind": "agentChat", "props": {"agentId": ARCHIVED}},
                        {"id": "agent-chat:%s" % ACTIVE, "kind": "agentChat", "props": {"agentId": ACTIVE}},
                        {"id": "browser-1", "kind": "browser"},
                    ],
                    "stableTabs": [],
                    "activeTarget": {"tabId": "agent-chat:%s" % ARCHIVED},
                }
            ).encode(),
        ),
    )
    connection.execute(
        "INSERT INTO ItemTable VALUES (?, ?)",
        ("cursor/glass.lastRealAgent", ARCHIVED.encode()),
    )
    connection.commit()
    connection.close()


def _build_search(path: Path) -> None:
    connection = sqlite3.connect(str(path))
    connection.execute(
        """
        CREATE TABLE conversations (
            fts_rowid INTEGER PRIMARY KEY,
            id TEXT,
            title TEXT
        )
        """
    )
    connection.execute("CREATE TABLE conversation_fts (rowid INTEGER PRIMARY KEY, title TEXT)")
    connection.execute("CREATE TABLE conversation_search_candidates (id TEXT PRIMARY KEY, updated_at INTEGER)")
    connection.execute("INSERT INTO conversations VALUES (1, ?, '审查回归风险')", (ARCHIVED,))
    connection.execute("INSERT INTO conversations VALUES (2, ?, '当前对话')", (ACTIVE,))
    connection.execute("INSERT INTO conversation_fts VALUES (1, 'old')")
    connection.execute("INSERT INTO conversation_fts VALUES (2, 'live')")
    connection.execute("INSERT INTO conversation_search_candidates VALUES (?, 1)", (ARCHIVED,))
    connection.commit()
    connection.close()


class ArchiveCleanTests(unittest.TestCase):
    def setUp(self) -> None:
        # 断言的是简体文案。环境里若已指定英文，先拿掉，结束时再放回去。
        self._saved_lang = os.environ.get("ARCHIVE_CLEAN_LANG")
        os.environ.pop("ARCHIVE_CLEAN_LANG", None)
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.roots = _roots(self.root)
        _write_meta(self.roots.sessions / ARCHIVED, ARCHIVED, True, "审查回归风险")
        _write_meta(self.roots.sessions / ACTIVE, ACTIVE, False, "当前对话")
        _build_state(self.roots.state_db)
        _build_search(self.roots.search_db)
        connection = sqlite3.connect(str(self.roots.daemon_db))
        connection.execute("CREATE TABLE ItemTable (key TEXT UNIQUE, value BLOB)")
        connection.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            ("agentHostDaemon:execConfig:%s" % ARCHIVED, b"{}"),
        )
        connection.execute("INSERT INTO ItemTable VALUES ('agentHost:readerFloor', x'01')")
        connection.commit()
        connection.close()
        archived_transcript = (
            self.roots.cursor_projects / "demo" / "agent-transcripts" / ARCHIVED
        )
        archived_transcript.mkdir(parents=True)
        (archived_transcript / "chat.jsonl").write_text("archived", encoding="utf-8")
        active_transcript = self.roots.cursor_projects / "demo" / "agent-transcripts" / ACTIVE
        active_transcript.mkdir(parents=True)
        (active_transcript / "chat.jsonl").write_text("active", encoding="utf-8")
        (self.roots.cursor_projects / "demo" / "agent-tools").mkdir()
        (self.roots.cursor_projects / "demo" / "agent-tools" / "tool.txt").write_text("keep", encoding="utf-8")
        unrooted = self.roots.grok_projects / ("unrooted-%s" % ARCHIVED)
        (unrooted / "agent-tools").mkdir(parents=True)
        (unrooted / "agent-tools" / "blob.txt").write_text("gone", encoding="utf-8")
        child_transcript = self.roots.cursor_projects / "demo" / "agent-transcripts" / CHILD
        child_transcript.mkdir(parents=True)
        (child_transcript / "chat.jsonl").write_text("child", encoding="utf-8")
        workspace = self.roots.workspace_root / "ws"
        workspace.mkdir(parents=True)
        connection = sqlite3.connect(str(workspace / "state.vscdb"))
        connection.execute("CREATE TABLE ItemTable (key TEXT UNIQUE, value BLOB)")
        connection.execute(
            "INSERT INTO ItemTable VALUES ('composer.composerData', ?)",
            (
                json.dumps(
                    {"selectedComposerIds": [ARCHIVED, ACTIVE], "lastFocusedComposerIds": [ARCHIVED]}
                ).encode(),
            ),
        )
        connection.commit()
        connection.close()

    def tearDown(self) -> None:
        self.temporary.cleanup()
        if self._saved_lang is None:
            os.environ.pop("ARCHIVE_CLEAN_LANG", None)
        else:
            os.environ["ARCHIVE_CLEAN_LANG"] = self._saved_lang

    def test_dry_run_writes_nothing(self) -> None:
        plan = build_plan(self.roots)
        text = render_plan(plan)
        self.assertIn(ARCHIVED, text)
        self.assertNotIn("当前对话", text)
        before = (self.roots.sessions / ARCHIVED / "meta.json").read_text(encoding="utf-8")
        result = apply_plan(self.roots, plan, running=True)
        self.assertFalse(result.wrote)
        self.assertIn("正在运行", result.blocked)
        self.assertEqual(before, (self.roots.sessions / ARCHIVED / "meta.json").read_text(encoding="utf-8"))

    def test_delete_archived_only(self) -> None:
        plan = build_plan(self.roots)
        self.assertEqual([item.id for item in plan.items], [ARCHIVED])
        result = apply_plan(self.roots, plan, backup=True, vacuum=True, running=False)
        self.assertTrue(result.wrote, result.blocked)
        self.assertFalse((self.roots.sessions / ARCHIVED).exists())
        self.assertTrue((self.roots.sessions / ACTIVE / "meta.json").is_file())
        self.assertFalse((self.roots.cursor_projects / "demo" / "agent-transcripts" / ARCHIVED).exists())
        self.assertTrue((self.roots.cursor_projects / "demo" / "agent-transcripts" / ACTIVE / "chat.jsonl").is_file())
        self.assertEqual(
            (self.roots.cursor_projects / "demo" / "agent-tools" / "tool.txt").read_text(encoding="utf-8"),
            "keep",
        )
        self.assertFalse((self.roots.grok_projects / ("unrooted-%s" % ARCHIVED)).exists())
        self.assertFalse((self.roots.cursor_projects / "demo" / "agent-transcripts" / CHILD).exists())

        connection = sqlite3.connect(str(self.roots.state_db))
        left = {row[0] for row in connection.execute("SELECT composerId FROM composerHeaders")}
        self.assertEqual(left, {ACTIVE, "empty-state-draft"})
        keys = {row[0] for row in connection.execute("SELECT key FROM cursorDiskKV")}
        self.assertIn("bubbleId:%s:1" % ACTIVE, keys)
        self.assertIn("agentKv:blob:deadbeef", keys)
        self.assertIn("composer.content.abc", keys)
        self.assertIn("inlineDiff:workspace:1", keys)
        self.assertFalse(any(ARCHIVED in key or CHILD in key for key in keys))
        tabs = json.loads(
            connection.execute(
                "SELECT value FROM ItemTable WHERE key = 'cursor/glass.tabs.v2/workspace/state.json'"
            ).fetchone()[0]
        )
        self.assertEqual([tab["id"] for tab in tabs["workspaceTabs"]], ["agent-chat:%s" % ACTIVE, "browser-1"])
        self.assertEqual(tabs["activeTarget"], {})
        pointer = connection.execute(
            "SELECT value FROM ItemTable WHERE key = 'cursor/glass.lastRealAgent'"
        ).fetchone()[0]
        self.assertEqual(pointer, b"")
        connection.close()

        search = sqlite3.connect(str(self.roots.search_db))
        search_ids = {row[0] for row in search.execute("SELECT id FROM conversations")}
        self.assertEqual(search_ids, {ACTIVE})
        self.assertEqual(search.execute("SELECT count(*) FROM conversation_fts").fetchone()[0], 1)
        search.close()

        daemon = sqlite3.connect(str(self.roots.daemon_db))
        daemon_keys = {row[0] for row in daemon.execute("SELECT key FROM ItemTable")}
        self.assertEqual(daemon_keys, {"agentHost:readerFloor"})
        daemon.close()

        workspace = sqlite3.connect(str(self.roots.workspace_root / "ws" / "state.vscdb"))
        selected = json.loads(
            workspace.execute("SELECT value FROM ItemTable WHERE key = 'composer.composerData'").fetchone()[0]
        )
        self.assertEqual(selected["selectedComposerIds"], [ACTIVE])
        self.assertEqual(selected["lastFocusedComposerIds"], [])
        workspace.close()

        self.assertTrue(Path(result.backup_dir, "manifest.json").is_file())
        self.assertTrue(Path(result.backup_dir, "sessions", ARCHIVED, "meta.json").is_file())

    def test_can_delete_selected_active_chat(self) -> None:
        plan = build_plan(self.roots, [ACTIVE])
        result = apply_plan(self.roots, plan, backup=False, running=False)
        self.assertTrue(result.wrote, result.blocked)
        self.assertFalse((self.roots.sessions / ACTIVE).exists())
        self.assertTrue((self.roots.sessions / ARCHIVED / "meta.json").is_file())

    def test_older_than_keeps_recent_chat(self) -> None:
        now_ms = int(time.time() * 1000)
        meta = self.roots.sessions / ACTIVE / "meta.json"
        payload = json.loads(meta.read_text(encoding="utf-8"))
        payload["updatedAtMs"] = now_ms
        meta.write_text(json.dumps(payload), encoding="utf-8")
        old_meta = self.roots.sessions / ARCHIVED / "meta.json"
        old_payload = json.loads(old_meta.read_text(encoding="utf-8"))
        old_payload["updatedAtMs"] = now_ms - 40 * 86_400_000
        old_meta.write_text(json.dumps(old_payload), encoding="utf-8")
        plan = build_plan(self.roots, older_than_days=30)
        self.assertEqual([item.id for item in plan.items], [ARCHIVED])

    def test_clean_caches_keeps_database(self) -> None:
        cache = self.roots.app_support / "Cache"
        cache.mkdir(parents=True)
        (cache / "blob.bin").write_bytes(b"1234")
        backup = self.roots.app_support / "User/globalStorage/state.vscdb.backup"
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b"old-backup")
        connection = sqlite3.connect(str(self.roots.state_db))
        orphan = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
        connection.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            ("bubbleId:%s:1" % orphan, b"orphan"),
        )
        connection.commit()
        connection.close()
        result = clean_caches(self.roots, running=False)
        self.assertTrue(result.wrote, result.blocked)
        self.assertFalse(cache.exists())
        self.assertFalse(backup.exists())
        self.assertTrue(self.roots.state_db.is_file())
        connection = sqlite3.connect(str(self.roots.state_db))
        keys = {row[0] for row in connection.execute("SELECT key FROM cursorDiskKV")}
        connection.close()
        self.assertNotIn("bubbleId:%s:1" % orphan, keys)
        self.assertIn("bubbleId:%s:1" % ACTIVE, keys)
        self.assertIn("agentKv:blob:deadbeef", keys)

    def test_open_session_sqlite_blocks_delete(self) -> None:
        plan = build_plan(self.roots, [ARCHIVED])
        handle = (self.roots.sessions / ARCHIVED / "session.sqlite").open("rb")
        try:
            result = apply_plan(self.roots, plan, backup=False, running=False)
        finally:
            handle.close()
        self.assertFalse(result.wrote)
        self.assertIn("仍被打开", result.blocked)
        self.assertTrue((self.roots.sessions / ARCHIVED / "meta.json").is_file())

    def test_blocked_placeholder_title_follows_language(self) -> None:
        meta = self.roots.sessions / ARCHIVED / "meta.json"
        payload = json.loads(meta.read_text(encoding="utf-8"))
        payload["title"] = "未命名会话"
        meta.write_text(json.dumps(payload), encoding="utf-8")
        connection = sqlite3.connect(str(self.roots.state_db))
        connection.execute(
            "UPDATE composerHeaders SET value = ? WHERE composerId = ?",
            (json.dumps({"name": "", "composerId": ARCHIVED}), ARCHIVED),
        )
        connection.commit()
        connection.close()
        os.environ["ARCHIVE_CLEAN_LANG"] = "en"
        plan = build_plan(self.roots, [ARCHIVED])
        handle = (self.roots.sessions / ARCHIVED / "session.sqlite").open("rb")
        try:
            result = apply_plan(self.roots, plan, backup=False, running=False)
        finally:
            handle.close()
        self.assertFalse(result.wrote)
        self.assertIn("Untitled Session", result.blocked)
        self.assertNotIn("未命名会话", result.blocked)

    def test_orphan_kv_keeps_session_when_folder_name_differs(self) -> None:
        folder = self.roots.sessions / "ffffffff-ffff-4fff-8fff-ffffffffffff"
        real_id = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
        _write_meta(folder, real_id, archived=True, title="编号和目录不同")
        connection = sqlite3.connect(str(self.roots.state_db))
        orphan = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
        connection.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            ("bubbleId:%s:1" % real_id, b"live"),
        )
        connection.execute(
            "INSERT INTO cursorDiskKV VALUES (?, ?)",
            ("bubbleId:%s:9" % orphan, b"orphan"),
        )
        connection.commit()
        connection.close()
        result = clean_caches(self.roots, running=False)
        self.assertTrue(result.wrote, result.blocked)
        connection = sqlite3.connect(str(self.roots.state_db))
        keys = {row[0] for row in connection.execute("SELECT key FROM cursorDiskKV")}
        connection.close()
        self.assertIn("bubbleId:%s:1" % real_id, keys)
        self.assertNotIn("bubbleId:%s:9" % orphan, keys)

    def test_readonly_sees_open_wal_and_survives_quit(self) -> None:
        writer = sqlite3.connect(str(self.roots.state_db))
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE probe (id TEXT)")
        writer.commit()
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("INSERT INTO probe VALUES ('only-wal')")
        writer.commit()
        reader = _connect(self.roots.state_db, readonly=True)
        try:
            self.assertEqual(reader.execute("SELECT id FROM probe").fetchall(), [("only-wal",)])
        finally:
            reader.close()
        writer.close()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.roots.state_db) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        plan = build_plan(self.roots, include_active=True)
        self.assertIn(ARCHIVED, [item.id for item in plan.items])
        self.assertFalse(Path(str(self.roots.state_db) + "-wal").exists())
        self.assertFalse(Path(str(self.roots.state_db) + "-shm").exists())

    def test_unreadable_state_db_does_not_hide_other_sessions(self) -> None:
        os.chmod(self.roots.state_db, 0)
        try:
            found = scan(self.roots)
            self.assertTrue(any(item.id == ARCHIVED for item in found.chats))
            self.assertTrue(any("state.vscdb" in warning for warning in found.warnings))
            detail = describe_session(self.roots, ARCHIVED)
            self.assertEqual(detail["id"], ARCHIVED)
            text = render_caches(self.roots)
            self.assertIn("可清理缓存", text)
        finally:
            os.chmod(self.roots.state_db, 0o644)

    def test_list_still_works_after_wal_sidecars_are_removed(self) -> None:
        connection = sqlite3.connect(str(self.roots.state_db))
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.close()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.roots.state_db) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        plan = build_plan(self.roots, include_active=True)
        self.assertIn(ARCHIVED, [item.id for item in plan.items])
        self.assertFalse(Path(str(self.roots.state_db) + "-wal").exists())

    def test_closed_session_is_idle_until_database_opens(self) -> None:
        plan = build_plan(self.roots, include_active=True)
        by_id = {item.id: item for item in plan.items}
        self.assertFalse(by_id[ACTIVE].in_use)
        self.assertFalse(by_id[ARCHIVED].in_use)
        handle = (self.roots.sessions / ACTIVE / "session.sqlite").open("rb")
        try:
            plan = build_plan(self.roots, include_active=True)
            by_id = {item.id: item for item in plan.items}
            self.assertTrue(by_id[ACTIVE].in_use)
            self.assertFalse(by_id[ARCHIVED].in_use)
        finally:
            handle.close()

    def test_describe_lists_subagent_and_files(self) -> None:
        transcript = self.roots.cursor_projects / "demo" / "agent-transcripts" / ARCHIVED
        subagent = transcript / "subagents" / "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee.jsonl"
        subagent.parent.mkdir()
        subagent.write_text(
            json.dumps(
                {
                    "role": "user",
                    "message": {"content": [{"type": "text", "text": "<user_query>核对子代理文件</user_query>"}]},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        payload = describe_session(self.roots, ARCHIVED)
        titles = {item["title"] for item in payload["subagents"]}
        self.assertIn("核对子代理文件", titles)
        self.assertIn(CHILD, {item["id"] for item in payload["subagents"]})
        names = {item["name"] for item in payload["files"]}
        self.assertIn("meta.json", names)
        self.assertIn("session.sqlite", names)
        self.assertIn("blob.txt", names)
        self.assertGreater(payload["totalBytes"], 0)

    def test_workspace_name_comes_from_directory(self) -> None:
        meta = self.roots.sessions / ARCHIVED / "meta.json"
        payload = json.loads(meta.read_text(encoding="utf-8"))
        payload["workspacePaths"] = ["/tmp/demo/cursor-archive-clean"]
        meta.write_text(json.dumps(payload), encoding="utf-8")
        plan = build_plan(self.roots, include_active=True)
        by_id = {item.id: item for item in plan.items}
        self.assertEqual(by_id[ARCHIVED].workspace, "cursor-archive-clean")
        self.assertEqual(by_id[ACTIVE].workspace, "")

    def test_workspace_paths_stay_separate(self) -> None:
        meta = self.roots.sessions / ARCHIVED / "meta.json"
        payload = json.loads(meta.read_text(encoding="utf-8"))
        paths = ["/tmp/demo/cursor-archive-clean", "/tmp/demo/other"]
        payload["workspacePaths"] = paths
        meta.write_text(json.dumps(payload), encoding="utf-8")
        detail = describe_session(self.roots, ARCHIVED)
        self.assertEqual(detail["workspacePaths"], paths)
        self.assertEqual(detail["workspace"], "、".join(paths))
        os.environ["ARCHIVE_CLEAN_LANG"] = "en"
        detail = describe_session(self.roots, ARCHIVED)
        self.assertEqual(detail["workspacePaths"], paths)
        self.assertEqual(detail["workspace"], ", ".join(paths))

    def test_child_sessions_stay_off_the_list_and_follow_parent(self) -> None:
        side = "12121212-1212-4121-8121-121212121212"
        agent = "34343434-3434-4343-8343-343434343434"
        orphan = "56565656-5656-4565-8565-565656565656"
        missing = "78787878-7878-4787-8787-787878787878"
        _write_meta(self.roots.sessions / side, side, False, "侧边会话")
        _write_meta(self.roots.sessions / agent, agent, False, "")
        _write_meta(self.roots.sessions / orphan, orphan, False, "父会话已不在")
        connection = sqlite3.connect(str(self.roots.daemon_db))
        connection.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            (
                "agentHostDaemon:execConfig:%s" % side,
                json.dumps({"sideChat": {"parentSessionId": ACTIVE, "seedTurnCount": 5}}).encode(),
            ),
        )
        connection.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            (
                "agentHostDaemon:execConfig:%s" % agent,
                json.dumps({"parent": {"parentSessionId": ARCHIVED, "rootSessionId": ARCHIVED}}).encode(),
            ),
        )
        connection.execute(
            "INSERT INTO ItemTable VALUES (?, ?)",
            (
                "agentHostDaemon:execConfig:%s" % orphan,
                json.dumps({"parent": {"parentSessionId": missing}}).encode(),
            ),
        )
        connection.commit()
        connection.close()

        found = scan(self.roots)
        ids = [item.id for item in found.chats]
        self.assertIn(ARCHIVED, ids)
        self.assertIn(ACTIVE, ids)
        self.assertIn(orphan, ids)
        self.assertNotIn(side, ids)
        self.assertNotIn(agent, ids)

        detail = describe_session(self.roots, ARCHIVED)
        self.assertIn(agent, {item["id"] for item in detail["subagents"]})
        active_detail = describe_session(self.roots, ACTIVE)
        self.assertIn("侧边会话", {item["title"] for item in active_detail["subagents"]})

        plan = build_plan(self.roots)
        result = apply_plan(self.roots, plan, backup=False, running=False)
        self.assertTrue(result.wrote, result.blocked)
        self.assertFalse((self.roots.sessions / agent).exists())
        self.assertTrue((self.roots.sessions / side).exists())
        self.assertTrue((self.roots.sessions / ACTIVE).exists())

    def test_unknown_id_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            build_plan(self.roots, ["dddddddd-dddd-4ddd-8ddd-dddddddddddd"])

    def test_unknown_schema_blocks_write(self) -> None:
        connection = sqlite3.connect(str(self.roots.state_db))
        connection.execute("ALTER TABLE composerHeaders DROP COLUMN isArchived")
        connection.commit()
        connection.close()
        plan = build_plan(self.roots)
        result = apply_plan(self.roots, plan, running=False)
        self.assertFalse(result.wrote)
        self.assertIn("isArchived", result.blocked)
        self.assertTrue((self.roots.sessions / ARCHIVED / "meta.json").is_file())


if __name__ == "__main__":
    unittest.main()
