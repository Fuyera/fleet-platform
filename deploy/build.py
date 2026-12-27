"""从明确列出的运行文件生成客户演示包。只打包，不发布。"""

import argparse
import gzip
import io
import subprocess
import tarfile
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAYERS = ("roads", "water", "green", "buildings", "places")
RUNTIME = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "pyproject.toml",
    "uv.lock",
    "viot/*.py",
    "demo/__init__.py",
    "demo/run.py",
    "demo/world.py",
    "demo/routes.py",
    "web/style.css",
    "web/js/*.js",
    "web/fonts/*.woff2",
    "web/fonts/LICENSE",
    "web/vendor/maplibre-*",
)

ENGLISH = (
    "start_english.py",
    "README.en.md",
    "deploy/Dockerfile",
    "demo/graph-sg.json",
    "web/en.html",
    *(f"web/city/sg-{name}.json" for name in LAYERS),
)

HOSTED = (
    "web/index.html",
    "deploy/Dockerfile",
    "deploy/Dockerfile.dockerignore",
)

# Optional operator files are kept outside the public checkout. The shared
# image never includes legacy host scripts or reverse proxy configuration.
LEGACY_EN = (
    "deploy/start-en.sh",
    "deploy/fleet-en.nginx.conf",
    "deploy/fleet-en-redirect.nginx.conf",
    "deploy/fleet-en-renew.sh",
)
LEGACY_ZH = (
    "deploy/compose.yaml",
    "deploy/fleet.nginx.conf",
    "deploy/fleet-renew.sh",
    "deploy/README.md",
    "deploy/vehicle-iot-demo.service",
    "deploy/nginx.conf",
)

UNIFIED = (
    "web/index.html",
    "web/en.html",
    "deploy/unified.Dockerfile",
    "deploy/runtime.py",
    "deploy/hk.conf.example",
    "deploy/sg.conf.example",
    "deploy/launch.sh",
)


def build(english=False, *, unified=False):
    if english and unified:
        raise ValueError("Choose one release target")
    files = []
    patterns = RUNTIME + (UNIFIED if unified else ENGLISH if english else HOSTED)
    if not unified:
        legacy = LEGACY_EN if english else LEGACY_ZH
        if (ROOT / legacy[0]).is_file():
            patterns += legacy
    for pattern in patterns:
        matches = sorted(ROOT.glob(pattern))
        if not matches:
            raise FileNotFoundError(pattern)
        for path in matches:
            if not path.is_file() or path.resolve() != path:
                raise ValueError(f"不打包链接或特殊文件 {path}")
            files.append(path)
    dest = ROOT / "dist"
    dest.mkdir(exist_ok=True)
    stem = "vehicle-iot-shared" if unified else "vehicle-iot-demo-en" if english else "vehicle-iot-demo"
    package = dest / f"{stem}.tar.gz"
    requirements = subprocess.check_output(
        ["uv", "export", "--locked", "--no-dev", "--no-emit-project", "--format", "requirements-txt"],
        cwd=ROOT,
    )
    contents = {"deploy/requirements.txt": requirements}
    for path in files:
        name = path.relative_to(ROOT).as_posix()
        if name.endswith(".conf.example"):
            name = name.removesuffix(".example")
            override = ROOT / name
            if override.is_symlink():
                raise ValueError(f"不打包链接 {name}")
            if override.exists():
                if not override.is_file():
                    raise ValueError(f"站点配置必须是普通文件 {name}")
                path = override
        contents[name] = path.read_bytes()
    # A release ID is derived from both profiles and the complete, locked runtime.
    if unified:
        digest = sha256()
        for name, data in sorted(contents.items()):
            digest.update(name.encode() + b"\0" + sha256(data).digest())
        release = f"r-{digest.hexdigest()[:16]}"
        contents["RELEASE"] = (release + "\n").encode()
        print(f"Shared release {release}")
    with (
        package.open("wb") as out,
        gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as archive,
    ):
        for name, data in sorted(contents.items()):
            info = tarfile.TarInfo(name)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    checksum = sha256(package.read_bytes()).hexdigest()
    package.with_suffix(".gz.sha256").write_text(f"{checksum}  {package.name}\n")
    print(f"{len(contents)} 个文件，{package.stat().st_size} 字节，SHA-256 {checksum}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--english", action="store_true", help="打包新加坡英文离线演示")
    target.add_argument("--unified", action="store_true", help="打包两站共用镜像的构建文件和两份站点配置")
    args = parser.parse_args()
    build(english=args.english, unified=args.unified)
