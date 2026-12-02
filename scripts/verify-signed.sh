#!/bin/bash
# macOS: bash scripts/verify-signed.sh signed.ipa [expected.mobileprovision] [original-unsigned.ipa]
set -euo pipefail
[[ $# -ge 1 ]] || { echo '请指定重签 IPA'; exit 1; }
ipa=$1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
python3 - "$ipa" "$tmp" <<'PY'
import sys
from pathlib import Path
from zipfile import ZipFile
dest=Path(sys.argv[2]).resolve()
with ZipFile(sys.argv[1]) as archive:
    for item in archive.infolist():
        path=(dest/item.filename).resolve()
        if not path.is_relative_to(dest): raise SystemExit("安装包路径有误")
        if item.is_dir(): continue
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(archive.read(item))
        path.chmod((item.external_attr >> 16) & 0o777 or 0o644)
PY
shopt -s nullglob
apps=("$tmp"/Payload/*.app)
[[ ${#apps[@]} -eq 1 ]] || { echo '需要恰好一个主 App'; exit 1; }
app=${apps[0]}
codesign --verify --strict --deep "$app"
codesign -d --entitlements - --xml "$app" >"$tmp/e.plist" || { echo '无法读取 Mach-O 签名权限'; exit 1; }
(cd "$tmp" && codesign -d --extract-certificates "$app") || { echo '无法读取签名证书链'; exit 1; }
security cms -D -i "$app/embedded.mobileprovision" >"$tmp/p.plist"
if [[ $# -gt 1 ]]; then security cms -D -i "$2" >"$tmp/expected.plist"; fi
PYTHONPATH="$(cd "$(dirname "$0")" && pwd)" python3 - "$tmp" "$app" "${3:-}" <<'PY'
from datetime import datetime,timezone
from pathlib import Path
from zipfile import ZipFile
from package_ios import launch_storyboard
import plistlib,sys
t,app=map(Path,sys.argv[1:3])
p,e,info=[plistlib.loads(x.read_bytes()) for x in (t/'p.plist',t/'e.plist',app/'Info.plist')]
allowed=p['Entitlements']
bid=info['CFBundleIdentifier']
expected_id=allowed['application-identifier']
assert bid and e['application-identifier']==expected_id and expected_id.split('.',1)[1]==bid, 'Bundle ID 或实际签名的 App ID 不匹配'
for key in ['com.apple.developer.healthkit','com.apple.developer.healthkit.background-delivery']:
    assert e.get(key) is True and allowed.get(key) is True, '实际签名或描述文件缺少 '+key
assert p['CreationDate']<=datetime.now(timezone.utc).replace(tzinfo=None)<p['ExpirationDate'], '描述文件不在有效期'
assert (t/'codesign0').read_bytes() in p['DeveloperCertificates'], '签名证书不在此描述文件内'
assert info.get('NSHealthShareUsageDescription'), '缺少健康读取用途说明'
if (t/'expected.plist').exists():
    expected=plistlib.loads((t/'expected.plist').read_bytes())
    assert expected['UUID']==p['UUID'], '安装包中的描述文件与提供的描述文件不同'
if sys.argv[3]:
    with ZipFile(sys.argv[3]) as original:
        path = next(n for n in original.namelist() if n.endswith('.app/Info.plist'))
        prefix = path[:-len('Info.plist')]
        source = plistlib.loads(original.read(path))
        for key in ('CFBundleVersion', 'UIDeviceFamily', 'MinimumOSVersion', 'DTSDKName',
                    'DTPlatformVersion', 'UILaunchScreen', 'UILaunchStoryboardName'):
            assert source.get(key) == info.get(key), f'签名后的 {key} 与原包不一致'
        if source.get('UILaunchStoryboardName'):
            compiled = launch_storyboard(app, info)
            storyboard = prefix + compiled.relative_to(app).as_posix() + '/'
            for member in original.namelist():
                if member.startswith(storyboard) and not member.endswith('/'):
                    assert (app / member[len(prefix):]).read_bytes() == original.read(member), '签名后的启动资源有变化'
print('已验证代码签名、签名证书、描述文件、Bundle ID 和两项 HealthKit 权限。')
PY
