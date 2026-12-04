#!/bin/bash
# 把 SwiftUI 窗口编译进「归档清理.app」。只链接系统框架，不打包额外运行时。
set -euo pipefail
cd "$(dirname "$0")"

SDK="$(xcrun --show-sdk-path)"
ARCH="$(uname -m)"
APP="归档清理.app"
OUT="$APP/Contents/MacOS/ArchiveClean"

mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp Resources/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
swiftc \
  -swift-version 5 \
  -parse-as-library \
  -O \
  -sdk "$SDK" \
  -target "${ARCH}-apple-macosx14.0" \
  -framework AppKit \
  -framework SwiftUI \
  -o "$OUT" \
  Sources/ArchiveCleanerApp.swift

codesign --force --sign - "$APP"
echo "已生成 $APP"
