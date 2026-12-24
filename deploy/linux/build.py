"""Build a versioned Watchtower archive from source and verified offline inputs."""

import argparse
import hashlib
import io
import json
import re
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "target/pack-linux"
DIST = ROOT / "dist"
LINUX = ROOT / "deploy/linux"
BUNDLE = "watchtower-linux-x86_64"
RUNTIME_SHA256 = "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad"


class BuildError(RuntimeError):
    """Raised when a source or offline build input is missing or invalid."""


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def requirements_by_name(requirements_file):
    """Return the pinned non-Windows dependencies as normalized name/version pairs."""
    expected = {}
    for raw_line in Path(requirements_file).read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        requirement, _, marker = line.partition(";")
        if "win32" in marker.lower():
            continue
        if "==" not in requirement:
            raise BuildError(f"Linux 离线依赖必须固定版本（使用 name==version）：{raw_line}")
        name, version = (part.strip() for part in requirement.split("==", 1))
        if not name or not version:
            raise BuildError(f"无法识别依赖版本：{raw_line}")
        normalized = re.sub(r"[-_.]+", "-", name).lower()
        if normalized in expected:
            raise BuildError(f"requirements.txt 中依赖重复：{name}")
        expected[normalized] = version
    return expected


def wheel_spec(filename):
    """Read the project and version fields from a PEP 427 wheel filename."""
    if not isinstance(filename, str) or "/" in filename or "\\" in filename:
        raise BuildError(f"wheel 文件名不能包含路径：{filename}")
    if not filename.endswith(".whl"):
        raise BuildError(f"不是 wheel 文件：{filename}")
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        raise BuildError(f"wheel 文件名格式无效：{filename}")
    return re.sub(r"[-_.]+", "-", parts[0]).lower(), parts[1]


def validate_wheel_set(wheel_names, requirements_file):
    expected = requirements_by_name(requirements_file)
    actual = {}
    for filename in wheel_names:
        name, version = wheel_spec(filename)
        if name in actual:
            raise BuildError(f"离线包中同一依赖存在多个 wheel：{filename}")
        actual[name] = version
    if actual != expected:
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        wrong = sorted(
            f"{name}（需要 {expected[name]}，包内为 {actual[name]}）"
            for name in set(expected) & set(actual)
            if expected[name] != actual[name]
        )
        details = []
        if missing:
            details.append("缺少 " + ", ".join(missing))
        if extra:
            details.append("多出 " + ", ".join(extra))
        if wrong:
            details.append("版本不匹配 " + ", ".join(wrong))
        raise BuildError("requirements.txt 与 Linux wheel 缓存不匹配：" + "; ".join(details))


def validate_cache(cache=CACHE, requirements_file=ROOT / "requirements.txt"):
    """Return (valid, reason); verify hashes, pinned requirements and wheel ZIPs."""
    cache = Path(cache)
    runtime = cache / "python.tar.gz"
    manifest_path = cache / "wheels.json"
    if not runtime.is_file() or not manifest_path.is_file():
        return False, "运行时或 wheels.json 不存在"
    try:
        if sha256_file(runtime) != RUNTIME_SHA256:
            return False, "Python 运行时校验值不匹配"
        wheels = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(wheels, dict) or not wheels:
            return False, "wheels.json 为空或格式无效"
        validate_wheel_set(wheels, requirements_file)
        wheel_dir = cache / "cp312"
        for filename, expected_sha in wheels.items():
            wheel = wheel_dir / filename
            if not wheel.is_file() or sha256_file(wheel) != expected_sha:
                return False, f"wheel 缺失或校验值不匹配：{filename}"
            with zipfile.ZipFile(wheel) as archive:
                if archive.testzip() is not None:
                    return False, f"wheel ZIP 文件损坏：{filename}"
    except (OSError, ValueError, TypeError, zipfile.BadZipFile, BuildError) as error:
        return False, str(error)
    return True, "离线运行时与 wheel 缓存有效"


