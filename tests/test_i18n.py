"""界面语言：只有简体中文和英文。其他语言用英文。"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

from archive_clean.i18n import display_title, more_label, tr

ROOT = Path(__file__).resolve().parents[1]
STRINGS = re.compile(r'"((?:\\.|[^"\\])*)"\s*=\s*"((?:\\.|[^"\\])*)"\s*;')
PLACEHOLDER = re.compile(r"%(?:\d+\$)?(?:lld|@|d|s)")


def load_strings(path: Path) -> dict[str, str]:
    pairs = STRINGS.findall(path.read_text(encoding="utf-8"))
    return dict(pairs)


def swift_keys() -> set[str]:
    text = (ROOT / "Sources/ArchiveCleanerApp.swift").read_text(encoding="utf-8")
    keys = set(re.findall(r'(?:L10n\.t|Window)\(\s*"((?:\\.|[^"\\])*)"', text))
    # 这些键来自数据里的固定文案，运行时才拿去翻译。
    keys.update({"子会话", "桌面会话", "旧聊天库", "会话数据", "工具输出", "附件", "其他"})
    return keys


class I18nTests(unittest.TestCase):
    def tearDown(self) -> None:
        os.environ.pop("ARCHIVE_CLEAN_LANG", None)

    def test_default_stays_simplified(self) -> None:
        os.environ.pop("ARCHIVE_CLEAN_LANG", None)
        self.assertIn("正在运行", tr("Grok Build 正在运行。退出应用后才能删除。"))

    def test_english_backend_message(self) -> None:
        os.environ["ARCHIVE_CLEAN_LANG"] = "en"
        text = tr("Grok Build 正在运行。退出应用后才能删除。")
        self.assertEqual(text, "Grok Build is running. Quit it before deleting.")

    def test_simplified_stays_chinese(self) -> None:
        for lang in ("zh-Hans", "zh-CN", "zh-Hans-CN"):
            os.environ["ARCHIVE_CLEAN_LANG"] = lang
            text = tr("Grok Build 正在运行。退出应用后才能删除。")
            self.assertIn("正在运行", text, lang)

    def test_placeholder_titles_follow_language(self) -> None:
        os.environ["ARCHIVE_CLEAN_LANG"] = "zh-Hans"
        self.assertEqual(display_title("未命名会话"), "未命名会话")
        self.assertEqual(display_title("我的标题"), "我的标题")
        os.environ["ARCHIVE_CLEAN_LANG"] = "en"
        self.assertEqual(display_title("未命名会话"), "Untitled Session")
        self.assertEqual(display_title("子会话"), "Child Session")
        self.assertEqual(display_title("我的标题"), "我的标题")

    def test_more_label_counts_differ_by_language(self) -> None:
        os.environ["ARCHIVE_CLEAN_LANG"] = "zh-Hans"
        self.assertEqual(more_label(4, 3), " 等 4 条")
        os.environ["ARCHIVE_CLEAN_LANG"] = "en"
        self.assertEqual(more_label(4, 3), " and 1 more")

    def test_other_languages_use_english(self) -> None:
        expected = "Grok Build is running. Quit it before deleting."
        for lang in ("zh-Hant", "zh-TW", "zh-HK", "ja", "fr"):
            os.environ["ARCHIVE_CLEAN_LANG"] = lang
            self.assertEqual(tr("Grok Build 正在运行。退出应用后才能删除。"), expected, lang)

    def test_ui_catalogs_cover_swift_keys(self) -> None:
        self.assertFalse((ROOT / "Resources/zh-Hant.lproj").exists())
        needed = swift_keys()
        catalogs = {
            "en": load_strings(ROOT / "Resources/en.lproj/Localizable.strings"),
            "zh-Hans": load_strings(ROOT / "Resources/zh-Hans.lproj/Localizable.strings"),
        }
        for name, table in catalogs.items():
            missing = sorted(needed - set(table))
            self.assertEqual(missing, [], name)
        for key in needed:
            expected = PLACEHOLDER.findall(key)
            for name, table in catalogs.items():
                self.assertEqual(PLACEHOLDER.findall(table[key]), expected, f"{name}: {key}")


if __name__ == "__main__":
    unittest.main()
