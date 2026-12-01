"""Compare Python's default Windows temp directory with RUNNER_TEMP on one VM."""

import os
import re
import subprocess
import sys
from pathlib import Path
from statistics import mean

tests = Path("git-source", "t")
driver = Path("src", "run-git-test-suite.py")
(archive,) = Path("dist").glob("git-*-windows-amd64.tar.zst")
locations = {
    "default": Path(os.environ["LOCALAPPDATA"]).joinpath("Temp").resolve(),
    "runner": Path(os.environ["RUNNER_TEMP"]).resolve(),
}

# Keep complete test bodies from the packaged source. Exercise repeated
# three-repository setup through the first status comparisons in t1092.
sparse = tests.joinpath("t1092-sparse-checkout-compatibility.sh").read_text("utf-8")
sparse = sparse[: sparse.index("test_expect_success 'status with diff in unexpanded")]

# Run the initial fixture creation and first commits, then one iteration of
# the checkout matrix (seven configurations, each with twelve checks).
crlf = tests.joinpath("t0027-auto-crlf.sh").read_text("utf-8")
start = crlf.index("# -text overrides core.autocrlf")
end = crlf.index("\n\t\tdone", start)
crlf = (
    crlf[: crlf.index("test_expect_success 'commit files attr=auto'")]
    + "id=\nceol=lf\ncrlf=true\n"
    + crlf[start:end]
)

cases = {
    "t1092-drive-probe.sh": (sparse, 5),
    "t0027-drive-probe.sh": (crlf, 87),
}
times = {name: {key: [] for key in locations} for name in cases}


def measure(key):
    root = locations[key]
    print(f"Testing {key} temp directory {root}", flush=True)
    result = subprocess.run(
        [
            sys.executable,
            driver,
            "--source",
            "git-source",
            "--build",
            archive,
            "-j2",
            *cases,
        ],
        env=dict(os.environ, TMPDIR=str(root)),
        check=False,
        text=True,
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    print(result.stdout, end="", flush=True)
    result.check_returncode()
    git = Path(
        re.search(r"^Testing (.+?) \(git version", result.stdout, re.MULTILINE)[1]
    )
    logs = Path(
        re.search(
            r"^Test logs and failed repositories: (.+)", result.stdout, re.MULTILINE
        )[1]
    )
    if not git.is_relative_to(root) or not logs.is_relative_to(root):
        raise RuntimeError(f"Expected both Git and test results under {root}")
    for name, (_, count) in cases.items():
        tap = logs.joinpath("test-results", Path(name).with_suffix(".out")).read_text(
            "utf-8", errors="replace"
        )
        passed = re.findall(r"^ok (\d+) - ", tap, re.MULTILINE)
        if list(map(int, passed)) != list(range(1, count + 1)):
            raise RuntimeError(
                f"{name} expected {count} passing assertions, saw {passed}"
            )
        match = re.search(
            re.escape(name) + r" \.+ ok\s+([\d.]+) (ms|s)\b", result.stdout
        )
        if not match:
            raise RuntimeError(f"Missing prove timer for {name}")
        duration = float(match[1])
        if match[2] == "ms":
            duration /= 1000
        times[name][key].append(duration)


if os.name == "nt" and locations["default"].drive == locations["runner"].drive:
    raise RuntimeError(f"Expected distinct drives, got {locations}")

try:
    for name, (body, _) in cases.items():
        tests.joinpath(name).write_bytes((body + "\ntest_done\n").encode())
    for key in ("default", "runner", "runner", "default"):
        measure(key)
finally:
    for name in cases:
        tests.joinpath(name).unlink(missing_ok=True)

for name, t in times.items():
    delta = mean(t["runner"]) / mean(t["default"]) - 1
    print(f"{name} elapsed seconds {t}, RUNNER_TEMP changes mean time by {delta:+.1%}")
