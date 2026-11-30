from pathlib import Path

# macOS Sequoia provides the system PCRE2 dylib used by Git.
MACOS_DEPLOYMENT_TARGET = "15.0"
LICENSE_DIR = "share/doc/git/licenses"


def patch_runtime_prefix(source: Path, platform: str) -> None:
    """Patch how Git finds its install prefix from its executable path.

    With RUNTIME_PREFIX, Git strips bin/ from its executable's directory to find
    libexec/git-core and share/. Wheel installs need two adjustments: On Windows, the
    executable is in Scripts/. On macOS, the executable path that Git reads is not
    resolved, so a symlink to Git, as uv tool creates, gives the symlink's prefix.
    """
    exec_cmd = source.joinpath("exec-cmd.c")
    code = exec_cmd.read_text(encoding="utf-8")
    if platform == "windows":
        # Windows wheel installs put git.exe in Scripts/ alongside bin/'s prefix.
        original = (
            "\t    !(prefix = strip_path_suffix(executable_dirname, BINDIR)) &&\n"
        )
        replacement = original + original.replace("BINDIR", '"Scripts"')
    elif platform == "macos":
        # uv tool exposes Git through a symlink. Find the actual install prefix.
        trace = (
            '\t\t\t"trace: resolved executable path from Darwin stack: %s\\n",\n'
            "\t\t\tpath);\n"
        )
        original = trace + "\t\tstrbuf_addstr(buf, path);\n\t\treturn 0;\n"
        replacement = trace + "\t\treturn strbuf_realpath(buf, path, 0) ? 0 : -1;\n"
    else:
        raise ValueError(f"No runtime prefix patch for {platform}")
    if code.count(original) != 1:
        raise ValueError(f"Git's {platform} executable lookup has changed")
    exec_cmd.write_text(code.replace(original, replacement), encoding="utf-8")
