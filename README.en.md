# Archive Clean

[中文](README.md)

Cleans local Grok Build (formerly Cursor) sessions on macOS. Requires macOS 14 or later.

While Grok Build is open, its databases stay busy and deletion or cache cleanup is blocked. Quit the app completely before cleaning.

## Install

`python3` must be available on the machine.

```bash
./build.sh
```

## What gets deleted

Deleting a session removes that session's own directory, transcripts, and index records. Child sessions are deleted with it.

The database file itself, content shared by multiple chats, settings, and login data are left in place.

## Command line

Run from the project directory. Without `--yes`, commands only preview.

```bash
python3 -m archive_clean list
python3 -m archive_clean delete
python3 -m archive_clean delete --yes --id <session id>
python3 -m archive_clean caches
python3 -m archive_clean gui
```
