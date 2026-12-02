#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
xcodebuild -project ios/BodyCoach.xcodeproj -scheme BodyCoach -configuration Release \
  -destination 'generic/platform=iOS' -derivedDataPath build/Derived \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO build >build/device.log 2>&1 || {
  grep -E -A 2 'error:|BUILD FAILED' build/device.log | tail -50
  exit 1
}
python3 scripts/package_ios.py "$@"
