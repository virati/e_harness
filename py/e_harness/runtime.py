"""Runtime management, Node/npm discovery, and shell RC wiring for e_harness."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Iterable

PACKAGE_NAME = "e-harness"
MIN_NODE_VERSION = (22, 19, 0)
RC_MARKER = "# e_harness"
ASSET_ENTRIES = ("bin", "src", "shell", "package.json", "e_harness.plugin.zsh")

AUTH_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY",
    "MISTRAL_API_KEY",
    "GROQ_API_KEY",
    "XAI_API_KEY",
    "CEREBRAS_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_PROFILE",
)


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "e_harness"


def runtime_dir() -> Path:
    return data_dir() / "runtime"


def node_symlink_path() -> Path:
    return data_dir() / "bin" / "node"


def sock_path() -> Path:
    uid = os.getuid() if hasattr(os, "getuid") else "u"
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        p = Path(xdg)
        try:
            st = p.lstat()
            if p.is_dir() and (not hasattr(os, "getuid") or st.st_uid == os.getuid()) and (st.st_mode & 0o077) == 0:
                return p / f"e_harness-{uid}.sock"
        except OSError:
            pass
    tmp = Path(os.environ.get("TMPDIR") or "/tmp")
    return tmp / f"e_harness-{uid}" / f"e_harness-{uid}.sock"


def daemon_is_running() -> bool:
    sp = sock_path()
    if not sp.exists():
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        s.connect(str(sp))
        return True
    except OSError:
        return False
    finally:
        s.close()


def stop_daemon() -> bool:
    """Stop the background daemon if running. Returns True if it was running."""
    sp = sock_path()
    if not sp.exists():
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        s.connect(str(sp))
        s.sendall(b'{"type":"shutdown"}\n')
        try:
            s.recv(1024)
        except OSError:
            pass
        return True
    except OSError:
        return False
    finally:
        s.close()


def _read_direct_url() -> dict | None:
    try:
        dist = importlib.metadata.distribution(PACKAGE_NAME)
        raw = dist.read_text("direct_url.json")
        if raw:
            return json.loads(raw)
    except Exception:
        pass
    return None


def is_editable_install() -> bool:
    info = _read_direct_url()
    return bool(info and info.get("dir_info", {}).get("editable"))


def detect_install_source() -> tuple[str, bool]:
    """Return (install_spec, is_git) for reinstalling persistently via `uv tool install`."""
    info = _read_direct_url()
    if info:
        url = info.get("url", "")
        vcs_info = info.get("vcs_info")
        if vcs_info and vcs_info.get("vcs") == "git":
            rev = vcs_info.get("requested_revision")
            base = url if url.startswith("git+") else f"git+{url}"
            return (f"{base}@{rev}" if rev else base, True)
        if url.startswith("file://"):
            parsed = urllib.parse.urlparse(url)
            return (urllib.request.url2pathname(parsed.path), False)
    return (PACKAGE_NAME, False)


def is_ephemeral_uvx() -> bool:
    """True when running inside an ephemeral `uvx` cache environment."""
    prefix = Path(sys.prefix).resolve()
    parts = prefix.parts
    if "archive-v0" in parts or "environments-v2" in parts:
        return True
    uv = shutil.which("uv")
    if uv:
        try:
            out = subprocess.check_output([uv, "cache", "dir"], text=True, stderr=subprocess.DEVNULL).strip()
            if out:
                cache_root = Path(out).resolve()
                try:
                    prefix.relative_to(cache_root)
                    return True
                except ValueError:
                    pass
        except Exception:
            pass
    return False


def local_checkout_root() -> Path | None:
    """If running directly from a git checkout, return the repo root."""
    candidate = Path(__file__).resolve().parents[2]
    if (
        (candidate / "package.json").is_file()
        and (candidate / "bin" / "eh.mjs").is_file()
        and (candidate / "shell" / "e_harness.zsh").is_file()
    ):
        return candidate
    return None


def assets_root() -> Path:
    """Return the source directory containing bin/, src/, shell/, and package.json."""
    bundled = Path(__file__).resolve().parent / "_assets"
    if (bundled / "package.json").is_file():
        return bundled
    checkout = local_checkout_root()
    if checkout is not None:
        return checkout
    raise RuntimeError(
        "e_harness runtime assets are missing from this installation. "
        "Reinstall with: uvx --from git+https://github.com/virati/e_harness eh install"
    )


def _parse_node_version(node_bin: Path) -> tuple[int, int, int] | None:
    try:
        out = subprocess.check_output(
            [str(node_bin), "--version"], text=True, stderr=subprocess.DEVNULL, timeout=5
        ).strip()
    except Exception:
        return None
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", out)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _bundled_nodejs_root() -> Path | None:
    try:
        import nodejs_wheel  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        from nodejs_wheel import executable  # type: ignore[import-not-found]

        root = getattr(executable, "ROOT_DIR", None)
        if root:
            return Path(root)
    except Exception:
        pass
    return Path(nodejs_wheel.__file__).resolve().parent


def find_bundled_node() -> Path | None:
    root = _bundled_nodejs_root()
    if not root:
        return None
    candidates = [root / "bin" / "node", root / "node.exe", root / "node"]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return c
    return None


def find_node() -> tuple[Path, tuple[int, int, int], str]:
    """Locate a Node.js >= 22.19.0 binary. Returns (path, version, source)."""
    env_node = os.environ.get("EH_NODE")
    if env_node:
        p = Path(env_node)
        if not p.is_absolute():
            found = shutil.which(env_node)
            p = Path(found) if found else p
        if p.is_file() and os.access(p, os.X_OK):
            ver = _parse_node_version(p)
            if ver and ver >= MIN_NODE_VERSION:
                return (p.resolve(), ver, "EH_NODE")

    bundled = find_bundled_node()
    if bundled:
        ver = _parse_node_version(bundled)
        if ver and ver >= MIN_NODE_VERSION:
            return (bundled.resolve(), ver, "bundled (nodejs-wheel)")

    sys_node = shutil.which("node")
    if sys_node:
        p = Path(sys_node).resolve()
        ver = _parse_node_version(p)
        if ver and ver >= MIN_NODE_VERSION:
            return (p, ver, "system")

    req = ".".join(str(x) for x in MIN_NODE_VERSION)
    raise RuntimeError(
        f"Node.js >= {req} is required but was not found. "
        "Reinstall e_harness with uv (which bundles Node automatically)."
    )


def _find_bundled_npm_cli(node_path: Path) -> Path | None:
    # Standard Node / nodejs-wheel layout: <root>/bin/node and <root>/lib/node_modules/npm/bin/npm-cli.js
    candidates = [
        node_path.parent.parent / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js",
        node_path.parent / "node_modules" / "npm" / "bin" / "npm-cli.js",
    ]
    bundled_root = _bundled_nodejs_root()
    if bundled_root:
        candidates.append(bundled_root / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js")
        candidates.append(bundled_root / "node_modules" / "npm" / "bin" / "npm-cli.js")
    for c in candidates:
        if c.is_file():
            return c
    return None


def run_npm_install(target_dir: Path, node_path: Path, quiet: bool = False) -> None:
    """Install JS dependencies into target_dir using bundled (or system) npm."""
    npm_args = ["install", "--omit=dev", "--no-audit", "--no-fund", "--loglevel=error"]
    env = os.environ.copy()
    env["PATH"] = f"{node_path.parent}{os.pathsep}{env.get('PATH', '')}"
    env["NPM_CONFIG_UPDATE_NOTIFIER"] = "false"

    npm_cli = _find_bundled_npm_cli(node_path)
    if npm_cli:
        cmd = [str(node_path), str(npm_cli), *npm_args]
    else:
        sys_npm = shutil.which("npm")
        if not sys_npm:
            raise RuntimeError("npm was not found alongside Node.js.")
        cmd = [sys_npm, *npm_args]

    if not quiet:
        print("Installing pi agent SDK into e_harness runtime...", file=sys.stderr)
    proc = subprocess.run(cmd, cwd=str(target_dir), env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"npm install failed with exit code {proc.returncode}")


def _hash_tree(root: Path, entries: Iterable[str]) -> str:
    h = hashlib.sha256()
    for entry in entries:
        p = root / entry
        if not p.exists():
            continue
        if p.is_file():
            h.update(entry.encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file():
                    rel = child.relative_to(root).as_posix()
                    h.update(rel.encode("utf-8"))
                    h.update(b"\0")
                    h.update(child.read_bytes())
    return h.hexdigest()


def _deps_hash(pkg_json: Path) -> str:
    data = json.loads(pkg_json.read_text(encoding="utf-8"))
    deps = data.get("dependencies", {})
    return hashlib.sha256(json.dumps(deps, sort_keys=True).encode("utf-8")).hexdigest()


def _sync_assets(src_root: Path, dst_root: Path) -> bool:
    """Sync bin/, src/, shell/, package.json, plugin into dst_root. Returns True if updated."""
    dst_root.mkdir(parents=True, exist_ok=True)
    new_hash = _hash_tree(src_root, ASSET_ENTRIES)
    stamp = dst_root / ".assets-hash"
    if stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == new_hash:
        return False

    for entry in ASSET_ENTRIES:
        src = src_root / entry
        dst = dst_root / entry
        if not src.exists():
            continue
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)

    eh_mjs = dst_root / "bin" / "eh.mjs"
    if eh_mjs.is_file():
        eh_mjs.chmod(eh_mjs.stat().st_mode | 0o111)

    stamp.write_text(new_hash + "\n", encoding="utf-8")
    return True


def _update_node_symlink(node_path: Path) -> Path:
    link = node_symlink_path()
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(f".node.{os.getpid()}")
    try:
        if tmp.exists() or tmp.is_symlink():
            tmp.unlink()
        os.symlink(str(node_path), str(tmp))
        os.replace(str(tmp), str(link))
    except OSError:
        # Fallback when symlinks aren't supported (e.g. restricted filesystems)
        if tmp.exists() or tmp.is_symlink():
            tmp.unlink()
        return node_path
    return link


def pi_sdk_entry(root: Path) -> Path:
    return root / "node_modules" / "@earendil-works" / "pi-coding-agent" / "package.json"


def pi_cli_entry(root: Path) -> Path:
    return root / "node_modules" / "@earendil-works" / "pi-coding-agent" / "dist" / "cli.js"


def ensure_runtime(force_deps: bool = False, quiet: bool = False) -> tuple[Path, Path, bool]:
    """Ensure the JS runtime and pi SDK are ready. Returns (root, node_path, updated)."""
    node_path, _, _ = find_node()
    _update_node_symlink(node_path)

    # In an editable local dev install where node_modules is already present in
    # the checkout, run directly from the checkout so edits take effect at once.
    checkout = local_checkout_root()
    if is_editable_install() and checkout is not None and pi_sdk_entry(checkout).is_file() and not force_deps:
        return (checkout, node_path, False)

    src_root = assets_root()
    dst_root = runtime_dir()
    assets_updated = _sync_assets(src_root, dst_root)

    deps_stamp = dst_root / ".deps-hash"
    want_deps = _deps_hash(dst_root / "package.json")
    have_sdk = pi_sdk_entry(dst_root).is_file()
    deps_match = deps_stamp.is_file() and deps_stamp.read_text(encoding="utf-8").strip() == want_deps

    deps_updated = False
    if force_deps or not have_sdk or not deps_match:
        run_npm_install(dst_root, node_path, quiet=quiet)
        deps_stamp.write_text(want_deps + "\n", encoding="utf-8")
        deps_updated = True

    return (dst_root, node_path, assets_updated or deps_updated)


def init_script_path(shell: str) -> Path:
    return data_dir() / f"init.{shell}"


def write_init_scripts(root: Path, node_path: Path) -> tuple[Path, Path]:
    """Write fast, zero-Python shell init scripts under ~/.local/share/e_harness/."""
    _update_node_symlink(node_path)
    dd = data_dir()
    dd.mkdir(parents=True, exist_ok=True)

    root_q = shlex.quote(str(root))
    fallback_node_q = shlex.quote(str(node_path))

    zsh_init = dd / "init.zsh"
    zsh_init.write_text(
        "# Generated by e_harness (`eh install`). Do not edit by hand.\n"
        "[[ -o interactive ]] || return 0\n"
        "if [[ -z \"${EH_NODE:-}\" ]]; then\n"
        "  if [[ -x \"${XDG_DATA_HOME:-$HOME/.local/share}/e_harness/bin/node\" ]]; then\n"
        "    export EH_NODE=\"${XDG_DATA_HOME:-$HOME/.local/share}/e_harness/bin/node\"\n"
        f"  elif [[ -x {fallback_node_q} ]]; then\n"
        f"    export EH_NODE={fallback_node_q}\n"
        "  fi\n"
        "fi\n"
        f"if [[ -r {root_q}/shell/e_harness.zsh ]]; then\n"
        f"  source {root_q}/shell/e_harness.zsh\n"
        "fi\n",
        encoding="utf-8",
    )

    bash_init = dd / "init.bash"
    bash_init.write_text(
        "# Generated by e_harness (`eh install`). Do not edit by hand.\n"
        "if [[ $- == *i* ]]; then\n"
        "  if [ -z \"${EH_NODE:-}\" ]; then\n"
        "    if [ -x \"${XDG_DATA_HOME:-$HOME/.local/share}/e_harness/bin/node\" ]; then\n"
        "      export EH_NODE=\"${XDG_DATA_HOME:-$HOME/.local/share}/e_harness/bin/node\"\n"
        f"    elif [ -x {fallback_node_q} ]; then\n"
        f"      export EH_NODE={fallback_node_q}\n"
        "    fi\n"
        "  fi\n"
        f"  if [ -r {root_q}/shell/e_harness.bash ]; then\n"
        f"    source {root_q}/shell/e_harness.bash\n"
        "  fi\n"
        "fi\n",
        encoding="utf-8",
    )

    return (zsh_init, bash_init)


def detect_default_shell() -> str:
    sh = Path(os.environ.get("SHELL", "")).name
    if sh == "zsh":
        return "zsh"
    if sh == "bash":
        return "bash"
    # Fall back to whichever rc file exists
    zdot = Path(os.environ.get("ZDOTDIR") or Path.home())
    if (zdot / ".zshrc").exists():
        return "zsh"
    return "bash"


def rc_file_for(shell: str) -> Path:
    if shell == "zsh":
        zdot = Path(os.environ.get("ZDOTDIR") or Path.home())
        return zdot / ".zshrc"
    if shell == "bash":
        return Path.home() / ".bashrc"
    raise ValueError(f"Unsupported shell: {shell}")


def rc_hook_line(shell: str) -> str:
    if shell == "zsh":
        return (
            '[[ -r "${XDG_DATA_HOME:-$HOME/.local/share}/e_harness/init.zsh" ]] '
            '&& source "${XDG_DATA_HOME:-$HOME/.local/share}/e_harness/init.zsh" '
            f"{RC_MARKER}"
        )
    if shell == "bash":
        return (
            '[ -r "${XDG_DATA_HOME:-$HOME/.local/share}/e_harness/init.bash" ] '
            '&& source "${XDG_DATA_HOME:-$HOME/.local/share}/e_harness/init.bash" '
            f"{RC_MARKER}"
        )
    raise ValueError(f"Unsupported shell: {shell}")


def _has_manual_hook(lines: list[str]) -> bool:
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if RC_MARKER in stripped:
            continue
        if any(
            tok in stripped
            for tok in ("e_harness.plugin.zsh", "shell/e_harness.zsh", "shell/e_harness.bash", "e_harness/init.")
        ):
            return True
    return False


def install_rc_hook(shell: str) -> tuple[Path, str]:
    """Idempotently add the e_harness source line to the shell's rc file.

    Returns (rc_path, status) where status is one of:
      "added", "updated", "unchanged", "manual".
    """
    rc = rc_file_for(shell)
    hook = rc_hook_line(shell)

    if rc.exists():
        content = rc.read_text(encoding="utf-8")
        lines = content.splitlines()
    else:
        content = ""
        lines = []

    for i, line in enumerate(lines):
        if line.rstrip().endswith(RC_MARKER):
            if line.strip() == hook:
                return (rc, "unchanged")
            lines[i] = hook
            rc.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return (rc, "updated")

    if _has_manual_hook(lines):
        return (rc, "manual")

    rc.parent.mkdir(parents=True, exist_ok=True)
    prefix = "" if (not content or content.endswith("\n")) else "\n"
    with rc.open("a", encoding="utf-8") as f:
        f.write(f"{prefix}{hook}\n")
    return (rc, "added")


def uninstall_rc_hook(shell: str) -> tuple[Path, bool]:
    """Remove any managed e_harness hook line from the shell's rc file."""
    rc = rc_file_for(shell)
    if not rc.is_file():
        return (rc, False)
    lines = rc.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if not line.rstrip().endswith(RC_MARKER)]
    if len(kept) == len(lines):
        return (rc, False)
    text = ("\n".join(kept) + "\n") if kept else ""
    rc.write_text(text, encoding="utf-8")
    return (rc, True)


