#!/bin/sh
# Build the macOS capture helper (STORY-001) into build/mmcapture, macOS 14.2+, ad-hoc signed.
# A release build is signed with a Developer ID and notarized instead.
set -eu
cd "$(dirname "$0")/.."
mkdir -p build
ARCH="$(uname -m)"
swiftc -O -swift-version 5 -target "$ARCH-apple-macos14.2" \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker native/macos/Info.plist \
  native/macos/mmcapture.swift -o build/mmcapture
codesign --force --sign - --identifier com.meetingmind.mmcapture build/mmcapture
echo "built build/mmcapture"
