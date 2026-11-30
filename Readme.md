# Astral Git Builds

<img src="git-astral.svg" alt="The Git logo in Astral colors. It is a plum diamond with a lime branching graph, beside the word 'git' in Astral's font" width="240">

This repository builds a standalone Git distribution.

The builds are available `.tar.zst` archives for download and as wheels, which
can be installed (hash-pinned, versioned, updated) through standard Python
tooling such as uv. We support Windows, Linux, and macOS across x86-64 and
ARM64.

The build intends to be reproducible through the Dockerfile. It takes a few
essentials from Ubuntu (binutils, bzip2, cmake, gettext, libc6-dev, make,
xz-utils, zstd), everything else is pinned by hash. The C compiler (Clang) comes
from the Zig programming language, there is a Rust toolchain and Python is used
for build scripts, otherwise the aspiration is to only have source dependencies.

## Differences from regular Git

Git is built without Perl (to avoid pulling in an entire additional programming
language). The following commands are unavailable.

- `git send-email` and `git svn`
- CVS commands (`git cvsimport`, `git cvsexportcommit`, and `git cvsserver`)
- ARCH commands (`git archimport`)
- `git instaweb`, the Gitweb interface, and the bundled Git Perl modules

Otherwise, the builds are highly compatible and pass the Git test suite.

## Building archives and wheels

Builds run on a Linux x86-64 host and cross-compile from there.

```sh
docker build -o dist .
```

The toolchain runs on Linux x86-64. There is also a Python script to build
without docker using the same pinned toolchains. Its builds are identical as
long as the host build tools are close enough. For example, I could build the
identical archives on Fedora 45 with
`binutils bzip2 cmake diffutils gettext glibc-devel make tar xz zstd` installed,
even though their versioned differed from Ubuntu 26.04.

```sh
uv run src/build-local.py
```

You can also rebuild the wheels from existing archives.

```sh
uv run src/build-wheels.py
```

Packing the wheels uses `readelf`, if available, to verify their manylinux tags.

## Platform support

| OS      | x86-64                  | ARM64                    |
| ------- | ----------------------- | ------------------------ |
| Linux   | `manylinux_2_28_x86_64` | `manylinux_2_28_aarch64` |
| macOS   | `macosx_15_0_x86_64`    | `macosx_15_0_arm64`      |
| Windows | `win_amd64`             | `win_arm64`              |

We target glibc 2.28 for Linux and statically link third-party libraries,
including the HTTPS stack, while using the system certificate store. Windows Git
uses a POSIX `sh.exe` on PATH for shell commands.

Git LFS is not included.

## Wheels

Installing an `astral-dev-toolchain-git` wheel puts the native Git executable on
the Python environment's executable path.

```text
astral_dev_toolchain_git-<version>-py3-none-manylinux_2_28_x86_64.whl
├── astral_dev_toolchain_git-<version>.data/
│   ├── scripts/               Installed in bin/ or Scripts/
│   │   ├── git                git.exe on Windows
│   │   ├── git-receive-pack
│   │   └── …
│   └── data/                  Installed relative to the environment root
│       ├── libexec/git-core/  Git helpers, including git-remote-https
│       └── share/             Templates, locale data and other resources
└── astral_dev_toolchain_git-<version>.dist-info/
    ├── METADATA
    ├── WHEEL
    └── RECORD
```

Usually, `.data/data` is a bad idea, and you shouldn't use it, but in this case
it's the only way to make the wheels work without paying the overhead for a
Python launcher on each call (which can be more than the entire command
otherwise takes).

The Windows wheels omit legacy dashed aliases inside `libexec/git-core/` when
they hardlink to the standalone Git executable. Those builtins remain available
through `git <command>`.

## Git Test Suite

Running the test suite requires Perl's `prove` and Linux x86-64. (There is also
a smoke tests running on all platforms).

```sh
docker buildx build --target linux-amd64-test-harness -o dist/test-harness .
uv run src/run-git-test-suite.py
```

For an extracted archive or an installed wheel, pass the installation directory
with `--build`.

CI skips `t5563.18` because of a bug in the upstream test suite. Its SPNEGO
prerequisite checks the host's `curl`, not the packaged curl.

## Attribution

The Git logo is adapted from Jason Long’s
[original artwork](https://git-scm.com/community/logos)
([CC BY 3.0 Unported](https://creativecommons.org/licenses/by/3.0/)).

## License

The build and packaging code in this repository is licensed under either of

- Apache License, Version 2.0, ([LICENSE-APACHE](LICENSE-APACHE) or
  <https://www.apache.org/licenses/LICENSE-2.0>)
- MIT license ([LICENSE-MIT](LICENSE-MIT) or
  <https://opensource.org/licenses/MIT>)

at your option.

Unless you explicitly state otherwise, any contribution intentionally submitted
for inclusion in git-build by you, as defined in the Apache-2.0 license, shall
be dually licensed as above, without any additional terms or conditions.

The Git binaries in the archives and wheels are licensed under the
[GNU General Public License, version 2 only](https://github.com/git/git/blob/master/COPYING).
The libraries they use depend on the platform and have their own licenses.

| Library                 | Upstream license                      |
| ----------------------- | ------------------------------------- |
| Expat, nghttp2          | MIT                                   |
| libcurl                 | curl license                          |
| GNU libiconv            | LGPL 2.1 or later                     |
| LLVM libunwind          | Apache 2.0 with LLVM exceptions       |
| Mbed TLS, TF-PSA-Crypto | Apache 2.0 or GPL 2.0 (or later)      |
| PCRE2                   | BSD 3-Clause with the PCRE2 exception |
| Rust standard library   | MIT or Apache 2.0                     |
| zlib                    | zlib license                          |

You can find Git's license and the bundled dependency notices in
`share/doc/git/licenses/` in each archive. Wheels also include them in
`.dist-info/licenses/`.
