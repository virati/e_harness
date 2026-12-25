"""CLI entry point for `eh`."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .runtime import (
    MIN_NODE_VERSION,
    PACKAGE_NAME,
    auth_status,
    daemon_is_running,
    data_dir,
    detect_default_shell,
    detect_install_source,
    ensure_runtime,
    find_node,
    init_script_path,
    install_rc_hook,
    is_ephemeral_uvx,
    node_symlink_path,
    pi_cli_entry,
    pi_sdk_entry,
    rc_hook_installed,
    runtime_dir,
    sock_path,
    stop_daemon,
    uninstall_rc_hook,
    write_init_scripts,
)

HELP_TEXT = """\
e_harness (eh) — a shell-first LLM harness

Usage:
  eh                  launch your shell (zsh/bash) with the integration loaded
  eh install [opts]   install e_harness into your shell (one-line setup)
  eh login [args...]  run the bundled pi CLI to log in and pick a model
  eh doctor           check node, pi SDK, shell hook, auth, and daemon
  eh init [zsh|bash]  print shell init command (for `eval "$(eh init zsh)"`)
  eh stop             stop the background agent daemon
  eh log              print the path to this terminal's event log
  eh upgrade          upgrade e_harness via uv and refresh the runtime
  eh uninstall        remove the shell rc hook and stop the daemon

Inside the shell:
  \\ <question>        ask the READ-ONLY agent (read/grep/find/ls; cannot act)
  \\! <request>        ask the ACTING agent (bash/edit/write, each needs y/n)
  <text> + Alt-E      turn the line into a shell command (inserted, not run)
  Ctrl-]              open/return from a terminal branch (zsh + tmux)
