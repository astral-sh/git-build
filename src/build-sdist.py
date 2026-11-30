#!/usr/bin/env python3.15
"""Assemble the source distribution from the Git and PCRE2 release archives."""

import argparse
import shutil
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from build_backend import SOURCES, git_version, write_sdist
from git_wheel import SOURCE_LICENSE_FILES, metadata

SRC = Path(__file__).parent
# The source distribution ships its build backend.
PYPROJECT = """\
[build-system]
requires = ["cmake", "ninja", "ziglang=={zig_version}"]
build-backend = "build_backend"
backend-path = ["."]
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True, type=Path)
    # Source builds use the same Zig release as the binary builds.
    parser.add_argument("--zig-version", required=True)
    parser.add_argument(
        "archives", nargs="+", type=Path, help="release archives of the sources"
    )
    args = parser.parse_args()

    with TemporaryDirectory() as tmp:
        root = Path(tmp).joinpath("sdist")
        root.mkdir()
        for archive in args.archives:
            unpack = Path(tmp).joinpath("release")
            with tarfile.open(archive) as source:
                source.extractall(unpack, filter="data")
            # Strip the version from the release's top-level directory, e.g., curl-8.23.0.
            (release,) = unpack.iterdir()
            release.rename(root.joinpath(release.name.rsplit("-", 1)[0]))
            unpack.rmdir()
        sources = sorted(path.name for path in root.iterdir())
        if sources != sorted(SOURCES):
            parser.error(f"Expected the sources {', '.join(SOURCES)}, got {sources}")
        for module in ("build_backend.py", "build_config.py", "git_wheel.py"):
            shutil.copyfile(SRC.joinpath(module), root.joinpath(module))
        root.joinpath("pyproject.toml").write_text(
            PYPROJECT.format(zig_version=args.zig_version), encoding="utf-8"
        )
        root.joinpath("PKG-INFO").write_bytes(
            metadata(git_version(root), SOURCE_LICENSE_FILES)
        )
        args.output_dir.mkdir(parents=True, exist_ok=True)
        write_sdist(root, args.output_dir)


if __name__ == "__main__":
    main()
