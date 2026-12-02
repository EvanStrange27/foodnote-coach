"""在构建 Mac 打包。提供 --icloud 时，由该 Mac 单端交付。"""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import os
import plistlib
import shutil
import stat
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def digest(path):
    sha = sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def launch_storyboard(app, info):
    name = info.get("UILaunchStoryboardName")
    if name != "LaunchScreen":
        raise ValueError("启动界面名称与项目不符。")
    for parent in (app, app / "Base.lproj"):
        compiled = parent / (name + ".storyboardc")
        metadata = compiled / "Info.plist"
        if metadata.is_file():
            data = plistlib.loads(metadata.read_bytes())
            initial = data.get("UIStoryboardDesignatedEntryPointIdentifier")
            nib = data.get("UIViewControllerIdentifiersToNibNames", {}).get(initial)
            if nib and (compiled / (nib + ".nib")).exists():
                return compiled
    raise ValueError("安装包缺少可加载的启动界面。")


def publish(source, folder):
    folder = folder.expanduser().resolve(strict=True)
    size, checksum = source.stat().st_size, digest(source)
    for p in folder.iterdir():
        if p.is_file() and p.suffix.lower() == ".ipa" and p.stat().st_size == size and digest(p) == checksum:
            return p
    target = folder / source.name
    if target.exists():
        target = folder / f"{source.stem}-{checksum[:12]}.ipa"
    created = False
    try:
        with source.open("rb") as src, target.open("xb") as dst:
            created = True
            shutil.copyfileobj(src, dst)
        if target.stat().st_size != size or digest(target) != checksum:
            raise OSError("iCloud 文件校验失败。")
        return target
    except BaseException:
        if created:
            target.unlink(missing_ok=True)
        raise


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--icloud", type=Path)
    args = p.parse_args()
    root = Path(__file__).resolve().parents[1]
    build = root / "build"
    app = build / "Derived/Build/Products/Release-iphoneos/BodyCoach.app"
    info = plistlib.loads((app / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] and "$(" not in info["CFBundleIdentifier"]
    assert info["NSHealthShareUsageDescription"] and info["NSLocalNetworkUsageDescription"]
    assert info["NSPhotoLibraryAddUsageDescription"] and info["CFBundleDisplayName"] == "食记"
    launch_storyboard(app, info)
    assert (app / info["CFBundleExecutable"]).is_file() and (app / "Assets.car").is_file()
    assert (app / "MealRecognition.json").is_file()
    assert (app / "Metadata.appintents/extract.actionsdata").stat().st_size > 0
    assert not (app / "_CodeSignature").exists() and not (app / "embedded.mobileprovision").exists()
    target = build / f"FoodNote-{info['CFBundleShortVersionString']}-unsigned.ipa"
    with tempfile.NamedTemporaryFile(dir=build, delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        with ZipFile(staging, "w", ZIP_DEFLATED) as z:
            for file in sorted(app.rglob("*")):
                if file.is_file():
                    member = ZipInfo("Payload/BodyCoach.app/" + file.relative_to(app).as_posix())
                    member.create_system = 3
                    member.external_attr = (stat.S_IFREG | (file.stat().st_mode & 0o777)) << 16
                    member.compress_type = ZIP_DEFLATED
                    z.writestr(member, file.read_bytes())
        os.replace(staging, target)
    finally:
        staging.unlink(missing_ok=True)
    print(f"project={target}\nsize={target.stat().st_size}\nsha256={digest(target)}")
    if args.icloud:
        print(f"icloud={publish(target, args.icloud)}")


if __name__ == "__main__":
    main()
