"""在个人构建 Mac 的临时钥匙串中签名，验证后按需交付至 iCloud。"""

from argparse import ArgumentParser
from datetime import datetime, timezone
import getpass
from hashlib import sha1
import os
from pathlib import Path
import plistlib
import secrets
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from package_ios import digest, publish


def archive_member(z, suffix):
    matches = [m for m in z.infolist() if m.filename.lower().endswith(suffix)
               and not m.filename.startswith("__MACOSX/") and not Path(m.filename).name.startswith("._")]
    if len(matches) != 1:
        raise ValueError(f"证书包需含一份 {suffix} 文件。")
    return z.read(matches[0])


def user_keychains():
    return shlex.split(subprocess.check_output(["security", "list-keychains", "-d", "user"], text=True))


def sign(ipa, bundle, password, destination):
    scripts = Path(__file__).resolve().parent
    with TemporaryDirectory(prefix="bodycoach-sign-") as temp:
        work = Path(temp)
        profile, identity, kc = (work / f for f in ("profile.mobileprovision", "identity.p12", "signing.keychain-db"))
        with ZipFile(bundle) as z:
            profile.write_bytes(archive_member(z, ".mobileprovision"))
            identity.write_bytes(archive_member(z, ".p12"))
        p = plistlib.loads(subprocess.check_output(["security", "cms", "-D", "-i", profile]))
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if not p["CreationDate"] <= now < p["ExpirationDate"]:
            raise ValueError("描述文件不在有效期。")
        subprocess.run(["ditto", "-x", "-k", ipa, work], check=True)
        apps = list((work / "Payload").glob("*.app"))
        if len(apps) != 1:
            raise ValueError("需要一份主 App。")
        app = apps[0]
        info = plistlib.loads((app / "Info.plist").read_bytes())
        allowed = p["Entitlements"]
        bid = info["CFBundleIdentifier"]
        appid = allowed["application-identifier"]
        if appid.split(".", 1)[1] != bid:
            raise ValueError("描述文件与 App 的明确 Bundle ID 不符。")
        needed = ("com.apple.developer.healthkit", "com.apple.developer.healthkit.background-delivery")
        if any(allowed.get(key) is not True for key in needed):
            raise ValueError("描述文件缺少所需的 HealthKit 权限。")
        ent = {key: True for key in needed}
        ent["application-identifier"] = appid
        ent["com.apple.developer.team-identifier"] = allowed["com.apple.developer.team-identifier"]
        ent["get-task-allow"] = allowed.get("get-task-allow", False)
        groups = allowed.get("keychain-access-groups", [])
        if appid in groups or appid.split(".", 1)[0] + ".*" in groups or "*" in groups:
            ent["keychain-access-groups"] = [appid]
        (work / "entitlements.plist").write_bytes(plistlib.dumps(ent))
        shutil.copyfile(profile, app / "embedded.mobileprovision")
        unlock = secrets.token_urlsafe(36)
        try:
            subprocess.run(["security", "create-keychain", "-p", unlock, kc], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["security", "unlock-keychain", "-p", unlock, kc], check=True)
            listed_paths = user_keychains()
            if kc.resolve() not in [Path(s).resolve() for s in listed_paths]:
                subprocess.run(["security", "list-keychains", "-d", "user", "-s", kc, *listed_paths], check=True)
            subprocess.run(["xcrun", "swiftc", "-suppress-warnings", scripts / "import-signing-identity.swift",
                            "-o", work / "import-identity"], check=True)
            subprocess.run([work / "import-identity", kc, identity], input=password, check=True)
            identity.unlink()
            subprocess.run(["security", "set-key-partition-list", "-S", "apple-tool:,apple:", "-s", "-k", unlock, kc],
                           check=True, stdout=subprocess.DEVNULL)
            listed = subprocess.check_output(["security", "find-identity", "-v", "-p", "codesigning", kc], text=True)
            matches = [sha1(c).hexdigest().upper() for c in p["DeveloperCertificates"]
                       if sha1(c).hexdigest().upper() in listed]
            if len(matches) != 1:
                raise ValueError("临时钥匙串中没有唯一的匹配签名身份，请核对证书及其 Apple 中间证书。")
            subprocess.run(["codesign", "--force", "--sign", matches[0], "--keychain", kc, "--timestamp=none",
                            "--generate-entitlement-der", "--entitlements", work / "entitlements.plist", app], check=True)
        finally:
            if kc.exists():
                current = user_keychains()
                kept = [s for s in current if Path(s).resolve() != kc.resolve()]
                if kept != current:
                    subprocess.run(["security", "list-keychains", "-d", "user", "-s", *kept], check=False)
                subprocess.run(["security", "delete-keychain", kc], stdout=subprocess.DEVNULL, check=False)
        staged = work / "verified.ipa"
        with ZipFile(staged, "w", compression=ZIP_DEFLATED) as z:
            for f in sorted(app.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(work))
        subprocess.run(["bash", scripts / "verify-signed.sh", staged, profile, ipa.resolve()], check=True)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(staged, destination)
        return destination


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("ipa", type=Path)
    p.add_argument("certificate_zip", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--password-stdin", action="store_true")
    p.add_argument("--icloud", type=Path)
    args = p.parse_args()
    if args.output.resolve() == args.ipa.resolve():
        raise SystemExit("请为签名包指定独立的输出路径。")
    os.umask(0o077)
    password = sys.stdin.buffer.readline().rstrip(b"\r\n") if args.password_stdin else getpass.getpass("证书密码：").encode()
    result = sign(args.ipa, args.certificate_zip, password, args.output)
    print(f"size={result.stat().st_size}\nsha256={digest(result)}")
    if args.icloud:
        print("icloud=" + str(publish(result, args.icloud)))


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"{Path(exc.cmd[0]).name} 执行失败，退出码 {exc.returncode}。") from None
