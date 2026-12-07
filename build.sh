#!/bin/bash
# 把 SwiftUI 窗口编译进「Archive Clean.app」。只链接系统框架，不打包额外运行时。
set -euo pipefail
cd "$(dirname "$0")"

SDK="$(xcrun --show-sdk-path)"
ARCH="$(uname -m)"
APP="Archive Clean.app"
OUT="$APP/Contents/MacOS/ArchiveClean"

mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp Resources/Info.plist "$APP/Contents/Info.plist"
cp Resources/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
rm -rf "$APP/Contents/Resources/"*.lproj
cp -R Resources/*.lproj "$APP/Contents/Resources/"
# 把清理引擎放进应用包。移到「应用程序」后不再依赖项目目录。
rm -rf "$APP/Contents/Resources/archive_clean"
rsync -a --exclude '__pycache__' --exclude '*.pyc' archive_clean "$APP/Contents/Resources/"
swiftc \
  -swift-version 5 \
  -parse-as-library \
  -O \
  -sdk "$SDK" \
  -target "${ARCH}-apple-macosx14.0" \
  -framework AppKit \
  -framework SwiftUI \
  -o "$OUT" \
  Sources/L10n.swift \
  Sources/ArchiveCleanerApp.swift

codesign --force --sign - "$APP"
# 磁盘映像里放好应用和「应用程序」快捷方式，打开后拖过去即可安装。
DMG="Archive Clean.dmg"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -volname "Archive Clean" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
echo "已生成 $APP"
echo "已生成 $DMG"
