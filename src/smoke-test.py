#!/usr/bin/env python3.15
import argparse
import os
import subprocess
import tarfile
import venv
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke_test(prefix: Path, bin_dir: Path) -> None:
    if os.name == "nt":
        git = bin_dir.joinpath("git.exe")
    else:
        git = bin_dir.joinpath("git")

    # Wheels omit hardlinked builtins in libexec/git-core. Give helpers the
    # packaged Git on PATH, including on runners that have Git installed.
    path = os.environ.get("PATH")
    env = os.environ | {
        "PATH": f"{bin_dir}{os.pathsep}{path}" if path else str(bin_dir)
    }

    subprocess.check_call([git, "--version"], env=env)
    exec_path = Path(
        subprocess.check_output([git, "--exec-path"], text=True, env=env).strip()
    )
    expected_exec_path = prefix.joinpath("libexec", "git-core")
    if exec_path != expected_exec_path:
        raise RuntimeError(f"Expected exec-path {expected_exec_path}, got {exec_path}")

    # Check the installed stub directly: Windows need not have a shell to run it.
    send_email = exec_path.joinpath("git-send-email")
    if b"NO_PERL=" not in send_email.read_bytes():
        raise RuntimeError(f"Expected Git's no-Perl stub at {send_email}")
    perl_modules = prefix.joinpath("share", "perl5")
    if perl_modules.exists():
        raise RuntimeError(f"Unexpected packaged Perl modules at {perl_modules}")

    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        repo = work.joinpath("repo")
        subprocess.check_call([git, "init", repo], env=env)
        # Set an author identity so commits succeed without global Git config.
        commit_command = [
            git,
            "-C",
            repo,
            "-c",
            "user.name=CI",
            "-c",
            "user.email=ci@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "smoke",
        ]
        subprocess.check_call(commit_command, env=env)

        clone = work.joinpath("clone")
        # Exercise the packaged HTTPS helper against uv's Git fixture.
        clone_command = [
            git,
            "clone",
            "https://github.com/astral-sh/uv-dynamic-requires-python-test.git",
            clone,
        ]
        subprocess.check_call(clone_command, env=env)
        pyproject = clone.joinpath("static", "pyproject.toml")
        if not pyproject.is_file():
            raise RuntimeError(f"Missing cloned file: {pyproject}")


def smoke_test_distributions(dist: Path, target: str) -> None:
    archive_suffix = f"-{target}.tar.zst"
    archives = sorted(dist.glob(f"git-*{archive_suffix}"))
    if len(archives) != 1:
        raise RuntimeError(f"Expected one {target} archive in {dist}, found {archives}")
    archive = archives[0]
    version = archive.name.removeprefix("git-").removesuffix(archive_suffix)

    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        archive_dir = work.joinpath("archive")
        with tarfile.open(archive, "r:zst") as tar:
            tar.extractall(archive_dir, filter="data")
        smoke_test(archive_dir, archive_dir.joinpath("bin"))

        wheel_dir = work.joinpath("wheel")
        venv.create(wheel_dir, with_pip=True)
        if os.name == "nt":
            bin_dir = wheel_dir.joinpath("Scripts")
            python = bin_dir.joinpath("python.exe")
        else:
            bin_dir = wheel_dir.joinpath("bin")
            python = bin_dir.joinpath("python")
        # The native interpreter selects the compatible wheel from the build.
        subprocess.check_call(
            [
                python,
                "-m",
                "pip",
                "--isolated",
                "install",
                "--no-index",
                "--no-deps",
                "--find-links",
                dist,
                f"astral-dev-toolchain-git=={version}",
            ]
        )
        smoke_test(wheel_dir, bin_dir)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "path", type=Path, help="Install prefix or distribution directory"
    )
    parser.add_argument("--target", help="Test the archive and wheel for this target")
    args = parser.parse_args()
    # Git resolves symlinks in its executable path before deriving the prefix.
    path = args.path.resolve()
    if args.target:
        smoke_test_distributions(path, args.target)
    elif os.name == "nt" and path.joinpath("Scripts", "git.exe").is_file():
        smoke_test(path, path.joinpath("Scripts"))
    else:
        smoke_test(path, path.joinpath("bin"))


if __name__ == "__main__":
    main()
