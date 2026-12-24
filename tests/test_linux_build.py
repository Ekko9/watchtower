"""Unit tests for the offline Linux release builder.

These tests deliberately use tiny temporary archives and never read or write the
large release artifacts in ``dist`` or the build cache in ``target``.
"""

import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch


BUILD_PATH = Path(__file__).resolve().parents[1] / "deploy/linux/build.py"
SPEC = importlib.util.spec_from_file_location("watchtower_linux_build", BUILD_PATH)
BUILD = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(BUILD)


def write_requirements(directory, *lines):
    path = Path(directory) / "requirements.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def wheel_bytes(package="demo", version="1.0"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(f"{package}/__init__.py", b"__version__ = '1.0'\n")
    return stream.getvalue()


def write_bundle(path, *, runtime=b"runtime", wheels=None, unsafe_name=None):
    """Create a small, fully manifested bundle for verification tests."""
    wheels = wheels or {"demo-1.0-py3-none-any.whl": wheel_bytes()}
    payloads = {"python.tar.gz": runtime}
    payloads.update({f"wheels/{name}": data for name, data in wheels.items()})
    if unsafe_name is not None:
        payloads[unsafe_name] = b"x"
    manifest = "".join(
        hashlib.sha256(data).hexdigest() + "  " + name + "\n"
        for name, data in payloads.items()
    ).encode("utf-8")
    with tarfile.open(path, "w:gz") as archive:
        for name, data in payloads.items():
            info = tarfile.TarInfo(BUILD.BUNDLE + "/" + name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        info = tarfile.TarInfo(BUILD.BUNDLE + "/SHA256SUMS")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
    digest = BUILD.sha256_file(path)
    path.with_name(path.name + ".sha256").write_text(
        digest + "  " + path.name + "\n", encoding="ascii"
    )


class LinuxBuildTests(unittest.TestCase):
    def test_requirements_detect_missing_extra_and_duplicate_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            requirements = write_requirements(tmp, "demo==1.0", "other-lib==2.0")
            with self.assertRaises(BUILD.BuildError):
                BUILD.validate_wheel_set(["demo-1.0-py3-none-any.whl"], requirements)
            with self.assertRaises(BUILD.BuildError):
                BUILD.validate_wheel_set([
                    "demo-1.0-py3-none-any.whl",
                    "other-lib-2.0-py3-none-any.whl",
                    "extra-1.0-py3-none-any.whl",
                ], requirements)
            duplicate = write_requirements(tmp, "demo==1.0", "Demo==2.0")
            with self.assertRaises(BUILD.BuildError):
                BUILD.requirements_by_name(duplicate)

    def test_requirements_reject_unpinned_linux_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            requirements = write_requirements(tmp, "demo>=1.0")
            with self.assertRaises(BUILD.BuildError):
                BUILD.requirements_by_name(requirements)

    def test_bundle_sidecar_hash_is_required_and_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "release.tar.gz"
            bundle.write_bytes(b"not-a-tar")
            with self.assertRaisesRegex(BUILD.BuildError, "缺少发布包校验文件"):
                BUILD.verified_bundle_payloads(bundle)
            bundle.with_name(bundle.name + ".sha256").write_text(
                "0" * 64 + "  " + bundle.name + "\n", encoding="ascii"
            )
            with self.assertRaisesRegex(BUILD.BuildError, "SHA-256 校验失败"):
                BUILD.verified_bundle_payloads(bundle)

    def test_bundle_rejects_parent_path_before_extracting(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "release.tar.gz"
            with tarfile.open(bundle, "w:gz") as archive:
                info = tarfile.TarInfo(BUILD.BUNDLE + "/../escape")
                info.size = 1
                archive.addfile(info, io.BytesIO(b"x"))
            bundle.with_name(bundle.name + ".sha256").write_text(
                BUILD.sha256_file(bundle) + "  " + bundle.name + "\n", encoding="ascii"
            )
            with self.assertRaisesRegex(BUILD.BuildError, "不安全路径"):
                BUILD.verified_bundle_payloads(bundle)

    def test_missing_cache_automatically_uses_default_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache"
            dist = Path(tmp) / "dist"
            dist.mkdir()
            bundle = dist / (BUILD.BUNDLE + ".tar.gz")
            bundle.write_bytes(b"placeholder")
            args = type("Args", (), {"from_bundle": None, "no_from_bundle": False})()
            with patch.object(BUILD, "CACHE", cache), \
                    patch.object(BUILD, "DIST", dist), \
                    patch.object(BUILD, "validate_cache", return_value=(False, "缓存不存在")) as check, \
                    patch.object(BUILD, "restore_cache_from_bundle") as restore:
                BUILD.ensure_cache(args)
            check.assert_called_once_with(cache)
            restore.assert_called_once_with(bundle, cache)

    def test_source_package_contains_all_maintainer_and_manual_files_under_app(self):
        files = BUILD.source_files()
        expected = {
            "app/README.md", "app/DEPLOYMENT.md", "app/docs/USER_GUIDE.md",
            "app/.gitignore", "app/.gitattributes", "app/start.ps1",
            "app/setup-httprunner.ps1", "app/deploy/linux/build.py",
            "app/deploy/linux/install.sh", "app/deploy/linux/README.md",
        }
        self.assertTrue(expected <= set(files), sorted(expected - set(files)))
        self.assertFalse(any(name.startswith("source/") for name in files))

    def test_package_root_readme_links_to_packaged_manuals(self):
        source = (
            "查看[平台使用手册](../../docs/USER_GUIDE.md)和"
            "[部署环境说明](../../DEPLOYMENT.md)，升级前先查看根目录 `DEPLOYMENT.md`。"
        ).encode("utf-8")
        packaged = BUILD.package_root_readme(source).decode("utf-8")
        self.assertIn("(app/docs/USER_GUIDE.md)", packaged)
        self.assertIn("(app/DEPLOYMENT.md)", packaged)
        self.assertIn("应用目录中的 `DEPLOYMENT.md`", packaged)
        self.assertNotIn("(../../docs/USER_GUIDE.md)", packaged)
        self.assertNotIn("(../../DEPLOYMENT.md)", packaged)

    def test_dist_readme_links_resolve_from_dist_directory(self):
        source = (
            "[平台使用手册](../../docs/USER_GUIDE.md)和"
            "[部署环境说明](../../DEPLOYMENT.md)"
        ).encode("utf-8")
        packaged = BUILD.package_dist_readme(source).decode("utf-8")
        self.assertIn("(../docs/USER_GUIDE.md)", packaged)
        self.assertIn("(../DEPLOYMENT.md)", packaged)
        self.assertTrue((BUILD.DIST / "../docs/USER_GUIDE.md").resolve().is_file())
        self.assertTrue((BUILD.DIST / "../DEPLOYMENT.md").resolve().is_file())

    def test_installed_readme_download_links_do_not_point_to_missing_app_dist(self):
        readme = (BUILD.ROOT / "README.md").read_bytes()
        packaged = BUILD.package_app_readme(readme).decode("utf-8")
        self.assertNotRegex(packaged, r"\]\(dist/")
        self.assertGreaterEqual(packaged.count("https://github.com/Ekko9/watchtower/blob/main/dist/"), 5)

    def test_bundle_manifest_helper_has_expected_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            requirements = write_requirements(root, "demo==1.0")
            runtime = b"runtime"
            wheels = {"demo-1.0-py3-none-any.whl": wheel_bytes()}
            bundle = root / "release.tar.gz"
            write_bundle(bundle, runtime=runtime, wheels=wheels)
            with patch.object(BUILD, "ROOT", root), \
                    patch.object(BUILD, "RUNTIME_SHA256", hashlib.sha256(runtime).hexdigest()):
                payloads = BUILD.verified_bundle_payloads(bundle)
            self.assertEqual(payloads["python.tar.gz"], runtime)
            self.assertEqual(payloads["wheels/demo-1.0-py3-none-any.whl"], wheels["demo-1.0-py3-none-any.whl"])


if __name__ == "__main__":
    unittest.main()
