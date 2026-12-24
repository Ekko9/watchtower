"""Build or import a linux/amd64 Docker archive, then write an offline Compose kit."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DIST = ROOT / "dist"
COMPOSE = ROOT / "docker-compose.yaml"
TAG = re.search(r"(?m)^    image: (watchtower-monitor:[\w.-]+)$", COMPOSE.read_text(encoding="utf-8"))[1]
STEM = TAG.replace(":", "-") + "-linux-amd64"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(path):
    subprocess.run(["docker", "build", "--platform=linux/amd64", "--network=none",
                    "-t", TAG, "."], cwd=ROOT, check=True)
    # docker save keeps the image metadata and layers required by docker load.
    with tempfile.TemporaryDirectory(dir=DIST) as tmp:
        raw = Path(tmp) / "image.tar"
        subprocess.run(["docker", "save", "-o", str(raw), TAG], check=True)
        with raw.open("rb") as src, gzip.open(path, "wb", compresslevel=2) as out:
            shutil.copyfileobj(src, out)


def image_id(path):
    with tarfile.open(path, "r:gz") as archive:
        entries = json.load(archive.extractfile("manifest.json"))
        entries = [e for e in entries if TAG in (e.get("RepoTags") or [])]
        if len(entries) != 1:
            raise ValueError("镜像标签不匹配，要求 " + TAG)
        entry = entries[0]
        raw = archive.extractfile(entry["Config"]).read()
        config = json.loads(raw)
        actual_id = hashlib.sha256(raw).hexdigest()
        if Path(entry["Config"]).stem != actual_id:
            raise ValueError("镜像配置校验失败")
        if (config["os"], config["architecture"]) != ("linux", "amd64"):
            raise ValueError("需要 linux/amd64 镜像")
        layers = entry["Layers"]
        refs = config["rootfs"]["diff_ids"]
        if not layers or len(layers) != len(refs):
            raise ValueError("镜像层清单不完整")
        for layer, expected in zip(layers, refs):
            with archive.extractfile(layer) as src:
                if src.peek(2)[:2] == b"\x1f\x8b":
                    src = gzip.GzipFile(fileobj=src)
                if "sha256:" + hashlib.file_digest(src, "sha256").hexdigest() != expected:
                    raise ValueError("镜像层校验失败 " + layer)
        return "sha256:" + actual_id


def package(source):
    DIST.mkdir(exist_ok=True)
    out = DIST / "docker"
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DIST) as tmp:
        stage = Path(tmp)
        image = stage / (STEM + ".tar.gz")
        if source:
            shutil.copyfile(source, image)
        else:
            build(image)
        identifier = image_id(image)
        installer = (HERE / "install.sh").read_text(encoding="utf-8")
        for key, value in (("@@ARCHIVE@@", image.name), ("@@SHA256@@", digest(image)),
                           ("@@IMAGE_ID@@", identifier)):
            if installer.count(key) != 1:
                raise ValueError("安装脚本模板缺少占位符 " + key)
            installer = installer.replace(key, value)
        (stage / "install.sh").write_text(installer, encoding="utf-8", newline="\n")
        (stage / "install.sh").chmod(0o755)
        (stage / COMPOSE.name).write_bytes(COMPOSE.read_bytes().replace(b"\r\n", b"\n"))
        sql = (ROOT / "deploy/linux/init_mysql.sql").read_text(encoding="utf-8")
        sql = sql.replace("安装向导中的数据库名", ".env 中的 DB_NAME")
        (stage / "init_mysql.sql").write_text(sql, encoding="utf-8", newline="\n")
        (stage / ".env").write_bytes((HERE / ".env.example").read_bytes().replace(b"\r\n", b"\n"))
        (stage / ".env").chmod(0o600)
        expected = {p.name for p in stage.iterdir()}
        extras = {p.name for p in out.iterdir()} - expected
        if extras:
            raise ValueError("请将原部署文件移出 dist/docker 后再打包，以免混入其他文件")
        if (out / ".env").exists() and (out / ".env").read_bytes() != (stage / ".env").read_bytes():
            raise ValueError("dist/docker/.env 已修改，请先保存到安全位置并移出发布目录")
        for path in stage.iterdir():
            path.replace(out / path.name)
        print(TAG, identifier, out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-archive", type=Path, help="Use an existing gzip-compressed docker save archive")
    package(parser.parse_args().image_archive)
