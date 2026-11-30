"""Verify Linux binaries before tagging wheels as manylinux.

Linked dependencies can add newer glibc symbols or shared libraries.
Reading ELF metadata also works when the build host cannot run the target
binary.
"""

import os
import re
import subprocess
from pathlib import PurePosixPath
from tempfile import NamedTemporaryFile

# Keep the Zig target and the wheel tag on the same glibc baseline.
GLIBC_VERSION = "2.28"
GLIBC_BASELINE = tuple(map(int, GLIBC_VERSION.split(".")))
ELF_MAGIC = b"\x7fELF"
ELF_TARGETS = {
    "x86_64": ("Advanced Micro Devices X86-64", "/lib64/ld-linux-x86-64.so.2"),
    "aarch64": ("AArch64", "/lib/ld-linux-aarch64.so.1"),
}
GLIBC_LIBRARIES = {
    "libc.so.6",
    "libdl.so.2",
    "libm.so.6",
    "libpthread.so.0",
    "libresolv.so.2",
    "librt.so.1",
}


def check_linux_elf(name: str, data: bytes, arch: str, readelf: str | None) -> None:
    if not data.startswith(ELF_MAGIC):
        raise ValueError(f"{name} is not an ELF binary")
    if readelf is None:
        return
    with NamedTemporaryFile() as binary:
        binary.write(data)
        binary.flush()
        # Unwrapped output in the C locale keeps parsing stable.
        elf = subprocess.check_output(
            [
                readelf,
                "--wide",
                "--file-header",
                "--program-headers",
                "--dynamic",
                "--version-info",
                binary.name,
            ],
            env=os.environ | {"LC_ALL": "C"},
            text=True,
        )
    expected_machine, loader = ELF_TARGETS[arch]
    machine = re.search(r"^\s*Machine:\s+(.+)$", elf, re.MULTILINE)
    if machine is None or machine[1] != expected_machine:
        raise ValueError(f"{name} is not built for {arch}")
    interpreters = re.findall(r"Requesting program interpreter: (.*?)\]", elf)
    if interpreters and interpreters != [loader]:
        raise ValueError(f"{name} uses a different dynamic loader: {interpreters}")
    # All non-glibc libraries are linked statically.
    libraries = set(re.findall(r"\(NEEDED\).*?\[(.*?)\]", elf))
    external = libraries - GLIBC_LIBRARIES - {PurePosixPath(loader).name}
    if external:
        raise ValueError(
            f"{name} depends on libraries outside glibc: {', '.join(sorted(external))}"
        )
    if re.search(r"\((?:RPATH|RUNPATH)\)", elf):
        raise ValueError(f"{name} sets a runtime library search path")

    for version in re.findall(r"Name: GLIBC_(\S+)", elf):
        if (
            re.fullmatch(r"\d+(?:\.\d+)+", version)
            and tuple(map(int, version.split("."))) <= GLIBC_BASELINE
        ):
            continue
        raise ValueError(f"{name} requires GLIBC_{version} (target is {GLIBC_VERSION})")