def rc_hook_installed(shell: str) -> tuple[Path, bool]:
    rc = rc_file_for(shell)
    if not rc.is_file():
        return (rc, False)
    lines = rc.read_text(encoding="utf-8").splitlines()
    if any(line.rstrip().endswith(RC_MARKER) for line in lines):
        return (rc, True)
    return (rc, _has_manual_hook(lines))


def pi_agent_dir() -> Path:
    env_dir = os.environ.get("PI_CODING_AGENT_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".pi" / "agent"


def auth_status() -> tuple[bool, str]:
    """Check whether any pi credentials or model provider API keys are present."""
    agent_dir = pi_agent_dir()
    auth_file = agent_dir / "auth.json"
    if auth_file.is_file():
        try:
            data = json.loads(auth_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and len(data) > 0:
                providers = ", ".join(sorted(data.keys()))
                return (True, f"{auth_file} ({providers})")
        except Exception:
            pass

    for var in AUTH_ENV_VARS:
        if os.environ.get(var):
            return (True, f"env {var}")

    models_file = agent_dir / "models.json"
    if models_file.is_file():
        try:
            data = json.loads(models_file.read_text(encoding="utf-8"))
            providers = data.get("providers", {}) if isinstance(data, dict) else {}
            if providers:
                return (True, f"{models_file} ({', '.join(sorted(providers.keys()))})")
        except Exception:
            pass

    return (False, f"no {auth_file} or provider API key env var found")
