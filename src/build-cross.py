#!/usr/bin/env python3.15
import argparse
import os
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path

from build_config import LICENSE_DIR, MACOS_DEPLOYMENT_TARGET, archive_name
from linux_abi import GLIBC_VERSION

# Use 644 files and 755 directories when build tools create new files.
BUILD_UMASK = 0o022
ARCHITECTURES = {"amd64": "x86_64", "arm64": "aarch64"}
TARGETS = (
    "linux-amd64",
    "linux-arm64",
    "windows-amd64",
    "windows-arm64",
    "macos-amd64",
    "macos-arm64",
)

parser = argparse.ArgumentParser()
parser.add_argument("target", choices=TARGETS)
parser.add_argument(
    "--build-dir",
    type=Path,
    required=True,
    help="Holds the inputs and the toolchain, and receives the build trees and the archive",
)
parser.add_argument(
    "--test-harness-dir",
    type=Path,
    help="Also pack the built Git test harness for use on the target platform",
)
ARGS = parser.parse_args()
INPUTS = ARGS.build_dir.joinpath("inputs")
TOOLCHAIN = ARGS.build_dir.joinpath("toolchain")
WORK = ARGS.build_dir.joinpath("work")
DEPS = ARGS.build_dir.joinpath("target-libs")
ZIG = TOOLCHAIN.joinpath("zig")
ZIG_DRIVER = ZIG.joinpath("zig")


