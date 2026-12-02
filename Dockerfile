# Builds Git for Linux, macOS, and Windows on amd64 and arm64.
# The pinned Zig, Rust, and Python toolchains run on Linux amd64.

# Build environment and prebuilt toolchains.
ARG UBUNTU_VERSION=26.04
ARG UBUNTU_IMAGE_SHA256=d66b366dac61b575bee2aef07e9c26e8070096fbe84a3d4d3eb0da069b5d76db
ARG UBUNTU_SNAPSHOT=20261120T000000Z
ARG CA_CERTIFICATES_VERSION=20260816ubuntu0.26.04.2
ARG CA_CERTIFICATES_SHA256=a7e3bf769aec16ba21ca39cba180d6d311dafcbae68346a05f137c5cc26c9ca6

ARG ZIG_VERSION=0.17.1
ARG ZIG_SHA256=3581863e3cbcfd0fce0efc682ce7e9e93da96668a977791d356a26d2a7e9b17a
ARG RUST_VERSION=1.100.0
ARG RUST_SHA256=98ee6bec240e1cfe944f17e7092412dc5ef6e008484bb668c6936d35a7d15acd
ARG RUST_SRC_SHA256=107afa7819b500c573b21a160b08f1a20bc2dfd99550717e1ffbbdb09da7ec6e
ARG RUST_STD_LINUX_ARM64_SHA256=c73f62fbe5d837f9807ed9e0076575dd8d3475c79af2b30e3570d328e6713f8f
ARG RUST_STD_MACOS_AMD64_SHA256=1cc179e8e58af18b6fcfc095065a75fb6ed9afb9e33dc7fd596551cf755efe9f
ARG RUST_STD_MACOS_ARM64_SHA256=9345645b6f56eea28bf8cc2c0f628a61d507a688f91c1bec5ae6bfad216a16c7
ARG RUST_STD_WINDOWS_AMD64_SHA256=5e63b95c73bd783864b4350792c27292d67aab8e3033bf49381d0e55ef4384cf
ARG RUST_STD_WINDOWS_ARM64_SHA256=eec5ef64f34ff96f286349a7dc0add7c946a4a69cb02a960dd6016996c600d5f
ARG PYTHON_VERSION=3.15.2
ARG PYTHON_BUILD=20261123
ARG PYTHON_SHA256=c13943cea39c918690c07067d30a44d7525fc630525e618548f2262b712511bf

ARG MACOS_SDK_VERSION=26.1
ARG MACOS_SDK_SHA256=beee7212d265a6d2867d0236cc069314b38d5fb3486a6515734e76fa210c784c
ARG MACOS_SDK_DARWIN_RELEASE=25.1.0

# Git and its source dependencies.
ARG GIT_VERSION=2.56.1
ARG GIT_SHA256=f0b0bf89264b9bd2e1c640363e7529643989da76281600473c50745cd34a607f
ARG PCRE2_VERSION=10.49
ARG PCRE2_SHA256=53c156e1ba416a20da8e65395daa132da0d80e76910424caca3fcdae7831d384
ARG ZLIB_VERSION=1.4
ARG ZLIB_SHA256=4f11c512053d7bab8d9e9b89bde3575add3e4c50a383b42ef6cb837035fc5a7c
ARG EXPAT_VERSION=2.11.0
ARG EXPAT_SHA256=61e7614b602201c28a189dafee78f5bceaee192bbde46a930752ff09cf5542fa
ARG CURL_VERSION=8.23.0
ARG CURL_SHA256=8dadd7d2536a314f982ad05a651b713f426bf7d02cc2c76cffb9796f2218e6c5
ARG LIBICONV_VERSION=1.19.1
ARG LIBICONV_SHA256=9a06844846d664d7122161700c10a64480d7c7bcead3091925a785b38c91edab
ARG MBEDTLS_VERSION=4.3.0
ARG MBEDTLS_SHA256=1c87cba094cb40f097ebe0eba440a74939b71dab4e1d0d566bc90749ff381d18
ARG NGHTTP2_VERSION=1.71.0
ARG NGHTTP2_SHA256=c0f55121d88650e4b9227aec28cebaf664d2417ca60fe70be0f8d38829f52116

