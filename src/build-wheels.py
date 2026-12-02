#!/usr/bin/env python3.15
import argparse
import base64
import csv
import hashlib
import io
import re
import shutil
import stat
import sys
import tarfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from build_config import LICENSE_DIR, MACOS_DEPLOYMENT_TARGET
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
NAME = "astral-dev-toolchain-git"
REPOSITORY = "https://github.com/astral-sh/git-build"
# Where the Docker build and build-local.py put the archives.
DIST = Path(__file__).parent.parent.joinpath("dist")


def build_wheel(archive: Path, output: Path, require_readelf: bool = False) -> None:
    match = re.fullmatch(
        r"git-(\d+\.\d+\.\d+)-([a-z]+-(?:amd64|arm64))\.tar\.zst", archive.name
    )
    if match is None or (target := match[2]) not in PLATFORMS:
        raise ValueError(f"Unsupported Git archive name: {archive.name}")
    version = match[1]
    # The binary is platform-specific and has no Python ABI dependency.
    platform_tag = PLATFORMS[target]
    tag = f"py3-none-{platform_tag}"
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
    distribution = f"{NAME.replace('-', '_')}-{version}"
    dist_info = f"{distribution}.dist-info"
    data_dir = f"{distribution}.data"
    git_binary = PurePosixPath(
        "bin/git.exe" if target.startswith("windows-") else "bin/git"
    )
    record_path = f"{dist_info}/RECORD"
    record = io.StringIO()
    entries = csv.writer(record, lineterminator="\n")
    license_files = []

    with (
        tarfile.open(archive, "r:zst") as source,
        ZipFile(output.joinpath(f"{distribution}-{tag}.whl"), "w") as wheel,
    ):

        def write(name: str, data: bytes, executable: bool = False) -> None:
            info = ZipInfo(name)
            # Store Unix permission bits so installers preserve executability. Other
            # permission bits from the build would only make the wheel less reproducible.
            info.create_system = 3
            if executable:
                mode = 0o755
            else:
                mode = 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            # A fixed ZIP timestamp and compression method keep repackaging reproducible.
            wheel.writestr(info, data, compress_type=ZIP_DEFLATED)

        def add(name: str, data: bytes, executable: bool = False) -> None:
            write(name, data, executable)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest())
            entries.writerow((name, f"sha256={digest.decode().rstrip('=')}", len(data)))

        found_git = False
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
            # Install commands on the environment's executable path. Keep helpers
            # and templates in their regular paths relative to the environment root.
            if path.parent == PurePosixPath("bin"):
                name = f"{data_dir}/scripts/{path.name}"
            else:
                name = f"{data_dir}/data/{path.as_posix()}"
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
            add(name, data, bool(member.mode & 0o111))
            if path.is_relative_to(LICENSE_DIR):
                # Wheel metadata points to license files under .dist-info/licenses/.
                license_file = path.relative_to(LICENSE_DIR).as_posix()
                add(f"{dist_info}/licenses/{license_file}", data)
                license_files.append(license_file)
            found_git |= path == git_binary
        if not found_git:
            raise ValueError(f"{archive.name} does not contain {git_binary}")

        add(
            f"{dist_info}/METADATA",
            "\n".join(
                [
                    "Metadata-Version: 2.6",
                    f"Name: {NAME}",
                    f"Version: {version}",
                    # Keep the minimum at the oldest Python release still supported upstream.
                    "Requires-Python: >=3.11",
                    "Summary: Git command-line tools for Python environments",
                    "Description-Content-Type: text/markdown",
                    "Keywords: git,version control",
                    f"Project-URL: Source, {REPOSITORY}",
                    f"Project-URL: Issues, {REPOSITORY}/issues",
                    "Project-URL: Documentation, https://git-scm.com/docs",
                    *(f"License-File: {path}" for path in sorted(license_files)),
                    "",
                    "A standalone Git build.",
                    "",
                ]
            ).encode(),
        )
        add(
            f"{dist_info}/WHEEL",
            "\n".join(
                [
                    "Wheel-Version: 1.0",
                    f"Generator: git-build ({REPOSITORY})",
                    "Root-Is-Purelib: false",
                    f"Tag: {tag}",
                    "",
                ]
            ).encode(),
        )
        entries.writerow((record_path, "", ""))
        write(record_path, record.getvalue().encode())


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
            archive
            for archive in path.glob("git-*.tar.zst")
            if archive.is_file() and not archive.name.endswith("-source.tar.zst")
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
