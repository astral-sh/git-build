#!/usr/bin/env python3.15
import argparse
import os
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

GIT_EXECUTABLES = ("bin/git", "bin/git.exe", "Scripts/git.exe")
# Where the Readme exports the linux-amd64-test-harness stage of the Dockerfile.
HARNESS = Path(__file__).parent.parent.joinpath("dist", "test-harness")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run Git's upstream shell tests against a packaged build."
    )
    parser.add_argument(
        "--build",
        type=Path,
        default=HARNESS,
        help="release archive, directory containing one release archive, or installation directory",
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=HARNESS.joinpath("git-source"),
        help="matching Git source tree with a built test harness",
    )
    parser.add_argument(
        "tests", nargs="*", help="test filenames from the source's t/ directory"
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=os.process_cpu_count() or 1,
        help="parallel jobs (default: available CPU count)",
    )
    args = parser.parse_intermixed_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")

    build = args.build.resolve()
    if build.is_dir() and not any(
        build.joinpath(name).is_file() for name in GIT_EXECUTABLES
    ):
        archives = [path for path in build.glob("git-*.tar.zst") if path.is_file()]
        if len(archives) > 1:
            parser.error(f"multiple Git archives in {build}. Pass an archive path.")
        if archives:
            build = archives[0]
    if build.is_file():
        with TemporaryDirectory(prefix="git-build-") as staging:
            prefix = Path(staging).resolve()
            with tarfile.open(build) as archive:
                archive.extractall(prefix)
            return run_tests(prefix, args, parser)
    return run_tests(build, args, parser)


def run_tests(
    prefix: Path, args: argparse.Namespace, parser: argparse.ArgumentParser
) -> int:
    for executable in GIT_EXECUTABLES:
        git = prefix.joinpath(executable)
        if git.is_file():
            break
    else:
        parser.error(f"no Git installation found in {prefix}")
    # Upstream expands GIT_TEST_INSTALLED unquoted when looking up Git's exec path.
    if any(c in str(git.parent) for c in " \t\n"):
        parser.error("the path to the installed Git must be free of whitespace")

    source = args.source.resolve()
    tests_dir = source.joinpath("t")
    available_tests = sorted(
        path.name for path in tests_dir.glob("t[0-9][0-9][0-9][0-9]-*.sh")
    )
    if os.name == "nt":
        # Like Git's Windows CI, use file size to estimate runtime so the longest
        # scripts can overlap with the rest of the suite.
        available_tests.sort(
            key=lambda name: tests_dir.joinpath(name).stat().st_size, reverse=True
        )
    if not available_tests:
        parser.error(f"no Git shell tests found in {tests_dir}")
    suffix = git.suffix
    source_git = source.joinpath(git.name)
    if not all(
        path.is_file()
        for path in (
            source_git,
            source.joinpath("GIT-BUILD-OPTIONS"),
            tests_dir.joinpath("helper", f"test-tool{suffix}"),
        )
    ):
        parser.error(f"build Git's test harness in {source} with make first")
    for name in args.tests:
        if name not in available_tests:
            parser.error(f"unknown test: {name}")

    env = os.environ.copy()
    # Prevent inherited overrides from redirecting the harness or Git's helpers.
    for name in (
        "GIT_BUILD_DIR",
        "GIT_EXEC_PATH",
        "GIT_TEST_EXEC_PATH",
        "TEST_DIRECTORY",
        "TEST_OUTPUT_DIRECTORY_OVERRIDE",
    ):
        env.pop(name, None)
    version = subprocess.check_output([git, "version"], env=env, text=True).strip()
    # Avoid a network lookup during the version check. The uninstalled binary
    # can resolve its system config to //etc/gitconfig, a UNC path on Windows.
    source_version = subprocess.check_output(
        [source_git, "version"], env=dict(env, GIT_CONFIG_NOSYSTEM="1"), text=True
    ).strip()
    if version != source_version:
        parser.error(
            f"installed build reports {version}, but the source reports {source_version}"
        )

    output_dir = Path(mkdtemp(prefix="git-test-")).resolve()
    print(f"Testing {git} ({version}) with {source}", flush=True)
    print(f"Test logs and failed repositories: {output_dir}", flush=True)
    env["GIT_TEST_INSTALLED"] = str(git.parent)
    env["TEST_OUTPUT_DIRECTORY"] = str(output_dir)
    command = [
        "prove",
        # Ignore local prove settings so the runner controls test selection and execution.
        "--norc",
        "--timer",
        "--jobs",
        str(args.jobs),
        "--exec",
        "sh",
        *(args.tests or available_tests),
        # Arguments after :: go to each test. Keep verbose logs out of the TAP stream.
        "::",
        "--verbose-log",
    ]
    if os.name == "nt":
        # We run the installed Git directly, so t0213 must omit the wrapper's
        # sh.exe from its expected process ancestry.
        command.append("--no-bin-wrappers")
        # MSYS sh understands prove's Perl shebang. The harness needs MSYS paths
        # because it uses ':' to separate PATH entries and '/' to identify
        # absolute paths to test repositories.
        command = [
            "sh",
            "-c",
            (
                'GIT_TEST_INSTALLED=$(cygpath -u "$GIT_TEST_INSTALLED") && '
                'TEST_OUTPUT_DIRECTORY=$(cygpath -u "$TEST_OUTPUT_DIRECTORY") && '
                'exec "$@"'
            ),
            "sh",
            *command,
        ]
    return subprocess.run(command, cwd=tests_dir, env=env, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
