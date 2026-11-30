"""Write Git wheels, from the release archives and from the source distribution.

The source distribution ships this module, so it supports Python 3.11.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import stat
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

NAME = "astral-dev-toolchain-git"
# Hyphens separate the fields of wheel and source distribution filenames.
DISTRIBUTION = NAME.replace("-", "_")
DESCRIPTION = "A standalone Git build.\n"
# The license files of the sources in the source distribution. Wheels list them first
# and append the licenses of further libraries they bundle.
SOURCE_LICENSE_FILES = (
    "git/COPYING",
    "pcre2/LICENCE.md",
    "zlib/LICENSE",
    "expat/COPYING",
    "curl/COPYING",
    "libiconv/COPYING.LIB",
)


def metadata(version: str, license_files: Iterable[str]) -> bytes:
    license_files = set(license_files)
    ordered = [path for path in SOURCE_LICENSE_FILES if path in license_files]
    ordered += sorted(license_files.difference(SOURCE_LICENSE_FILES))
    headers = [
        "Metadata-Version: 2.6",
        f"Name: {NAME}",
        f"Version: {version}",
        # Keep the minimum at the oldest Python release still supported upstream.
        "Requires-Python: >=3.11",
        "Summary: Git command-line tools for Python environments",
        "Description-Content-Type: text/markdown",
        "Keywords: git,version control",
        "Project-URL: Source, https://github.com/konstin/git-build",
        "Project-URL: Issues, https://github.com/konstin/git-build/issues",
        "Project-URL: Documentation, https://git-scm.com/docs",
        *(f"License-File: {path}" for path in ordered),
        # Wheels bundle different libraries depending on the platform.
        "Dynamic: License-File",
    ]
    # The description follows the headers after a blank line.
    return ("\n".join(headers) + "\n\n" + DESCRIPTION).encode()


def write_wheel(
    output: Path,
    version: str,
    platform_tag: str,
    files: Iterable[tuple[PurePosixPath, bytes, bool]],
    licenses: Mapping[str, bytes],
    metadata: bytes,
) -> str:
    """Package an installation tree, given as path, data and whether the file is
    executable, its license files and its core metadata."""
    # The binary is platform-specific and has no Python ABI dependency.
    tag = f"py3-none-{platform_tag}"
    distribution = f"{DISTRIBUTION}-{version}"
    dist_info = f"{distribution}.dist-info"
    data_dir = f"{distribution}.data"
    if platform_tag.startswith("win_"):
        git_binary = PurePosixPath("bin/git.exe")
    else:
        git_binary = PurePosixPath("bin/git")
    record_path = f"{dist_info}/RECORD"
    record = io.StringIO()
    entries = csv.writer(record, lineterminator="\n")
    filename = f"{distribution}-{tag}.whl"

    with ZipFile(output.joinpath(filename), "w") as wheel:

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
        for path, data, executable in files:
            # Install commands on the environment's executable path. Keep helpers
            # and templates in their regular paths relative to the environment root.
            if path.parent == PurePosixPath("bin"):
                add(f"{data_dir}/scripts/{path.name}", data, executable)
            else:
                add(f"{data_dir}/data/{path.as_posix()}", data, executable)
            found_git |= path == git_binary
        if not found_git:
            raise ValueError(f"The installation does not contain {git_binary}")

        # Wheel metadata points to license files under .dist-info/licenses/.
        for name, data in licenses.items():
            add(f"{dist_info}/licenses/{name}", data)
        add(f"{dist_info}/METADATA", metadata)
        add(
            f"{dist_info}/WHEEL",
            "\n".join(
                [
                    "Wheel-Version: 1.0",
                    "Generator: git-build (https://github.com/konstin/git-build)",
                    "Root-Is-Purelib: false",
                    f"Tag: {tag}",
                    "",
                ]
            ).encode(),
        )
        entries.writerow((record_path, "", ""))
        write(record_path, record.getvalue().encode())
    return filename