# Vary the source directory during reproducibility checks without changing the install prefix.
ARG SOURCE_PATH=/build/git

FROM --platform=linux/amd64 ubuntu:${UBUNTU_VERSION}@sha256:${UBUNTU_IMAGE_SHA256} AS toolchain_amd64

ARG UBUNTU_SNAPSHOT
ARG CA_CERTIFICATES_VERSION
ARG CA_CERTIFICATES_SHA256

ADD --checksum=sha256:${CA_CERTIFICATES_SHA256} \
    https://snapshot.ubuntu.com/ubuntu/${UBUNTU_SNAPSHOT}/pool/main/c/ca-certificates/ca-certificates_${CA_CERTIFICATES_VERSION}_all.deb /tmp/ca-certificates.deb

# Seed APT's HTTPS trust from the pinned CA package.
RUN set -eu; \
    dpkg-deb -x /tmp/ca-certificates.deb /tmp/ca-bootstrap; \
    cat /tmp/ca-bootstrap/usr/share/ca-certificates/mozilla/*.crt > /tmp/snapshot-ca.crt; \
    apt_ca='Acquire::https::CAInfo=/tmp/snapshot-ca.crt'; \
    # Use the snapshot directly so APT needs no live mirror for discovery.
    # Allow the pinned, signed index to be reused after its normal expiry date.
    sed -i -e "s|^URIs:.*|URIs: https://snapshot.ubuntu.com/ubuntu/${UBUNTU_SNAPSHOT}/|" \
        -e '/^Signed-By:/a Check-Valid-Until: no' /etc/apt/sources.list.d/ubuntu.sources; \
    # Give transient snapshot errors more retries per file than APT's default of three.
    apt_retries='Acquire::Retries=6'; \
    # Abort on any index fetch error so installs cannot proceed with a partial index set.
    apt-get -o "$apt_ca" -o "$apt_retries" update --error-on=any; \
    # Keep optional recommended packages out of the pinned build environment.
    DEBIAN_FRONTEND=noninteractive apt-get -o "$apt_ca" -o "$apt_retries" install -y --no-install-recommends \
        binutils bzip2 cmake gettext libc6-dev make ninja-build xz-utils zstd; \
    rm -rf /var/lib/apt/lists/* /tmp/ca-bootstrap /tmp/ca-certificates.deb /tmp/snapshot-ca.crt

ARG ZIG_VERSION
ARG ZIG_SHA256
ARG RUST_VERSION
ARG RUST_SHA256
ARG GIT_VERSION
ARG GIT_SHA256
ARG PCRE2_VERSION
ARG PCRE2_SHA256
ARG PYTHON_VERSION
ARG PYTHON_BUILD
ARG PYTHON_SHA256

ADD --checksum=sha256:${ZIG_SHA256} \
    https://ziglang.org/download/${ZIG_VERSION}/zig-x86_64-linux-${ZIG_VERSION}.tar.xz /build/inputs/zig.tar.xz
ADD --checksum=sha256:${RUST_SHA256} \
    https://static.rust-lang.org/dist/rust-${RUST_VERSION}-x86_64-unknown-linux-gnu.tar.xz /build/inputs/rust.tar.xz
ADD --checksum=sha256:${GIT_SHA256} \
    https://mirrors.edge.kernel.org/pub/software/scm/git/git-${GIT_VERSION}.tar.xz /build/inputs/git.tar.xz
ADD --checksum=sha256:${PCRE2_SHA256} \
    https://github.com/PCRE2Project/pcre2/releases/download/pcre2-${PCRE2_VERSION}/pcre2-${PCRE2_VERSION}.tar.bz2 /build/inputs/pcre2.tar.bz2
ADD --checksum=sha256:${PYTHON_SHA256} \
    https://github.com/astral-sh/python-build-standalone/releases/download/${PYTHON_BUILD}/cpython-${PYTHON_VERSION}%2B${PYTHON_BUILD}-x86_64-unknown-linux-gnu-install_only.tar.gz /build/inputs/python.tar.gz

# Install only rustc, Cargo, and the host standard library.
# Use --disable-ldconfig to skip refreshing the system loader cache.
RUN --network=none set -eu; \
    mkdir -p /build/toolchain/zig /build/toolchain/python /tmp/rust; \
    tar -xf /build/inputs/zig.tar.xz --strip-components=1 -C /build/toolchain/zig; \
    tar -xf /build/inputs/python.tar.gz --strip-components=1 -C /build/toolchain/python; \
    tar -xf /build/inputs/rust.tar.xz --strip-components=1 -C /tmp/rust; \
    /tmp/rust/install.sh --prefix=/build/toolchain/rust --disable-ldconfig \
        --components=rustc,rust-std-x86_64-unknown-linux-gnu,cargo; \
    rm -rf /tmp/rust

# Fix locale and timezone for generated files. Fail promptly on missing Cargo inputs.
ENV PATH=/build/toolchain/python/bin:/build/toolchain/rust/bin:$PATH LC_ALL=C TZ=UTC CARGO_NET_OFFLINE=true
COPY src/build_config.py src/linux_abi.py /tools/

FROM toolchain_amd64 AS cross-inputs
COPY src/build-cross.py /tools/
ARG SOURCE_PATH
# Allow callers to cap build parallelism. The script otherwise uses the available CPU count.
ARG BUILD_JOBS

FROM cross-inputs AS curl-inputs

ARG ZLIB_VERSION
ARG ZLIB_SHA256
ARG EXPAT_VERSION
ARG EXPAT_SHA256
ARG CURL_VERSION
ARG CURL_SHA256

ADD --checksum=sha256:${ZLIB_SHA256} \
    https://zlib.net/zlib-${ZLIB_VERSION}.tar.xz /build/inputs/zlib.tar.xz
ADD --checksum=sha256:${EXPAT_SHA256} \
    https://github.com/libexpat/libexpat/releases/download/R_${EXPAT_VERSION//./_}/expat-${EXPAT_VERSION}.tar.xz /build/inputs/expat.tar.xz
ADD --checksum=sha256:${CURL_SHA256} \
    https://curl.se/download/curl-${CURL_VERSION}.tar.xz /build/inputs/curl.tar.xz

FROM curl-inputs AS windows-toolchain
ARG LIBICONV_VERSION
ARG LIBICONV_SHA256
ADD --checksum=sha256:${LIBICONV_SHA256} \
    https://ftp.gnu.org/pub/gnu/libiconv/libiconv-${LIBICONV_VERSION}.tar.gz /build/inputs/libiconv.tar.gz

FROM windows-toolchain AS windows-amd64-build
ARG RUST_STD_WINDOWS_AMD64_SHA256
ADD --checksum=sha256:${RUST_STD_WINDOWS_AMD64_SHA256} \
    https://static.rust-lang.org/dist/rust-std-${RUST_VERSION}-x86_64-pc-windows-gnullvm.tar.xz /build/inputs/rust-std.tar.xz
# Compile with networking disabled after the declared inputs have been fetched.
# Keep the cached layer small. CI only needs the release archive and the packed harness.
RUN --network=none /build/toolchain/python/bin/python3 /tools/build-cross.py \
    --build-dir /build --test-harness-dir /build/harnesses windows-amd64 && \
    rm -rf /build/work /build/stage /build/target-libs /root/.cache/zig "$SOURCE_PATH"

FROM windows-toolchain AS windows-arm64-build
ARG RUST_STD_WINDOWS_ARM64_SHA256
ADD --checksum=sha256:${RUST_STD_WINDOWS_ARM64_SHA256} \
    https://static.rust-lang.org/dist/rust-std-${RUST_VERSION}-aarch64-pc-windows-gnullvm.tar.xz /build/inputs/rust-std.tar.xz
RUN --network=none /build/toolchain/python/bin/python3 /tools/build-cross.py \
    --build-dir /build --test-harness-dir /build/harnesses windows-arm64 && \
    rm -rf /build/work /build/stage /build/target-libs /root/.cache/zig "$SOURCE_PATH"

FROM scratch AS macos-sdk
ARG MACOS_SDK_VERSION
ARG MACOS_SDK_SHA256
ADD --checksum=sha256:${MACOS_SDK_SHA256} \
    https://github.com/joseluisq/macosx-sdks/releases/download/${MACOS_SDK_VERSION}/MacOSX${MACOS_SDK_VERSION}.sdk.tar.xz /sdk.tar.xz

FROM cross-inputs AS macos-toolchain
# Mount the pinned SDK archive for extraction without a separate copy layer.
RUN --network=none --mount=from=macos-sdk,source=/sdk.tar.xz,target=/sdk.tar.xz \
    mkdir -p /build/toolchain/macos-sdk && tar -xf /sdk.tar.xz --strip-components=1 -C /build/toolchain/macos-sdk
ARG MACOS_SDK_DARWIN_RELEASE

FROM macos-toolchain AS macos-amd64-build
ARG RUST_STD_MACOS_AMD64_SHA256
ADD --checksum=sha256:${RUST_STD_MACOS_AMD64_SHA256} \
    https://static.rust-lang.org/dist/rust-std-${RUST_VERSION}-x86_64-apple-darwin.tar.xz /build/inputs/rust-std.tar.xz
RUN --network=none /build/toolchain/python/bin/python3 /tools/build-cross.py \
    --build-dir /build --test-harness-dir /build/harnesses macos-amd64 && \
    rm -rf /build/work /build/stage /build/target-libs /root/.cache/zig "$SOURCE_PATH"

FROM macos-toolchain AS macos-arm64-build
ARG RUST_STD_MACOS_ARM64_SHA256
ADD --checksum=sha256:${RUST_STD_MACOS_ARM64_SHA256} \
    https://static.rust-lang.org/dist/rust-std-${RUST_VERSION}-aarch64-apple-darwin.tar.xz /build/inputs/rust-std.tar.xz
RUN --network=none /build/toolchain/python/bin/python3 /tools/build-cross.py \
    --build-dir /build --test-harness-dir /build/harnesses macos-arm64 && \
    rm -rf /build/work /build/stage /build/target-libs /root/.cache/zig "$SOURCE_PATH"

FROM curl-inputs AS linux-toolchain
ARG MBEDTLS_VERSION
ARG MBEDTLS_SHA256
ARG NGHTTP2_VERSION
ARG NGHTTP2_SHA256
ADD --checksum=sha256:${MBEDTLS_SHA256} \
    https://github.com/Mbed-TLS/mbedtls/releases/download/mbedtls-${MBEDTLS_VERSION}/mbedtls-${MBEDTLS_VERSION}.tar.bz2 /build/inputs/mbedtls.tar.bz2
ADD --checksum=sha256:${NGHTTP2_SHA256} \
    https://github.com/nghttp2/nghttp2/releases/download/v${NGHTTP2_VERSION}/nghttp2-${NGHTTP2_VERSION}.tar.xz /build/inputs/nghttp2.tar.xz

FROM linux-toolchain AS linux-arm64-build
ARG RUST_STD_LINUX_ARM64_SHA256
ADD --checksum=sha256:${RUST_STD_LINUX_ARM64_SHA256} \
    https://static.rust-lang.org/dist/rust-std-${RUST_VERSION}-aarch64-unknown-linux-gnu.tar.xz /build/inputs/rust-std.tar.xz
RUN --network=none /build/toolchain/python/bin/python3 /tools/build-cross.py \
    --build-dir /build --test-harness-dir /build/harnesses linux-arm64 && \
    rm -rf /build/work /build/stage /build/target-libs /root/.cache/zig "$SOURCE_PATH"

FROM linux-toolchain AS linux-amd64-build
RUN --network=none /build/toolchain/python/bin/python3 /tools/build-cross.py \
    --build-dir /build --test-harness-dir /build/harnesses linux-amd64 && \
    rm -rf /build/work /build/stage /build/target-libs /root/.cache/zig "$SOURCE_PATH"

FROM scratch AS test-harnesses
COPY --from=linux-amd64-build /build/harnesses/ /
COPY --from=linux-arm64-build /build/harnesses/ /
COPY --from=macos-amd64-build /build/harnesses/ /
COPY --from=macos-arm64-build /build/harnesses/ /
COPY --from=windows-amd64-build /build/harnesses/ /
COPY --from=windows-arm64-build /build/harnesses/ /

# The local test runner expects an unpacked source tree alongside the archive.
FROM linux-amd64-build AS linux-amd64-relocatable-source
RUN --network=none mkdir /git-source && tar -xf /build/harnesses/linux-amd64.tar.zst -C /git-source

FROM scratch AS linux-amd64-archive
COPY --from=linux-amd64-build /build/out/ /

FROM linux-amd64-archive AS linux-amd64-test-harness
COPY --from=linux-amd64-relocatable-source /git-source/ /git-source/

FROM linux-amd64-archive AS archives
COPY --from=linux-arm64-build /build/out/ /
COPY --from=macos-amd64-build /build/out/ /
COPY --from=macos-arm64-build /build/out/ /
COPY --from=windows-amd64-build /build/out/ /
COPY --from=windows-arm64-build /build/out/ /

FROM toolchain_amd64 AS wheels
COPY src/build-wheels.py /tools/
RUN --network=none --mount=from=archives,target=/archives \
    /build/toolchain/python/bin/python3 /tools/build-wheels.py --require-readelf --output-dir /out /archives/git-*.tar.zst

# Keep the upstream tarballs intact so build-local.py can check their pinned hashes.
# The macOS and Windows patches are applied by build-cross.py.
FROM linux-toolchain AS source-build
WORKDIR /git-${GIT_VERSION}-source
COPY Dockerfile LICENSE-APACHE LICENSE-MIT .python-version ./
COPY src/build-cross.py src/build-local.py src/build-wheels.py src/build_config.py src/linux_abi.py src/
COPY --from=windows-toolchain /build/inputs/libiconv.tar.gz sources/
# Git also links the Rust standard library and Zig's copy of LLVM libunwind.
ARG RUST_SRC_SHA256
ADD --checksum=sha256:${RUST_SRC_SHA256} \
    https://static.rust-lang.org/dist/rust-src-${RUST_VERSION}.tar.xz sources/rust-src.tar.xz
RUN --network=none set -eu; \
    cp /build/inputs/git.tar.xz /build/inputs/pcre2.tar.bz2 /build/inputs/zlib.tar.xz \
        /build/inputs/expat.tar.xz /build/inputs/curl.tar.xz /build/inputs/mbedtls.tar.bz2 \
        /build/inputs/nghttp2.tar.xz sources/; \
    cp -r /build/toolchain/zig/lib/libunwind sources/; \
    mkdir /out; \
    # Normalize checkout and download metadata for reproducible archives.
    tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --mode=u=rwX,go=rX \
        --zstd -cf "/out/git-${GIT_VERSION}-source.tar.zst" -C / "git-${GIT_VERSION}-source"

# Check the extracted archive with the bundled build script, without downloading anything.
RUN --network=none set -eu; \
    tar -xf "/out/git-${GIT_VERSION}-source.tar.zst" -C /tmp; \
    python3 "/tmp/git-${GIT_VERSION}-source/src/build-local.py" --check-sources

FROM scratch AS source-archive
COPY --from=source-build /out/ /

FROM scratch AS distributions
COPY --from=archives / /
COPY --from=wheels /out/ /
COPY --from=source-archive / /

FROM scratch AS ci
COPY --from=distributions / /dist/
COPY --from=test-harnesses / /harnesses/

# The default build exports only files intended for release.
FROM distributions AS release-assets
