#!/usr/bin/env python3.15
import argparse
import re
import shutil
import sys
import tarfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from build_config import LICENSE_DIR, MACOS_DEPLOYMENT_TARGET
from git_wheel import metadata, write_wheel
from linux_abi import ELF_MAGIC, GLIBC_VERSION, check_linux_elf

MANYLINUX = f"manylinux_{GLIBC_VERSION.replace('.', '_')}"
MACOSX = f"macosx_{MACOS_DEPLOYMENT_TARGET.replace('.', '_')}"
PLATFORMS = {
    "linux-amd64": f"{MANYLINUX}_x86_64",
    "linux-arm64": f"{MANYLINUX}_aarch64",
    "macos-amd64": f"{MACOSX}_x86_64",
    "macos-arm64": f"{MACOSX}_arm64",
    "windows-amd64": "win_amd64",
    "windows-arm64": "win_arm64",
}
# Where the Docker build and build-local.py put the archives.
DIST = Path(__file__).parent.parent.joinpath("dist")


def build_wheel(archive: Path, output: Path, require_readelf: bool = False) -> None:
    match = re.fullmatch(
        r"git-(\d+\.\d+\.\d+)-([a-z]+-(?:amd64|arm64))\.tar\.zst", archive.name
    )
    if match is None or (target := match[2]) not in PLATFORMS:
        raise ValueError(f"Unsupported Git archive name: {archive.name}")
    version = match[1]
    platform_tag = PLATFORMS[target]
    is_linux = target.startswith("linux-")
    readelf = None
    if is_linux:
        readelf = shutil.which("readelf")
        if readelf is None:
            if require_readelf:
                raise FileNotFoundError(
                    "readelf is required to verify Linux wheel tags"
                )
            print(
                f"Warning: readelf not found. Using the configured tag {platform_tag}.",
                file=sys.stderr,
            )
    if target.startswith("windows-"):
        git_binary = PurePosixPath("bin/git.exe")
    else:
        git_binary = PurePosixPath("bin/git")

    files = []
    licenses = {}
    with tarfile.open(archive, "r:zst") as source:
        for member in source:
            if member.isdir():
                continue
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or not path.parts:
                raise ValueError(f"Unsafe archive path: {member.name}")
            # These legacy aliases duplicate git itself in a wheel, which
            # cannot store hardlinks. Git dispatches these builtins internally.
            if (
                member.islnk()
                and path.parent == PurePosixPath("libexec/git-core")
                and path.name.startswith("git-")
                and PurePosixPath(member.linkname) == git_binary
            ):
                continue
            if not (member.isfile() or member.islnk()):
                raise ValueError(f"Unsupported archive member: {member.name}")
            payload = source.extractfile(member)
            if payload is None:
                raise ValueError(f"Could not read archive member: {member.name}")
            with payload:
                data = payload.read()
            # Linux archives also contain scripts and data, but bin/git must be ELF.
            if is_linux and (path == git_binary or data.startswith(ELF_MAGIC)):
                check_linux_elf(
                    member.name,
                    data,
                    platform_tag.removeprefix(f"{MANYLINUX}_"),
                    readelf,
                )
            files.append((path, data, bool(member.mode & 0o111)))
            if path.is_relative_to(LICENSE_DIR):
                licenses[path.relative_to(LICENSE_DIR).as_posix()] = data
    write_wheel(
        output, version, platform_tag, files, licenses, metadata(version, licenses)
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=DIST)
    parser.add_argument(
        "--require-readelf",
        action="store_true",
        help="require readelf to verify Linux wheel tags",
    )
    parser.add_argument(
        "archives",
        nargs="*",
        type=Path,
        default=[DIST],
        metavar="ARCHIVE_OR_DIR",
        help="Git archives or directories containing them",
    )
    args = parser.parse_args()
    archives = []
    for path in args.archives:
        if not path.is_dir():
            archives.append(path)
            continue
        matches = sorted(
            archive for archive in path.glob("git-*.tar.zst") if archive.is_file()
        )
        if not matches:
            parser.error(f"no Git .tar.zst archives found in {path}")
        archives.extend(matches)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output_dir) as staging:
        for archive in archives:
            build_wheel(archive, Path(staging), args.require_readelf)
        for wheel in Path(staging).iterdir():
            wheel.replace(args.output_dir.joinpath(wheel.name))


if __name__ == "__main__":
    main()
