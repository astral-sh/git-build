#!/usr/bin/env python3.15
"""Builds the archives and wheels on a Linux x86-64 host without Docker.

Downloads the files pinned in the Dockerfile into a build directory and runs the same build
scripts there. The build tools that the Dockerfile installs from Ubuntu (binutils, bzip2, cmake,
gettext, libc6-dev, make, ninja-build, xz-utils, zstd) need to be installed on the host.
"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent.parent
SRC = ROOT.joinpath("src")
# From the Ubuntu packages that the Dockerfile installs, and cmp from the base image.
HOST_TOOLS = (
    "bzip2",
    "cmake",
    "cmp",
    "make",
    "msgfmt",
    "ninja",
    "readelf",
    "tar",
    "xz",
    "zstd",
)
# The source archives of each platform, by their name in the Dockerfile.
SOURCES = {
    "linux": (
        "git.tar.xz",
        "pcre2.tar.bz2",
        "zlib.tar.xz",
        "expat.tar.xz",
        "curl.tar.xz",
        "mbedtls.tar.bz2",
        "nghttp2.tar.xz",
    ),
    "macos": ("git.tar.xz", "pcre2.tar.bz2"),
    "windows": (
        "git.tar.xz",
        "pcre2.tar.bz2",
        "zlib.tar.xz",
        "expat.tar.xz",
        "curl.tar.xz",
        "libiconv.tar.gz",
    ),
}
# The Rust standard library of each cross-compiled target. The host's comes with the compiler.
RUST_STD = {
    "linux-arm64": "aarch64-unknown-linux-gnu",
    "macos-amd64": "x86_64-apple-darwin",
    "macos-arm64": "aarch64-apple-darwin",
    "windows-amd64": "x86_64-pc-windows-gnullvm",
    "windows-arm64": "aarch64-pc-windows-gnullvm",
}
TARGETS = ("linux-amd64", *RUST_STD)
TOOLCHAIN = ("zig.tar.xz", "python.tar.gz", "rust.tar.xz", "sdk.tar.xz")


def read_dockerfile() -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Reads the pinned versions, and the URL and checksum of each download by its file name."""
    text = ROOT.joinpath("Dockerfile").read_text(encoding="utf-8")
    pins = dict(re.findall(r"^ARG (\w+)=(.*)$", text, re.MULTILINE))

    def expand(match: re.Match[str]) -> str:
        value = pins[match[1]]
        # The Dockerfile only uses this substitution, for Expat's release tag.
        if match[2]:
            value = value.replace(".", "_")
        return value

    downloads = {}
    for checksum, url, destination in re.findall(
        r"^ADD --checksum=sha256:\$\{(\w+)\} \\\n\s+(\S+) (\S+)$", text, re.MULTILINE
    ):
        url = re.sub(r"\$\{(\w+)(//\./_)?\}", expand, url)
        name = Path(destination).name
        if name == "rust-std.tar.xz":
            # Each target has its own standard library under the same name.
            name = url.rsplit("/", 1)[1]
        downloads[name] = (url, pins[checksum])
    return pins, downloads


def bundled_sources(downloads: dict[str, tuple[str, str]]) -> dict[str, Path]:
    """Check the source archive against the same pins as the Docker build."""
    names = {name for sources in SOURCES.values() for name in sources}
    names.add("rust-src.tar.xz")
    files = {}
    for name in sorted(names):
        path = ROOT.joinpath("sources", name)
        with path.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        expected = downloads[name][1]
        if digest != expected:
            raise ValueError(f"{path} has the checksum {digest}, not {expected}")
        files[name] = path
    return files


def fetch(url: str, sha256: str, cache: Path) -> Path:
    """Downloads the file unless it is cached. Verifies the checksum in both cases."""
    path = cache.joinpath(f"{sha256[:16]}-{url.rsplit('/', 1)[1]}")
    partial = path.with_name(f"{path.name}.part")
    digest = hashlib.sha256()
    if path.is_file():
        with path.open("rb") as file:
            while chunk := file.read(1 << 20):
                digest.update(chunk)
    else:
        print(f"Downloading {url}", file=sys.stderr)
        with urllib.request.urlopen(url) as response, partial.open("wb") as file:
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                file.write(chunk)
    if digest.hexdigest() != sha256:
        raise ValueError(f"{url} has the checksum {digest.hexdigest()}, not {sha256}")
    if not path.is_file():
        partial.rename(path)
    return path


def target_inputs(target: str, rust_version: str) -> dict[str, str]:
    """Maps each file that build-cross.py reads for the target to its download."""
    platform = target.split("-")[0]
    inputs = {name: name for name in SOURCES[platform]}
    if target in RUST_STD:
        inputs["rust-std.tar.xz"] = f"rust-std-{rust_version}-{RUST_STD[target]}.tar.xz"
    return inputs


