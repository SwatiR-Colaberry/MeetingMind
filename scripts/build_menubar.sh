#!/bin/sh
# Build the menu-bar app (STORY-002) into build/MeetingMind.app, macOS 14.2+, ad-hoc signed.
#   scripts/build_menubar.sh [OUT_DIR]     default OUT_DIR: build
# The app runs the watcher from this repo with this machine's python3, so both paths are
# written into the bundle's Info.plist (an app started at login has no working folder).
# A release build is signed with a Developer ID and notarized instead. Note: each ad-hoc build
# is a new signature, so macOS may ask for microphone/system-audio permission again.
set -eu
cd "$(dirname "$0")/.."
REPO="$(pwd)"
OUT="${1:-build}"
APP="$OUT/MeetingMind.app"
PY="$(command -v python3)"
ARCH="$(uname -m)"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
cp native/macos/MenuBar-Info.plist "$APP/Contents/Info.plist"
plutil -insert MMRepoRoot -string "$REPO" "$APP/Contents/Info.plist"
plutil -insert MMPython -string "$PY" "$APP/Contents/Info.plist"
swiftc -O -swift-version 5 -target "$ARCH-apple-macos14.2" \
  native/macos/menubar.swift -o "$APP/Contents/MacOS/MeetingMind"
codesign --force --sign - --identifier com.meetingmind.app "$APP"
echo "built $APP"