def verified_bundle_payloads(bundle_path):
    """Verify the outer sidecar and every file in the release's SHA256SUMS."""
    bundle_path = Path(bundle_path)
    if not bundle_path.is_file():
        raise BuildError(f"找不到离线发布包：{bundle_path}")
    sidecar = bundle_path.with_name(bundle_path.name + ".sha256")
    if not sidecar.is_file():
        raise BuildError(f"缺少发布包校验文件：{sidecar}")
    sidecar_fields = sidecar.read_text(encoding="ascii").strip().split()
    if len(sidecar_fields) != 2 or Path(sidecar_fields[1].lstrip("*")).name != bundle_path.name:
        raise BuildError(f"发布包校验文件格式或文件名不匹配：{sidecar}")
    expected_outer = sidecar_fields[0].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_outer):
        raise BuildError(f"发布包校验文件中的 SHA-256 格式无效：{sidecar}")
    actual_outer = sha256_file(bundle_path)
    if actual_outer != expected_outer:
        raise BuildError(f"发布包 SHA-256 校验失败：{bundle_path}")

    prefix = BUNDLE + "/"
    with tarfile.open(bundle_path, "r:gz") as archive:
        members = {}
        for member in archive.getmembers():
            name = member.name
            pure = PurePosixPath(name)
            if pure.is_absolute() or ".." in pure.parts or "\\" in name:
                raise BuildError(f"发布包中包含不安全路径：{name}")
            if not name.startswith(prefix):
                raise BuildError(f"发布包目录结构不符合预期：{name}")
            if name in members:
                raise BuildError(f"发布包中存在重复路径：{name}")
            if not member.isfile():
                raise BuildError(f"发布包中存在非普通文件：{name}")
            members[name] = member

        sums_name = prefix + "SHA256SUMS"
        if sums_name not in members:
            raise BuildError("发布包中缺少 SHA256SUMS")
        sums_stream = archive.extractfile(members[sums_name])
        if sums_stream is None:
            raise BuildError("无法读取发布包 SHA256SUMS")
        manifest = {}
        for raw_line in sums_stream.read().decode("utf-8").splitlines():
            digest, separator, relative_name = raw_line.partition("  ")
            relative_path = PurePosixPath(relative_name)
            if (not separator or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or relative_path.is_absolute() or ".." in relative_path.parts
                    or not relative_name or "\\" in relative_name):
                raise BuildError(f"SHA256SUMS 中存在无效行：{raw_line}")
            if relative_name in manifest:
                raise BuildError(f"SHA256SUMS 中路径重复：{relative_name}")
            manifest[relative_name] = digest

        actual_names = {name[len(prefix):] for name in members if name != sums_name}
        if actual_names != set(manifest):
            raise BuildError("发布包内容与 SHA256SUMS 文件列表不一致")

        selected = {"python.tar.gz"}
        selected.update(name for name in manifest if name.startswith("wheels/") and name.endswith(".whl"))
        if not any(name.startswith("wheels/") for name in selected):
            raise BuildError("发布包中没有 Linux wheels")
        payloads = {}
        for relative_name, digest in manifest.items():
            member = members[prefix + relative_name]
            stream = archive.extractfile(member)
            if stream is None:
                raise BuildError(f"无法读取发布文件：{relative_name}")
            data = stream.read()
            if sha256_bytes(data) != digest:
                raise BuildError(f"发布包内文件 SHA-256 校验失败：{relative_name}")
            if relative_name in selected:
                payloads[relative_name] = data

    if "python.tar.gz" not in payloads:
        raise BuildError("发布包中缺少 python.tar.gz")
    if sha256_bytes(payloads["python.tar.gz"]) != RUNTIME_SHA256:
        raise BuildError("发布包中的 CPython 运行时不是当前受支持版本")
    validate_wheel_set(
        (PurePosixPath(name).name for name in payloads if name.startswith("wheels/")),
        ROOT / "requirements.txt",
    )
    return payloads