"""


def _uv_tool_eh_bin() -> Path | None:
    uv = shutil.which("uv")
    if uv:
        try:
            tool_dir = subprocess.check_output(
                [uv, "tool", "dir"], text=True, stderr=subprocess.DEVNULL
            ).strip()
            if tool_dir:
                candidate = Path(tool_dir) / PACKAGE_NAME / "bin" / "eh"
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return candidate
        except Exception:
            pass
    found = shutil.which("eh")
    return Path(found) if found else None


def _self_install_uv_tool(editable: bool, forwarded_args: list[str]) -> int:
    """When invoked via ephemeral `uvx`, install permanently via `uv tool install`
    and hand off to the persistent `eh` binary so paths survive cache cleanup."""
    uv = shutil.which("uv")
    if not uv:
        print("e_harness: `uv` not found on PATH; cannot self-install persistently.", file=sys.stderr)
        return 1

    spec, is_git = detect_install_source()
    cmd = [uv, "tool", "install", "--force", "--reinstall-package", PACKAGE_NAME]
    if is_git:
        cmd.extend(["--refresh-package", PACKAGE_NAME])
    if editable and not is_git and Path(spec).exists():
        cmd.append("--editable")
    cmd.append(spec)

    print(f"Installing {PACKAGE_NAME} with uv ({spec})...")
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        return proc.returncode

    persistent_eh = _uv_tool_eh_bin()
    if not persistent_eh:
        print("e_harness: installed tool, but could not locate persistent `eh` binary.", file=sys.stderr)
        return 1

    handoff = [str(persistent_eh), "install", "--from-tool", *forwarded_args]
    return subprocess.call(handoff)


def _cmd_install(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="eh install", description="Install e_harness for your shell.")
    parser.add_argument(
        "--shell",
        choices=("auto", "zsh", "bash", "all"),
        default="auto",
        help="Which shell rc file to configure (default: auto-detect from $SHELL).",
    )
    parser.add_argument("--no-rc", action="store_true", help="Skip editing ~/.zshrc / ~/.bashrc.")
    parser.add_argument("--editable", action="store_true", help="Install local checkout in editable mode.")
    parser.add_argument("--force", action="store_true", help="Force reinstall of JS runtime dependencies.")
    parser.add_argument("--login", action="store_true", help="Launch `eh login` immediately after installing.")
    parser.add_argument("--from-tool", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if not args.from_tool and is_ephemeral_uvx():
        forward: list[str] = ["--shell", args.shell]
        if args.no_rc:
            forward.append("--no-rc")
        if args.force:
            forward.append("--force")
        if args.login:
            forward.append("--login")
        return _self_install_uv_tool(editable=args.editable, forwarded_args=forward)

    try:
        root, node_path, updated = ensure_runtime(force_deps=args.force)
    except Exception as exc:
        print(f"e_harness: {exc}", file=sys.stderr)
        return 1

    zsh_init, bash_init = write_init_scripts(root, node_path)

    if updated and daemon_is_running():
        stop_daemon()
        print("Stopped running daemon so the next turn uses the updated runtime.")

    shells: list[str]
    if args.shell == "all":
        shells = ["zsh", "bash"]
    elif args.shell == "auto":
        shells = [detect_default_shell()]
    else:
        shells = [args.shell]

    if not args.no_rc:
        for sh in shells:
            rc_path, status = install_rc_hook(sh)
            if status == "added":
                print(f"Added shell hook to {rc_path}")
            elif status == "updated":
                print(f"Updated shell hook in {rc_path}")
            elif status == "unchanged":
                print(f"Shell hook already present in {rc_path}")
            elif status == "manual":
                print(f"Existing manual e_harness line found in {rc_path} (left unchanged)")
    else:
        target = shells[0]
        _, already_hooked = rc_hook_installed(target)
        if not already_hooked:
            script = zsh_init if target == "zsh" else bash_init
            print(f"Skipped rc edit. Add this line to your shell config:\n  source {shlex.quote(str(script))}")

    if not shutil.which("eh"):
        print("Note: `eh` is not on your PATH yet. Run `uv tool update-shell` or add ~/.local/bin to PATH.")

    authed, auth_detail = auth_status()
    if args.login:
        return _cmd_login([])

    print("\ne_harness is installed.")
    if not authed:
        print("Next steps:")
        print("  1. Run `eh login` (inside pi: `/login` then `/model`), or export ANTHROPIC_API_KEY=...")
        print(f"  2. Reload your shell (`exec {shells[0]}`) and try: \\ hello")
    else:
        print(f"Provider auth detected ({auth_detail}).")
        print(f"Reload your shell (`exec {shells[0]}`) and try: \\ hello")
    return 0


def _cmd_uninstall(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="eh uninstall", description="Uninstall e_harness.")
    parser.add_argument(
        "--purge",
        action="store_true",
        help="Also delete the cached JS runtime and uninstall the uv tool (preserves terminal logs).",
    )
    args = parser.parse_args(argv)

    if stop_daemon():
        print("Stopped e_harness daemon.")

    for sh in ("zsh", "bash"):
        rc_path, removed = uninstall_rc_hook(sh)
        if removed:
            print(f"Removed e_harness hook from {rc_path}")

    for p in (init_script_path("zsh"), init_script_path("bash"), node_symlink_path()):
        try:
            if p.exists() or p.is_symlink():
                p.unlink()
        except OSError:
            pass

    if args.purge:
        rt = runtime_dir()
        if rt.exists():
            shutil.rmtree(rt, ignore_errors=True)
            print(f"Removed runtime directory {rt}")
        uv = shutil.which("uv")
        if uv:
            subprocess.run([uv, "tool", "uninstall", PACKAGE_NAME], check=False)

    print("e_harness uninstalled. Open a new shell to finish cleanup.")
    return 0


def _cmd_init(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="eh init", description="Print shell init command.")
    parser.add_argument("shell", nargs="?", choices=("zsh", "bash"), default=None)
    args = parser.parse_args(argv)
    shell = args.shell or detect_default_shell()

    try:
        root, node_path, _ = ensure_runtime(quiet=True)
    except Exception as exc:
        print(f"e_harness: {exc}", file=sys.stderr)
        return 1

    zsh_init, bash_init = write_init_scripts(root, node_path)
    target = zsh_init if shell == "zsh" else bash_init
    print(f"source {shlex.quote(str(target))}")
    return 0


def _cmd_login(argv: list[str]) -> int:
    try:
        root, node_path, _ = ensure_runtime()
    except Exception as exc:
        print(f"e_harness: {exc}", file=sys.stderr)
        return 1

    cli_js = pi_cli_entry(root)
    if not cli_js.is_file():
        print(
            f"e_harness: pi CLI not found at {cli_js}. Try `eh install --force`.",
            file=sys.stderr,
        )
        return 1

    env = os.environ.copy()
    env["EH_NODE"] = str(node_path)
    os.execve(str(node_path), [str(node_path), str(cli_js), *argv], env)
    return 0


def _cmd_doctor() -> int:
    ok = True

    def line(good: bool | None, label: str, detail: str = "") -> None:
        nonlocal ok
        if good is False:
            ok = False
        tag = " ok " if good is True else (" -- " if good is None else "FAIL")
        suffix = f"  {detail}" if detail else ""
        print(f"{tag}  {label}{suffix}")

    req_ver = ".".join(str(x) for x in MIN_NODE_VERSION)
    node_path: Path | None = None
    try:
        node_path, ver, source = find_node()
        ver_str = ".".join(str(x) for x in ver)
        line(True, f"node >= {req_ver}", f"v{ver_str} via {source} ({node_path})")
    except Exception as exc:
        line(False, f"node >= {req_ver}", str(exc))

    # Locate runtime without triggering a network install during doctor
    rt = runtime_dir()
    sdk_ok = pi_sdk_entry(rt).is_file()
    if not sdk_ok:
        # Check editable/local checkout fallback
        from .runtime import local_checkout_root

        checkout = local_checkout_root()
        if checkout is not None and pi_sdk_entry(checkout).is_file():
            rt = checkout
            sdk_ok = True
    line(sdk_ok, "pi SDK installed", str(pi_sdk_entry(rt).parent) if sdk_ok else "missing (run `eh install`)")

    shell_ok = (rt / "shell" / "e_harness.zsh").is_file()
    line(shell_ok, "shell integration", str(rt) if shell_ok else "missing (run `eh install`)")

    default_shell = detect_default_shell()
    rc_path, hooked = rc_hook_installed(default_shell)
    line(
        hooked if hooked else None,
        f"{default_shell} rc hook",
        f"configured in {rc_path}" if hooked else f"not in {rc_path} (run `eh install`)",
    )

    authed, auth_detail = auth_status()
    line(authed, "provider auth", auth_detail if authed else f"{auth_detail} (run `eh login`)")

    running = daemon_is_running()
    line(
        True if running else None,
        "daemon",
        f"{'running' if running else 'not running (starts on first use)'}  {sock_path()}",
    )

    term_id = os.environ.get("EH_TERM_ID")
    if term_id:
        line(True, "EH_TERM_ID", term_id)
    else:
        line(
            False,
            "EH_TERM_ID",
            f"not set — reload your shell (`exec {default_shell}`) or run `eh`",
        )

    return 0 if ok else 1


def _cmd_stop() -> int:
    if stop_daemon():
        print("e_harness: daemon stopped.")
    else:
        print("e_harness: daemon not running.")
    return 0


def _cmd_log() -> int:
    term_id = os.environ.get("EH_TERM_ID")
    if not term_id:
        print(
            "e_harness: EH_TERM_ID is not set, so this shell has no terminal record.\n"
            "Reload your shell after `eh install` or run `eh` first.",
            file=sys.stderr,
        )
        return 1
    safe = "".join(c if (c.isalnum() or c in "._-") else "_" for c in term_id)[:64] or "unknown"
    print(data_dir() / "terminals" / safe / "events.jsonl")
    return 0


def _cmd_upgrade() -> int:
    uv = shutil.which("uv")
    if not uv:
        print("e_harness: `uv` not found on PATH.", file=sys.stderr)
        return 1
    proc = subprocess.run([uv, "tool", "upgrade", PACKAGE_NAME])
    if proc.returncode != 0:
        return proc.returncode
    persistent_eh = _uv_tool_eh_bin()
    if persistent_eh:
        return subprocess.call([str(persistent_eh), "install", "--from-tool", "--no-rc"])
    return 0


def _cmd_launch_shell() -> int:
    try:
        root, node_path, _ = ensure_runtime()
    except Exception as exc:
        print(f"e_harness: {exc}", file=sys.stderr)
        return 1

    eh_mjs = root / "bin" / "eh.mjs"
    env = os.environ.copy()
    env["EH_NODE"] = str(node_path)
    os.execve(str(node_path), [str(node_path), str(eh_mjs)], env)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return _cmd_launch_shell()

    cmd = args[0]
    rest = args[1:]

    if cmd in ("-h", "--help", "help"):
        print(HELP_TEXT, end="")
        return 0
    if cmd in ("-V", "--version"):
        print(f"e_harness {__version__}")
        return 0
    if cmd == "install":
        return _cmd_install(rest)
    if cmd == "uninstall":
        return _cmd_uninstall(rest)
    if cmd == "init":
        return _cmd_init(rest)
    if cmd in ("login", "pi"):
        return _cmd_login(rest)
    if cmd in ("doctor", "--doctor"):
        return _cmd_doctor()
    if cmd in ("stop", "--stop"):
        return _cmd_stop()
    if cmd in ("log", "--log", "--history"):
        return _cmd_log()
    if cmd == "upgrade":
        return _cmd_upgrade()

    print(f"e_harness: unknown command {cmd!r}. Run `eh --help` for usage.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