def recreate(directory: Path) -> None:
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("targets", nargs="*", choices=TARGETS, default=TARGETS)
    parser.add_argument("--output-dir", type=Path, default=ROOT.joinpath("dist"))
    parser.add_argument(
        "--build-dir",
        type=Path,
        default=ROOT.joinpath("build"),
        help="Holds the downloads, the toolchain and the build trees",
    )
    parser.add_argument(
        "--check-sources",
        action="store_true",
        help="Verify the bundled sources and exit",
    )
    args = parser.parse_args()
    pins, downloads = read_dockerfile()
    files = {}
    if args.check_sources or ROOT.joinpath("sources").is_dir():
        files = bundled_sources(downloads)
    if args.check_sources:
        return

    missing = [tool for tool in HOST_TOOLS if shutil.which(tool) is None]
    if missing:
        parser.error(f"Missing build tools: {', '.join(missing)}")

    root = args.build_dir.resolve()
    output_dir = args.output_dir.resolve()
    cache = root.joinpath("downloads")
    cache.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Fetch everything before building, so that a broken download fails early.
    names = list(TOOLCHAIN)
    for target in args.targets:
        names += target_inputs(target, pins["RUST_VERSION"]).values()
    for name in names:
        if name not in files:
            files[name] = fetch(*downloads[name], cache)

    toolchain = root.joinpath("toolchain")
    python = toolchain.joinpath("python", "bin", "python3")
    env = {
        "PATH": f"{python.parent}:{toolchain.joinpath('rust', 'bin')}:{os.environ['PATH']}",
        # Keep the compiler caches and the user's Cargo configuration out of the build.
        "HOME": str(root.joinpath("home")),
        # Fix locale and timezone for generated files. Fail promptly on missing Cargo inputs.
        "LC_ALL": "C",
        "TZ": "UTC",
        "CARGO_NET_OFFLINE": "true",
        "SOURCE_PATH": str(root.joinpath("git")),
        "GIT_VERSION": pins["GIT_VERSION"],
        "MACOS_SDK_DARWIN_RELEASE": pins["MACOS_SDK_DARWIN_RELEASE"],
    }
    if jobs := os.environ.get("BUILD_JOBS"):
        env["BUILD_JOBS"] = jobs

    def run(*command: str | Path) -> None:
        # Docker builds with this umask, which ends up in the file modes of the archives.
        subprocess.run(command, check=True, env=env, umask=0o022)

    def unpack(name: str, destination: Path) -> None:
        recreate(destination)
        run("tar", "-xf", files[name], "--strip-components=1", "-C", destination)

    # Reinstall the toolchain when one of its pins changes.
    toolchain_pins = "".join(f"{downloads[name][1]}  {name}\n" for name in TOOLCHAIN)
    installed = toolchain.joinpath("pins.sha256")
    if not installed.is_file() or installed.read_text() != toolchain_pins:
        recreate(toolchain)
        unpack("zig.tar.xz", toolchain.joinpath("zig"))
        unpack("python.tar.gz", toolchain.joinpath("python"))
        unpack("sdk.tar.xz", toolchain.joinpath("macos-sdk"))
        installer = root.joinpath("work", "rust")
        unpack("rust.tar.xz", installer)
        # Install only rustc, Cargo, and the host standard library.
        # Use --disable-ldconfig to skip refreshing the system loader cache.
        run(
            installer.joinpath("install.sh"),
            f"--prefix={toolchain.joinpath('rust')}",
            "--disable-ldconfig",
            "--components=rustc,rust-std-x86_64-unknown-linux-gnu,cargo",
        )
        installed.write_text(toolchain_pins)

    archives = []
    for target in args.targets:
        print(f"Building {target}", file=sys.stderr)
        # Start each target without the previous target's build trees and libraries.
        for directory in (
            "git",
            "home",
            "inputs",
            "out",
            "stage",
            "target-libs",
            "work",
        ):
            recreate(root.joinpath(directory))
        inputs = target_inputs(target, pins["RUST_VERSION"])
        for name, download in inputs.items():
            root.joinpath("inputs", name).symlink_to(files[download])
        run(python, SRC.joinpath("build-cross.py"), "--build-dir", root, target)
        (archive,) = root.joinpath("out").iterdir()
        archives.append(output_dir.joinpath(archive.name))
        shutil.copyfile(archive, archives[-1])

    run(
        python,
        SRC.joinpath("build-wheels.py"),
        "--require-readelf",
        "--output-dir",
        output_dir,
        *archives,
    )


if __name__ == "__main__":
    main()
