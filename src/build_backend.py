"""Build backend of the Git source distribution.

Builds Git and a static PCRE2 from the bundled sources with Zig from the ziglang
package. Linux and macOS provide the other libraries. On Windows, Git also links
static builds of the bundled zlib, Expat, curl and libiconv sources, and the build
runs in an MSYS2 shell for sh and GNU Make. If Cargo is missing, puccinialin
installs Rust.

The source distribution ships this module, so it supports Python 3.11.
"""

from __future__ import annotations

import gzip
import os
import platform
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tarfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from build_config import patch_runtime_prefix
from git_wheel import DISTRIBUTION, SOURCE_LICENSE_FILES, write_wheel

ROOT = Path(__file__).resolve().parent
# Only Windows builds use the sources after PCRE2.
SOURCES = ("git", "pcre2", "zlib", "expat", "curl", "libiconv")
SDIST_FILES = (
    "PKG-INFO",
    "pyproject.toml",
    "build_backend.py",
    "build_config.py",
    "git_wheel.py",
    *SOURCES,
)
WINDOWS_ARCHITECTURES = {"win_amd64": "x86_64", "win_arm64": "aarch64"}


def git_version(root: Path) -> str:
    return root.joinpath("git", "version").read_text(encoding="utf-8").strip()


def write_sdist(root: Path, output: Path) -> str:
    # The archive and its top-level directory share the distribution name.
    distribution = f"{DISTRIBUTION}-{git_version(root)}"
    filename = f"{distribution}.tar.gz"

    def normalize(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
        # The builds do not use the sources' few symlinks, and Windows may not unpack them.
        if member.issym():
            return None
        # Keep the headers independent of timestamps, the build user and its umask.
        member.mtime = 0
        member.uid = member.gid = 0
        member.uname = member.gname = ""
        if member.isdir() or member.mode & 0o111:
            member.mode = 0o755
        else:
            member.mode = 0o644
        return member

    # A zero gzip timestamp keeps the archive independent of the clock.
    compressed = gzip.GzipFile(output.joinpath(filename), "wb", mtime=0)
    with compressed, tarfile.open(fileobj=compressed, mode="w") as sdist:
        # Tar adds directory contents in sorted order.
        for name in SDIST_FILES:
            sdist.add(
                root.joinpath(name), arcname=f"{distribution}/{name}", filter=normalize
            )
    return filename


def build_sdist(sdist_directory: str, config_settings: object = None) -> str:
    return write_sdist(ROOT, Path(sdist_directory))


def prepare_metadata_for_build_wheel(
    metadata_directory: str, config_settings: object = None
) -> str:
    # The wheel metadata matches PKG-INFO, which the frontend can use without a build.
    dist_info = f"{DISTRIBUTION}-{git_version(ROOT)}.dist-info"
    directory = Path(metadata_directory).joinpath(dist_info)
    directory.mkdir()
    shutil.copyfile(ROOT.joinpath("PKG-INFO"), directory.joinpath("METADATA"))
    return dist_info


def get_requires_for_build_wheel(config_settings: object = None) -> list[str]:
    # Rust is only installed when the host has none.
    if shutil.which("cargo") is None:
        return ["puccinialin"]
    return []


def posix(path: Path) -> str:
    # sh and Make treat backslashes in Windows paths as escapes.
    return path.as_posix()


def write_wrapper(path: Path, command: str) -> str:
    path.write_text(f'#!/bin/sh\nexec {command} "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return posix(path)


def cmake_install(
    source: str, work: Path, deps: Path, env: dict[str, str], *options: str
) -> None:
    build = work.joinpath(f"{source}-build")
    # Release keeps Zig's debug sanitizer runtime out of the static libraries.
    subprocess.check_call(
        [
            "cmake",
            "-S",
            ROOT.joinpath(source),
            "-B",
            build,
            # The Windows default generator expects MSVC.
            "-G",
            "Ninja",
            f"-DCMAKE_TOOLCHAIN_FILE={posix(work.joinpath('toolchain.cmake'))}",
            "-DCMAKE_BUILD_TYPE=Release",
            f"-DCMAKE_INSTALL_PREFIX={posix(deps)}",
            # Git and libcurl look in lib/, also on lib64 systems.
            "-DCMAKE_INSTALL_LIBDIR=lib",
            *options,
        ],
        env=env,
    )
    subprocess.check_call(["cmake", "--build", build], env=env)
    subprocess.check_call(["cmake", "--install", build], env=env)


def build_windows_dependencies(
    work: Path,
    deps: Path,
    arch: str,
    cc: str,
    ar: str,
    ranlib: str,
    env: dict[str, str],
) -> None:
    """Build static libraries like the Windows release builds."""
    # Git links the static zlib archive. Skip its shared library and test programs.
    cmake_install(
        "zlib", work, deps, env, "-DZLIB_BUILD_SHARED=OFF", "-DZLIB_BUILD_TESTING=OFF"
    )
    # Git links with -lz. zlib's Windows static library is named libzs.a.
    shutil.copyfile(deps.joinpath("lib", "libzs.a"), deps.joinpath("lib", "libz.a"))
    # Git needs the Expat library for WebDAV. Omit xmlwf, tests, and examples.
    cmake_install(
        "expat",
        work,
        deps,
        env,
        "-DEXPAT_SHARED_LIBS=OFF",
        "-DEXPAT_BUILD_TOOLS=OFF",
        "-DEXPAT_BUILD_TESTS=OFF",
        "-DEXPAT_BUILD_EXAMPLES=OFF",
    )
    # Git links libcurl statically and uses Schannel for Windows TLS trust.
    # Skip curl's CLI and tests. Without libpsl, curl omits public-suffix cookie checks.
    cmake_install(
        "curl",
        work,
        deps,
        env,
        "-DBUILD_SHARED_LIBS=OFF",
        "-DBUILD_CURL_EXE=OFF",
        "-DBUILD_TESTING=OFF",
        "-DCURL_USE_SCHANNEL=ON",
        "-DCURL_USE_LIBPSL=OFF",
    )
    # libiconv builds in its source tree.
    iconv = work.joinpath("libiconv")
    shutil.copytree(ROOT.joinpath("libiconv"), iconv)
    iconv_env = env | {"CC": cc, "AR": ar, "RANLIB": ranlib}
    # Select the MinGW target and build a static libiconv without translated diagnostics.
    subprocess.check_call(
        [
            "sh",
            "./configure",
            f"--host={arch}-w64-mingw32",
            f"--prefix={posix(deps)}",
            "--disable-shared",
            "--disable-nls",
            # Let the nested libcharset configure reuse libiconv's compiler probes.
            "--config-cache",
        ],
        cwd=iconv,
        env=iconv_env,
    )
    # Skip unused libiconv PE resources. Serialize installation into the shared library directory.
    subprocess.check_call(["make", "OBJECTS_RES_yes="], cwd=iconv, env=iconv_env)
    subprocess.check_call(
        ["make", "-j1", "OBJECTS_RES_yes=", "install"], cwd=iconv, env=iconv_env
    )


def build_wheel(
    wheel_directory: str,
    config_settings: object = None,
    metadata_directory: str | None = None,
) -> str:
    # Build isolation installs the ziglang build requirement.
    import ziglang

    if sys.platform == "win32":
        zig_name = "zig.exe"
    else:
        zig_name = "zig"
    zig_path = Path(ziglang.__file__).parent.joinpath(zig_name)
    zig = shlex.quote(posix(zig_path))
    env = os.environ.copy()
    if shutil.which("cargo") is None:
        from puccinialin import setup_rust

        env.update(setup_rust())
    # Use the available CPUs unless the caller configured Make's parallelism.
    if not env.get("MAKEFLAGS"):
        env["MAKEFLAGS"] = f"-j{os.cpu_count() or 1}"

    options = [
        # Git derives its helper and template paths from the installed binary.
        "RUNTIME_PREFIX=YesPlease",
        # Put bin, libexec, and share at the root of the staging directory.
        "prefix=/",
        # Wheels cannot store the hardlinked builtins. Git dispatches them internally.
        "SKIP_DASHED_BUILT_INS=YesPlease",
        # Keep Git's optimization defaults and omit debug data.
        "CFLAGS_APPEND=-g0",
        # Build the command-line tools without Tcl/Tk, git-gui, or gitk.
        "NO_TCLTK=YesPlease",
        # Git's fuzz executables use a linker flag that Zig does not support.
        "LINK_FUZZ_PROGRAMS=",
        "USE_LIBPCRE=YesPlease",
    ]
    # Wheel tags use underscores, e.g., linux_x86_64.
    platform_tag = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    if sys.platform == "win32":
        arch = WINDOWS_ARCHITECTURES.get(platform_tag)
        if arch is None:
            raise RuntimeError(f"Building Git is not supported on {platform_tag}")
        compiler_flags = [f"-target {arch}-windows-gnu"]
        # Git's Rust code links into the MinGW-ABI Git. Cargo builds the build script
        # for the host as usual.
        rust_target = f"{arch}-pc-windows-gnullvm"
        env["CARGO_BUILD_TARGET"] = rust_target
        if shutil.which("rustup", path=env.get("PATH")) is not None:
            subprocess.check_call(["rustup", "target", "add", rust_target], env=env)
    elif sys.platform == "darwin":
        arch = platform.machine()
        # Target the running macOS release unless the caller chose one, for Rust too.
        release = platform.mac_ver()[0].split(".")[0]
        target = env.setdefault("MACOSX_DEPLOYMENT_TARGET", f"{release}.0")
        platform_tag = f"macosx_{target.replace('.', '_')}_{arch}"
        sdk = Path(
            subprocess.check_output(
                ["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True
            ).strip()
        )
        # Zig calls Apple's arm64 aarch64.
        if arch == "arm64":
            zig_arch = "aarch64"
        else:
            zig_arch = arch
        compiler_flags = [f"-target {zig_arch}-macos.{target}"]
    else:
        # Zig's native target finds the host libraries. The wheel tag only
        # promises the architecture, not the host's CPU extensions.
        compiler_flags = ["-mcpu=baseline"]
    # Without optimizations, such as in configure's probes, Zig links its UBSan runtime.
    compiler_flags.append("-fno-sanitize=undefined")

    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        deps = work.joinpath("deps")
        if sys.platform != "linux":
            # With an explicit target, Zig uses neither LIBRARY_PATH nor runpaths. Search
            # the bundled libraries first, e.g., before the SDK's PCRE2 on macOS.
            compiler_flags.append(shlex.quote(f"-L{posix(deps.joinpath('lib'))}"))
        if sys.platform == "darwin":
            # Zig needs the SDK search paths for Apple's headers, frameworks and libraries.
            compiler_flags += [
                f"-isystem {shlex.quote(str(sdk.joinpath('usr', 'include')))}",
                shlex.quote(f"-F{sdk.joinpath('System', 'Library', 'Frameworks')}"),
                shlex.quote(f"-L{sdk.joinpath('usr', 'lib')}"),
            ]
        bin_dir = work.joinpath("bin")
        bin_dir.mkdir()
        cc = write_wrapper(
            bin_dir.joinpath("cc"), f"{zig} cc {' '.join(compiler_flags)}"
        )
        ar = write_wrapper(bin_dir.joinpath("ar"), f"{zig} ar")
        ranlib = write_wrapper(bin_dir.joinpath("ranlib"), f"{zig} ranlib")
        if sys.platform != "win32":
            # Cargo links Git's Rust build script for the host.
            host = subprocess.check_output(["rustc", "-vV"], env=env, text=True)
            (triple,) = [
                line.split(": ", 1)[1]
                for line in host.splitlines()
                if line.startswith("host: ")
            ]
            env[f"CARGO_TARGET_{triple.upper().replace('-', '_')}_LINKER"] = cc

        # CMake runs the compiler and archiver directly, without a shell for the wrappers.
        cmake_compiler = ";".join(
            [posix(zig_path), "cc", *shlex.split(" ".join(compiler_flags))]
        )
        work.joinpath("toolchain.cmake").write_text(
            f"""set(CMAKE_C_COMPILER "{cmake_compiler}")
set(CMAKE_C_ARCHIVE_CREATE "{posix(zig_path)} ar qc <TARGET> <LINK_FLAGS> <OBJECTS>")
set(CMAKE_C_ARCHIVE_APPEND "{posix(zig_path)} ar q <TARGET> <LINK_FLAGS> <OBJECTS>")
set(CMAKE_C_ARCHIVE_FINISH "{posix(zig_path)} ranlib <TARGET>")
# Find the bundled libraries only, not those of the host or of MSYS2.
set(CMAKE_FIND_ROOT_PATH {posix(deps)})
set(CMAKE_PREFIX_PATH {posix(deps)})
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
""",
            encoding="utf-8",
        )
        # Git uses PCRE2 for patterns such as git grep -P.
        cmake_install(
            "pcre2",
            work,
            deps,
            env,
            "-DPCRE2_BUILD_PCRE2GREP=OFF",
            "-DPCRE2_BUILD_TESTS=OFF",
        )
        options += [f"CC={cc}", f"AR={ar}"]
        include = posix(deps.joinpath("include"))
        if sys.platform == "win32":
            build_windows_dependencies(work, deps, arch, cc, ar, ranlib, env)
            curl_config = deps.joinpath("bin", "curl-config")
            # Include libcurl's transitive libraries when linking the static archive.
            curl_libs = subprocess.check_output(
                ["sh", posix(curl_config), "--static-libs"], env=env, text=True
            ).strip()
            # Git calls windres with -i input -o output. Zig RC takes /FO output and
            # needs the Windows resource type for Git's application manifest. Keep
            # MSYS2 from rewriting the slash options as paths.
            rc = write_wrapper(
                bin_dir.joinpath("rc"),
                f'MSYS2_ARG_CONV_EXCL="*" {zig} rc /D RT_MANIFEST=24 /FO "$4" "$2"',
            )
            options += [
                "uname_S=MINGW",
                # Skip the MSYS2 defaults, which add linker flags that Zig does not
                # support and select the Rust target from the MSYS2 environment.
                "MSYSTEM=",
                f"HOST_CPU={arch}",
                f"RC={rc}",
                # Schannel provides HTTPS through libcurl without linking Git to OpenSSL.
                "NO_OPENSSL=YesPlease",
                # Use static declarations for curl, PCRE2, and Expat to avoid DLL imports.
                f"CPPFLAGS=-I{include} -DCURL_STATICLIB -DPCRE2_STATIC -DXML_STATIC",
                # /Brepro replaces the clock timestamp in each PE header with a content hash.
                "LDFLAGS=-Wl,/Brepro",
                f"CURL_CONFIG={posix(curl_config)}",
                f"CURL_LDFLAGS={curl_libs}",
                # Omit translated Git messages and avoid a gettext dependency.
                "NO_GETTEXT=YesPlease",
                # Git's Windows shebang parser resolves the basename on PATH and
                # requires a slash.
                "PYTHON_PATH=/usr/bin/python",
            ]
        else:
            options += [
                f"CPPFLAGS=-I{include}",
                # Python-based Git helpers use the runtime system interpreter.
                "PYTHON_PATH=/usr/bin/python3",
            ]
        if sys.platform == "linux":
            # Zig adds each -L directory, as from LIBPCREDIR, to the binary's
            # runpath. Directories from LIBRARY_PATH are only searched at link time.
            library_path = [str(deps.joinpath("lib"))]
            if env.get("LIBRARY_PATH"):
                library_path.append(env["LIBRARY_PATH"])
            env["LIBRARY_PATH"] = os.pathsep.join(library_path)
        if sys.platform == "darwin":
            options += [
                # Link the SDK libraries only, so the wheel works without Homebrew,
                # MacPorts or Fink.
                "NO_HOMEBREW=YesPlease",
                "NO_DARWIN_PORTS=YesPlease",
                "NO_FINK=YesPlease",
                # Use the SDK's libcurl and enable IMAP without probing curl-config.
                "CURL_CONFIG=false",
                "CURL_LDFLAGS=-lcurl",
                "USE_CURL_FOR_IMAP_SEND=YesPlease",
                # The SDK has no libintl.
                "NO_GETTEXT=YesPlease",
                # Git probes Apple's ld for flags that Zig's Mach-O linker does not
                # support.
                "LD_MAJOR_VERSION=",
            ]
        elif sys.platform != "win32":
            # libcurl provides HTTPS without linking Git to OpenSSL.
            options.append("NO_OPENSSL=YesPlease")
            # Translated messages need gettext's msgfmt.
            if shutil.which("msgfmt") is None:
                options.append("NO_GETTEXT=YesPlease")

        # Git's Makefile builds in the source tree.
        git = work.joinpath("git")
        shutil.copytree(ROOT.joinpath("git"), git, symlinks=True)
        # On Linux, Git finds its prefix through the resolved /proc/self/exe.
        if sys.platform == "win32":
            patch_runtime_prefix(git, "windows")
        elif sys.platform == "darwin":
            patch_runtime_prefix(git, "macos")
        stage = work.joinpath("stage")
        subprocess.check_call(["make", *options], cwd=git, env=env)
        # Serialize installation into the staging tree.
        subprocess.check_call(
            ["make", "-j1", *options, f"DESTDIR={posix(stage)}", "install"],
            cwd=git,
            env=env,
        )

        files = []
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                files.append(
                    (
                        PurePosixPath(path.relative_to(stage).as_posix()),
                        path.read_bytes(),
                        bool(path.stat().st_mode & 0o111),
                    )
                )
        licenses = {}
        for name in SOURCE_LICENSE_FILES:
            licenses[name] = ROOT.joinpath(name).read_bytes()
        return write_wheel(
            Path(wheel_directory),
            git_version(ROOT),
            platform_tag,
            files,
            licenses,
            ROOT.joinpath("PKG-INFO").read_bytes(),
        )
