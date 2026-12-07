# Archive Clean

[English](README.en.md)

清理 macOS 上 Grok Build（原 Cursor）的本地会话。只支持 macOS 14 及以上。

Grok Build 还开着时，数据库仍被占用，删除和清理缓存会被拦住。请先完全退出，再操作。

## 安装

需要本机有 `python3`。

```bash
./build.sh
```

## 会删什么

删除会话时，会清掉该会话自己的目录、转录和索引记录，子会话一并删掉。

整库、多条对话共用的内容、设置和登录数据保持不动。

## 命令行

在项目目录中运行。不加 `--yes` 时只预览。

```bash
python3 -m archive_clean list
python3 -m archive_clean delete
python3 -m archive_clean delete --yes --id <会话 id>
python3 -m archive_clean caches
python3 -m archive_clean gui
```