def run(
    *args: str | Path,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> None:
    subprocess.check_call(args, cwd=cwd, env=env, umask=BUILD_UMASK)


def unpack(archive: str, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    # Strip the release's top-level directory.
    run(
        "tar",
        "-xf",
        INPUTS.joinpath(archive),
        "--strip-components=1",
        "-C",
        destination,
    )


def write_wrapper(name: str, command: str) -> Path:
    path = ZIG.joinpath(name)
    path.write_text(f"#!/bin/sh\nexec {command}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def cmake_install(archive: str, *options: str, env: dict[str, str]) -> None:
    package = archive.split(".", 1)[0]
    source = WORK.joinpath(package)
    build = WORK.joinpath(f"{package}-build")
    unpack(archive, source)
    # Release keeps Zig's debug sanitizer runtime out of the static libraries.
    run(
        "cmake",
        "-G",
        "Ninja",
        "-S",
        source,
        "-B",
        build,
        f"-DCMAKE_TOOLCHAIN_FILE={WORK.joinpath('toolchain.cmake')}",
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_INSTALL_PREFIX={DEPS}",
        *options,
        env=env,
    )
    run("cmake", "--build", build, env=env)
    run("cmake", "--install", build, env=env)


def build_zlib_and_expat(env: dict[str, str]) -> None:
    # Git links the static zlib archive. Skip its shared library and test programs.
    cmake_install(
        "zlib.tar.xz", "-DZLIB_BUILD_SHARED=OFF", "-DZLIB_BUILD_TESTING=OFF", env=env
    )
    zlib = DEPS.joinpath("lib", "libz.a")
    if not zlib.exists():
        # Git links with -lz. zlib's Windows static library is named libzs.a.
        zlib.symlink_to("libzs.a")
    # Git needs the Expat library for WebDAV. Omit xmlwf, tests, and examples.
    cmake_install(
        "expat.tar.xz",
        "-DEXPAT_SHARED_LIBS=OFF",
        "-DEXPAT_BUILD_TOOLS=OFF",
        "-DEXPAT_BUILD_TESTS=OFF",
        "-DEXPAT_BUILD_EXAMPLES=OFF",
        env=env,
    )


def static_curl_options() -> list[str]:
    curl_config = DEPS.joinpath("bin", "curl-config")
    # Include libcurl's transitive libraries when linking the static archive.
    curl_libs = subprocess.check_output(
        [curl_config, "--static-libs"], text=True
    ).strip()
    return [f"CURL_CONFIG={curl_config}", f"CURL_LDFLAGS={curl_libs}"]


def build_linux_dependencies(env: dict[str, str]) -> list[str]:
    build_zlib_and_expat(env)
    cmake_install(
        "mbedtls.tar.bz2", "-DENABLE_PROGRAMS=OFF", "-DENABLE_TESTING=OFF", env=env
    )
    cmake_install(
        "nghttp2.tar.xz",
        # Keep HTTP/2 support without building nghttp2's command-line tools.
        "-DENABLE_LIB_ONLY=ON",
        "-DBUILD_SHARED_LIBS=OFF",
        "-DBUILD_STATIC_LIBS=ON",
        "-DBUILD_TESTING=OFF",
        env=env,
    )
    cmake_install(
        "curl.tar.xz",
        "-DBUILD_SHARED_LIBS=OFF",
        "-DBUILD_CURL_EXE=OFF",
        "-DBUILD_TESTING=OFF",
        # Mbed TLS provides a GPL-compatible TLS backend.
        "-DCURL_USE_MBEDTLS=ON",
        # Without libpsl, curl omits public-suffix cookie checks.
        "-DCURL_USE_LIBPSL=OFF",
        # Keep package discovery on CMake's target search paths.
        "-DCURL_USE_PKGCONFIG=OFF",
        "-DCURL_CA_PATH=/etc/ssl/certs",
        env=env,
    )
    return [
        "RUNTIME_PREFIX=YesPlease",
        "USE_LIBPCRE=YesPlease",
        "NO_OPENSSL=YesPlease",
        f"CPPFLAGS=-I{DEPS}/include",
        # Zig links its static libunwind for the unwind symbols used by Rust.
        f"LDFLAGS=-s -L{DEPS}/lib -lunwind",
        # Git's fuzz executables use linker flags that Zig does not support.
        "LINK_FUZZ_PROGRAMS=",
        *static_curl_options(),
    ]


def build_windows_dependencies(
    compiler: str, arch: str, env: dict[str, str]
) -> list[str]:
    build_zlib_and_expat(env)
    # Git links libcurl statically and uses Schannel for Windows TLS trust.
    # Skip curl's CLI and tests. Without a target libpsl, curl omits public-suffix cookie checks.
    cmake_install(
        "curl.tar.xz",
        "-DBUILD_SHARED_LIBS=OFF",
        "-DBUILD_CURL_EXE=OFF",
        "-DBUILD_TESTING=OFF",
        "-DCURL_USE_SCHANNEL=ON",
        "-DCURL_USE_LIBPSL=OFF",
        env=env,
    )
    iconv = WORK.joinpath("libiconv")
    unpack("libiconv.tar.gz", iconv)
    iconv_env = env | {
        "CC": compiler,
        "AR": str(ZIG.joinpath("ar")),
        "RANLIB": str(ZIG.joinpath("ranlib")),
    }
    # Select the MinGW target and build a static libiconv without translated diagnostics.
    subprocess.check_call(
        [
            "./configure",
            f"--host={arch}-w64-mingw32",
            f"--prefix={DEPS}",
            "--disable-shared",
            "--disable-nls",
            # Let the nested libcharset configure reuse libiconv's compiler probes.
            "--config-cache",
        ],
        cwd=iconv,
        env=iconv_env,
        umask=BUILD_UMASK,
    )
    # Skip unused libiconv PE resources. Serialize installation into the shared library directory.
    run("make", "OBJECTS_RES_yes=", cwd=iconv, env=env)
    run("make", "-j1", "OBJECTS_RES_yes=", "install", cwd=iconv, env=env)

    # Git calls windres with -i input -o output. Zig RC takes /FO output and
    # needs the Windows resource type for Git's application manifest.
    rc = write_wrapper("git-rc", f'{ZIG_DRIVER} rc /D RT_MANIFEST=24 /FO "$4" "$2"')
    # /Brepro replaces the clock timestamp in each PE header with a content hash.
    return [
        "uname_S=MINGW",
        f"RC={rc}",
        # Schannel provides HTTPS through libcurl without linking Git to OpenSSL.
        "NO_OPENSSL=YesPlease",
        # Use static declarations for curl, PCRE2, and Expat to avoid DLL imports.
        f"CPPFLAGS=-I{DEPS}/include -DCURL_STATICLIB -DPCRE2_STATIC -DXML_STATIC",
        f"LDFLAGS=-s -L{DEPS}/lib -Wl,/Brepro",
        *static_curl_options(),
        # Omit translated Git messages and avoid a target gettext dependency.
        "NO_GETTEXT=YesPlease",
    ]


def pack_test_harness(source: Path, destination: Path) -> None:
    # The upstream harness sets GIT_BUILD_DIR before loading its build options.
    options = source.joinpath("GIT-BUILD-OPTIONS")
    build_dir = '"$GIT_BUILD_DIR"'
    contents = options.read_text(encoding="utf-8")
    contents = contents.replace(f"='{source}'", f"={build_dir}")
    contents = contents.replace(f"='{source}/", f"={build_dir}'/")
    options.write_text(contents, encoding="utf-8")

    def exclude_build_artifacts(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
        # The tests only need the linked programs and their sources.
        path = Path(member.name)
        if path.suffix in {".o", ".a"} or path.name in {".depend", "target"}:
            return None
        return member

    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(
        destination.joinpath(f"{ARGS.target}.tar.zst"), "w:zst"
    ) as archive:
        for entry in sorted(source.iterdir()):
            archive.add(entry, arcname=entry.name, filter=exclude_build_artifacts)


def main() -> None:
    archive_target = ARGS.target
    platform, archive_arch = archive_target.split("-")
    arch = ARCHITECTURES[archive_arch]
    source = Path(os.environ["SOURCE_PATH"])
    output = ARGS.build_dir.joinpath("out")
    archive = archive_name(
        os.environ["GIT_VERSION"], int(os.environ["GIT_BUILD_NUMBER"]), archive_target
    )
    stage = ARGS.build_dir.joinpath("stage")

    # Use bounded parallelism for GNU Make and CMake when the caller leaves it unset.
    env = os.environ.copy()
    try:
        jobs = int(env.get("BUILD_JOBS") or os.process_cpu_count() or 1)
    except ValueError:
        parser.error("BUILD_JOBS must be an integer")
    if jobs < 1:
        parser.error("BUILD_JOBS must be positive")
    env["MAKEFLAGS"] = f"-j{jobs}"
    env["CMAKE_BUILD_PARALLEL_LEVEL"] = str(jobs)
    output.mkdir(exist_ok=True)
    WORK.mkdir(exist_ok=True)

    sdk_flags = []
    match platform:
        case "linux":
            target = f"{arch}-linux-gnu.{GLIBC_VERSION}"
            if arch == "aarch64":
                env["CARGO_BUILD_TARGET"] = f"{arch}-unknown-linux-gnu"
        case "windows":
            target = f"{arch}-windows-gnu"
            env["CARGO_BUILD_TARGET"] = f"{arch}-pc-windows-gnullvm"
        case "macos":
            target = f"{arch}-macos.{MACOS_DEPLOYMENT_TARGET}"
            env["CARGO_BUILD_TARGET"] = f"{arch}-apple-darwin"
            # Zig needs the SDK search paths for Apple's headers, frameworks and libraries.
            sdk = TOOLCHAIN.joinpath("macos-sdk")
            sdk_flags = [
                "-isystem",
                str(sdk.joinpath("usr", "include")),
                f"-F{sdk.joinpath('System', 'Library', 'Frameworks')}",
                f"-L{sdk.joinpath('usr', 'lib')}",
            ]

    compiler_args = [str(ZIG_DRIVER), "cc", "-target", target, *sdk_flags]
    compiler = shlex.join(compiler_args)
    # Mbed TLS embeds its source paths. Give them a fixed prefix, like Git's below.
    dependency_compiler = shlex.join(
        [*compiler_args, f"-ffile-prefix-map={WORK}=/usr/src"]
    )
    if platform in ("linux", "windows"):
        # The CMake and Autoconf compiler probes only need to identify the compiler and link.
        # Release libraries already omit Zig's UBSan runtime.
        dependency_compiler += " -fno-sanitize=undefined"
    host_cc = write_wrapper(
        "host-cc", f'{ZIG_DRIVER} cc -target x86_64-linux-gnu.2.38 "$@"'
    )
    ar = write_wrapper("ar", f'{ZIG_DRIVER} ar "$@"')
    ranlib = write_wrapper("ranlib", f'{ZIG_DRIVER} ranlib "$@"')
    # Host build scripts must link with the native driver even for cross-target libraries.
    env["CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER"] = str(host_cc)
    # Give Rust source paths a fixed prefix so the checkout location stays out of the outputs.
    env["RUSTFLAGS"] = f"--remap-path-prefix={source}=/usr/src/git"
    if INPUTS.joinpath("rust-std.tar.xz").is_file():
        unpack("rust-std.tar.xz", WORK.joinpath("rust-std"))
        # Use --disable-ldconfig to skip refreshing the build container's loader
        # cache, since rustc finds the target standard library in its sysroot.
        run(
            WORK.joinpath("rust-std", "install.sh"),
            f"--prefix={TOOLCHAIN.joinpath('rust')}",
            "--disable-ldconfig",
        )

    system = {"linux": "Linux", "windows": "Windows", "macos": "Darwin"}[platform]
    WORK.joinpath("toolchain.cmake").write_text(
        f"""set(CMAKE_SYSTEM_NAME {system})
set(CMAKE_SYSTEM_PROCESSOR {arch})
set(CMAKE_C_COMPILER {dependency_compiler})
set(CMAKE_AR {ar})
set(CMAKE_RANLIB {ranlib})
set(CMAKE_FIND_ROOT_PATH {DEPS})
set(CMAKE_PREFIX_PATH {DEPS})
# Find executable build tools on the host and headers and libraries for the target.
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
""",
        encoding="utf-8",
    )
    # Git uses PCRE2 for patterns such as git grep -P.
    cmake_install(
        "pcre2.tar.bz2",
        "-DPCRE2_BUILD_PCRE2GREP=OFF",
        "-DPCRE2_BUILD_TESTS=OFF",
        env=env,
    )

    match platform:
        case "linux":
            make_options = build_linux_dependencies(env)
        case "windows":
            make_options = build_windows_dependencies(dependency_compiler, arch, env)
        case "macos":
            # Select Git's Darwin defaults on the Linux host.
            make_options = [
                "uname_S=Darwin",
                # Use the Darwin kernel release that matches the SDK.
                f"uname_R={os.environ['MACOS_SDK_DARWIN_RELEASE']}",
                # macOS reports arm64 and x86_64 as machine names.
                f"uname_M={'arm64' if arch == 'aarch64' else arch}",
                "RUNTIME_PREFIX=YesPlease",
                "USE_LIBPCRE=YesPlease",
                f"CPPFLAGS=-I{DEPS}/include",
                f"LDFLAGS=-s -L{DEPS}/lib",
                # Use the SDK's libcurl and enable IMAP without probing the host's curl-config.
                "CURL_CONFIG=false",
                "CURL_LDFLAGS=-lcurl",
                "USE_CURL_FOR_IMAP_SEND=YesPlease",
                # Omit translated messages and avoid cross-building gettext for macOS.
                "NO_GETTEXT=YesPlease",
            ]

    unpack("git.tar.xz", source)
    if platform != "linux":
        exec_cmd = source.joinpath("exec-cmd.c")
        code = exec_cmd.read_text(encoding="utf-8")
        if platform == "windows":
            # Windows wheel installs put git.exe in Scripts/ alongside bin/'s prefix.
            original = (
                "\t    !(prefix = strip_path_suffix(executable_dirname, BINDIR)) &&\n"
            )
            replacement = original + original.replace("BINDIR", '"Scripts"')
        else:
            # uv tool exposes Git through a symlink. Find the actual install prefix.
            trace = (
                '\t\t\t"trace: resolved executable path from Darwin stack: %s\\n",\n'
                "\t\t\tpath);\n"
            )
            original = trace + "\t\tstrbuf_addstr(buf, path);\n\t\treturn 0;\n"
            replacement = trace + "\t\treturn strbuf_realpath(buf, path, 0) ? 0 : -1;\n"
        if code.count(original) != 1:
            raise ValueError(f"Git's {platform} executable lookup has changed")
        exec_cmd.write_text(code.replace(original, replacement), encoding="utf-8")
    # Keep Git's optimization defaults. Strip debug data in the platform link flags
    # and normalize C source paths so they do not depend on the checkout location.
    make_options += [
        f"CC={compiler}",
        f"AR={ar}",
        f"HOST_CPU={arch}",
        f"CFLAGS_APPEND=-g0 -ffile-prefix-map={source}=/usr/src/git",
        # Put bin, libexec, and share at the archive root. DESTDIR stages the install.
        "prefix=/",
        # Build the command-line tools without Tcl/Tk, git-gui, or gitk.
        "NO_TCLTK=YesPlease",
        # Install Git's unsupported-command stubs instead of its Perl helpers and modules.
        "NO_PERL=YesPlease",
        # Python-based Git helpers use the runtime system interpreter.
        "PYTHON_PATH=/usr/bin/python3",
    ]
    run("make", *make_options, cwd=source, env=env)
    # Serialize installation into the shared staging tree.
    run(
        "make", "-j1", *make_options, f"DESTDIR={stage}", "install", cwd=source, env=env
    )
    # Keep the upstream file names under one directory per project, e.g., git/COPYING.
    licenses = stage.joinpath(LICENSE_DIR)
    licenses.joinpath("git").mkdir(parents=True)
    shutil.copyfile(source.joinpath("COPYING"), licenses.joinpath("git", "COPYING"))
    dependency_licenses = {}
    if platform in ("linux", "windows"):
        dependency_licenses = {
            "curl": "curl/COPYING",
            "expat": "expat/COPYING",
            "pcre2": "pcre2/LICENCE.md",
            "zlib": "zlib/LICENSE",
        }
    if platform == "linux":
        dependency_licenses.update(
            {
                "mbedtls": "mbedtls/LICENSE",
                "tf-psa-crypto": "mbedtls/tf-psa-crypto/LICENSE",
                "nghttp2": "nghttp2/COPYING",
            }
        )
    elif platform == "windows":
        dependency_licenses["libiconv"] = "libiconv/COPYING.LIB"
    for name, license_file in dependency_licenses.items():
        licenses.joinpath(name).mkdir()
        shutil.copyfile(
            WORK.joinpath(license_file),
            licenses.joinpath(name, Path(license_file).name),
        )
    # Normalize archive order, timestamps and owners.
    run(
        "tar",
        "--sort=name",
        "--mtime=@0",
        "--owner=0",
        "--group=0",
        "--numeric-owner",
        "-C",
        stage,
        "--zstd",
        "-cf",
        output.joinpath(archive),
        # Pass each root entry so tar writes paths like bin/git directly.
        "--",
        *sorted(entry.name for entry in stage.iterdir()),
    )

    if ARGS.test_harness_dir:
        pack_test_harness(source, ARGS.test_harness_dir)


if __name__ == "__main__":
    main()