def restore_cache_from_bundle(bundle_path, cache=CACHE):
    """Recreate target/pack-linux's runtime and wheel inputs from a verified bundle."""
    payloads = verified_bundle_payloads(bundle_path)
    cache = Path(cache)
    wheel_dir = cache / "cp312"
    wheel_dir.mkdir(parents=True, exist_ok=True)
    (cache / "wheels").mkdir(parents=True, exist_ok=True)

    wheel_manifest = {}
    for relative_name, data in sorted(payloads.items()):
        if relative_name.startswith("wheels/") and relative_name.endswith(".whl"):
            filename = PurePosixPath(relative_name).name
            target = wheel_dir / filename
            temporary = target.with_name(target.name + ".tmp")
            temporary.write_bytes(data)
            temporary.replace(target)
            wheel_manifest[filename] = sha256_bytes(data)

    runtime = cache / "python.tar.gz"
    temporary_runtime = runtime.with_name(runtime.name + ".tmp")
    temporary_runtime.write_bytes(payloads["python.tar.gz"])
    temporary_runtime.replace(runtime)
    manifest_path = cache / "wheels.json"
    temporary_manifest = manifest_path.with_name(manifest_path.name + ".tmp")
    temporary_manifest.write_text(
        json.dumps(wheel_manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    temporary_manifest.replace(manifest_path)
    valid, reason = validate_cache(cache)
    if not valid:
        raise BuildError(f"从发布包恢复的离线缓存校验失败：{reason}")
    print(f"已从受校验的离线发布包恢复 Python 运行时和 {len(wheel_manifest)} 个 wheels：{bundle_path}")


def ensure_cache(args):
    valid, reason = validate_cache(CACHE)
    default_bundle = DIST / (BUNDLE + ".tar.gz")
    if args.from_bundle:
        restore_cache_from_bundle(args.from_bundle, CACHE)
        return
    if valid:
        print(reason)
        return
    if not args.no_from_bundle and default_bundle.is_file():
        print(f"离线缓存不可用（{reason}），尝试从现有发布包恢复。")
        restore_cache_from_bundle(default_bundle, CACHE)
        return
    raise BuildError(
        f"Linux 离线构建输入不可用：{reason}。将现有发布包放在 {default_bundle}，"
        "或用 --from-bundle <tar.gz> 指定带 .sha256 校验文件的发布包。"
    )


def source_files():
    """Build the runtime payload plus published manuals and setup sources."""
    files = {}

    def add(relative_name, path):
        path = Path(path)
        if not path.is_file():
            raise BuildError(f"构建所需文件不存在：{path}")
        files[relative_name] = path

    for name in (
        "entry.py", "setup_linux.py", "install.sh", "upgrade.sh",
        "watchalert.service.in", "nginx.conf.example", "init_mysql.sql", "README.md",
    ):
        add(name, LINUX / name)
    for name in (
        "requirements.txt", "README.md", "DEPLOYMENT.md", "testcases/health-check.yaml",
        "deploy/watchalert.service", "watchtower/defaults.json",
    ):
        add("app/" + name, ROOT / name)
    for pattern in (
        "watchtower/*.py", "watchtower/static/*.css", "watchtower/static/*.js",
        "watchtower/static/index.html", "tests/test_*.py", "scripts/*.py",
    ):
        for path in sorted(ROOT.glob(pattern)):
            add("app/" + path.relative_to(ROOT).as_posix(), path)

    # Keep new user manuals in the installed application's docs directory.
    docs = sorted((ROOT / "docs").glob("*.md")) if (ROOT / "docs").is_dir() else []
    for path in docs:
        add("app/docs/" + path.name, path)

    # Keep all auxiliary and platform-specific source under the same app/ tree so
    # paths retain their repository layout after installation.
    for name in (".gitignore", ".gitattributes", "start.ps1", "setup-httprunner.ps1"):
        path = ROOT / name
        if path.is_file():
            add("app/" + name, path)
    for path in sorted(LINUX.iterdir()):
        if path.is_file():
            add("app/deploy/linux/" + path.name, path)

    return files


def package_root_readme(data):
    """Adjust links for the copy of the installer guide at package root.

    The source guide lives under ``deploy/linux`` where ``../../docs`` and
    ``../../DEPLOYMENT.md`` resolve to the repository root.  The release
    archive also publishes that guide as its top-level ``README.md``; source
    files and manuals are kept below ``app/`` there, so rewrite only those two
    links for the packaged copy.  The copy under ``app/deploy/linux`` keeps the
    repository-relative links and remains valid after installation.
    """
    return (
        data.decode("utf-8")
        .replace("(../../docs/USER_GUIDE.md)", "(app/docs/USER_GUIDE.md)")
        .replace("(../../DEPLOYMENT.md)", "(app/DEPLOYMENT.md)")
        .replace("根目录 `DEPLOYMENT.md`", "应用目录中的 `DEPLOYMENT.md`")
        .encode("utf-8")
    )


def package_dist_readme(data):
    """Adjust the installer guide copy published next to the release files."""
    return (
        data.decode("utf-8")
        .replace("(../../docs/USER_GUIDE.md)", "(../docs/USER_GUIDE.md)")
        .replace("(../../DEPLOYMENT.md)", "(../DEPLOYMENT.md)")
        .encode("utf-8")
    )


def package_app_readme(data):
    """Keep release downloads usable from the installed copy of the main README."""
    return re.sub(
        r"\]\(dist/([^)]+)\)",
        r"](https://github.com/Ekko9/watchtower/blob/main/dist/\1)",
        data.decode("utf-8"),
    ).encode("utf-8")


def build_archive():
    cache = CACHE
    runtime = cache / "python.tar.gz"
    wheel_manifest = json.loads((cache / "wheels.json").read_text(encoding="utf-8"))
    files = source_files()

    defaults = json.loads(files["app/watchtower/defaults.json"].read_text(encoding="utf-8"))
    if any(channel.get("enabled") for channel in defaults["channel"]):
        raise BuildError("默认通知渠道必须保持禁用状态")

    validate_wheel_set(wheel_manifest, ROOT / "requirements.txt")
    for filename, expected_sha in wheel_manifest.items():
        wheel = cache / "cp312" / filename
        if sha256_file(wheel) != expected_sha:
            raise BuildError(f"wheel 校验值不匹配：{filename}")
        with zipfile.ZipFile(wheel) as archive:
            if archive.testzip() is not None:
                raise BuildError(f"wheel ZIP 文件损坏：{filename}")
        files["wheels/" + filename] = wheel
    files["python.tar.gz"] = runtime

    out = DIST / (BUNDLE + ".tar.gz")
    with tarfile.open(out, "w:gz", compresslevel=2) as archive:
        manifest = []

        def add(name, data):
            info = tarfile.TarInfo(BUNDLE + "/" + name)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            info.size = len(data)
            info.mtime = int((LINUX / "setup_linux.py").stat().st_mtime)
            archive.addfile(info, io.BytesIO(data))

        for name, path in sorted(files.items()):
            data = path.read_bytes()
            if name == "README.md":
                data = package_root_readme(data)
            elif name == "app/README.md":
                data = package_app_readme(data)
            if not name.endswith((".whl", ".tar.gz")):
                data = data.replace(b"\r\n", b"\n")
            manifest.append(sha256_bytes(data) + "  " + name + "\n")
            add(name, data)
        add("SHA256SUMS", "".join(manifest).encode("utf-8"))

    digest = sha256_file(out)
    (out.parent / (out.name + ".sha256")).write_text(
        digest + "  " + out.name + "\n", encoding="ascii", newline="\n"
    )
    print(out, out.stat().st_size, digest)

    header = (LINUX / "self-extract.sh.in").read_text(encoding="utf-8").replace("\r\n", "\n")
    if not header.endswith("\n") or header.count("@@PAYLOAD_LINE@@") != 1 or header.count("@@DIGEST@@") != 1:
        raise BuildError("self-extract.sh.in 中的占位符格式无效")
    header = header.replace("@@DIGEST@@", digest).replace("@@PAYLOAD_LINE@@", str(header.count("\n") + 1))
    single = DIST / (BUNDLE + ".run")
    with single.open("wb") as run:
        run.write(header.encode("utf-8"))
        with out.open("rb") as source:
            shutil.copyfileobj(source, run)
    single_digest = sha256_file(single)
    single.with_suffix(".run.sha256").write_text(
        single_digest + "  " + single.name + "\n", encoding="ascii", newline="\n"
    )
    for name in ("README.md", "init_mysql.sql"):
        source = (LINUX / name).read_bytes()
        if name == "README.md":
            source = package_dist_readme(source).replace(b"\r\n", b"\n")
        (DIST / name).write_bytes(source)
    print(single, single.stat().st_size, single_digest)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="从当前项目源码生成 Linux x86_64 离线发布包。",
        epilog=(
            "默认先复用 target/pack-linux 中经过校验的缓存；缓存缺失或损坏时，"
            "自动从 dist/watchtower-linux-x86_64.tar.gz 和同名 .sha256 恢复。"
        ),
    )
    parser.add_argument(
        "--from-bundle", nargs="?", const=str(DIST / (BUNDLE + ".tar.gz")),
        metavar="PATH", help="强制从已有 tar.gz 恢复运行时和 wheels；默认使用 dist 中现有包",
    )
    parser.add_argument(
        "--no-from-bundle", action="store_true",
        help="不自动复用 dist 发布包（仅当 target/pack-linux 缓存已准备好时使用）",
    )
    args = parser.parse_args(argv)
    if args.from_bundle and args.no_from_bundle:
        parser.error("--from-bundle 与 --no-from-bundle 不能同时使用")
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        ensure_cache(args)
        build_archive()
    except (BuildError, OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as error:
        print(f"构建失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
