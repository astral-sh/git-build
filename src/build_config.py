import re

# macOS Sequoia provides the system PCRE2 dylib used by Git.
MACOS_DEPLOYMENT_TARGET = "15.0"
LICENSE_DIR = "share/doc/git/licenses"


def archive_name(version: str, build_number: int, target: str) -> str:
    """Only number subsequent builds of the same Git release.

    >>> archive_name("2.55.1", 0, "linux-amd64")
    'git-2.55.1-linux-amd64.tar.zst'
    >>> archive_name("2.55.1", 1, "linux-amd64")
    'git-2.55.1-1-linux-amd64.tar.zst'
    """
    if build_number < 0:
        raise ValueError("GIT_BUILD_NUMBER must be non-negative")
    if build_number:
        version = f"{version}-{build_number}"
    return f"git-{version}-{target}.tar.zst"


def wheel_version_and_target(archive: str) -> tuple[str, str]:
    """Use the canonical Python post-release spelling in wheel filenames and metadata.

    >>> wheel_version_and_target("git-2.55.1-linux-amd64.tar.zst")
    ('2.55.1', 'linux-amd64')
    >>> wheel_version_and_target("git-2.55.1-1-linux-amd64.tar.zst")
    ('2.55.1.post1', 'linux-amd64')
    """
    match = re.fullmatch(
        r"git-(\d+\.\d+\.\d+(?:-[1-9]\d*)?)-([a-z]+-(?:amd64|arm64))\.tar\.zst", archive
    )
    if match is None:
        raise ValueError(f"Unsupported Git archive name: {archive}")
    return match[1].replace("-", ".post"), match[2]
