"""Install or remove one macOS project binding. Python 3.11+, standard library."""

import argparse
import fcntl
import hashlib
import http.client
import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
ROOT = Path.home() / ".local" / "share" / "opencodex-neon"
LABEL = "local.opencodex.neon-selector"
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")
MANIFEST = ROOT / "installed.json"
PENDING = ROOT / "pending.json"
DOMAIN = f"gui/{os.getuid()}"
MODEL = "neon/antigravity-xhigh"
KEY = "providers.neon"


class SetupError(Exception):
    pass


def executable(name):
    value = shutil.which(name)
    if not value or not os.path.isabs(value):
        raise SetupError(f"Put {name} on PATH using an absolute directory first.")
    return value


def run(*args, optional=False):
    # Never echo command output. Status can include local account data.
    result = subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=90,
        text=True,
    )
    if result.returncode and not optional:
        raise SetupError(
            f"{Path(args[0]).name} {args[1]} failed (exit {result.returncode})."
        )
    return result


def current(ocx):
    result = run(ocx, "config", "get", KEY, "--json", optional=True)
    if result.returncode == 0:
        return json.loads(result.stdout)
    if "config path not found: " + KEY in (result.stdout + result.stderr):
        return None
    raise SetupError("Could not verify the OpenCodex provider configuration.")


def authorized(ocx, work):
    data = json.loads(run(ocx, "agy-task", "status", "--json").stdout)
    binary = data.get("resolvedBinary")
    if (
        data.get("enabled") is not True
        or str(work) not in data.get("allowedWorkspaces", [])
        or data.get("executionMode") != "default"
        or not binary
        or not Path(binary).is_absolute()
        or not os.access(binary, os.X_OK)
        or not Path(binary).samefile(executable("agy"))
    ):
        raise SetupError(
            "Authorize this workspace in ocx agy-task with the default mode and check agy on PATH."
        )
    return binary


def directory(path):
    if path.resolve() != path:
        raise SetupError(f"Refusing a redirected directory: {path.name}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    if (
        path.resolve() != path
        or path.is_symlink()
        or (path.exists() and not path.is_file())
    ):
        raise SetupError(f"Unsafe file: {path.name}")
    return path.read_bytes() if path.exists() else None


def write(path, data, original=None):
    directory(path.parent)
    if read(path) != original:
        raise SetupError(f"Won't overwrite {path.name}. Check for existing edits.")
    if data is None:
        if original is not None:
            path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    scratch = Path(tmp.name)
    try:
        if original is None:
            os.link(scratch, path)
        else:
            if read(path) != original:
                raise SetupError("Configuration changed during setup.")
            scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)


def project_config(original, py, root):
    # Keep unrelated settings byte-for-byte, including comments.
    data = original or b""
    cfg = tomllib.loads(data.decode())
    if (
        "model" in cfg
        or "model_reasoning_effort" in cfg
        or "neon_agent" in cfg.get("mcp_servers", {})
    ):
        raise SetupError(
            "Existing project model or neon_agent settings would conflict."
        )
    header = f'model = "{MODEL}"\nmodel_reasoning_effort = "xhigh"\n'.encode()
    args = ["-I", "-B", str(root / "agent.py")]
    tail = (
        "\n[mcp_servers.neon_agent]\ncommand = "
        + json.dumps(py, ensure_ascii=False)
        + "\nargs = "
        + json.dumps(args, ensure_ascii=False)
        + "\ntool_timeout_sec = 530\n"
    ).encode()
    full = header + data + tail
    tomllib.loads(full.decode())
    return full, [len(header), len(tail)]


def launch_agent(py, port):
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [py, "-I", "-B", str(ROOT / "selector.py"), str(port)],
            "WorkingDirectory": str(ROOT),
            "ProcessType": "Background",
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "Sockets": {
                "Selector": {
                    "SockFamily": "IPv4",
                    "SockType": "stream",
                    "SockNodeName": "127.0.0.1",
                    "SockServiceName": str(port),
                    "SockPassive": True,
                }
            },
            "StandardOutPath": os.devnull,
            "StandardErrorPath": os.devnull,
        }
    )


def running():
    return (
        run("launchctl", "print", DOMAIN + "/" + LABEL, optional=True).returncode == 0
    )


def live_pid(ocx):
    status = run(ocx, "status", "--json", optional=True)
    if status.returncode:
        return None
    proxy = json.loads(status.stdout)["proxy"]
    if proxy.get("running") and (proxy.get("health") or {}).get("ok"):
        return proxy.get("pid")
    return None


def refresh(ocx, enabled):
    run(ocx, "config", "validate")
    run(ocx, "sync", "--local-only")
    previous = live_pid(ocx)
    run(ocx, "restart")
    # Desktop starts a replacement asynchronously. A successful restart
    # request does not mean that replacement has loaded the new config.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            pid = live_pid(ocx)
            if not pid or pid == previous:
                continue
            rows = json.loads(run(ocx, "models", "live", "--json").stdout)
            if not isinstance(rows, list) or not rows:
                continue
            matches = [r for r in rows if r.get("namespaced") == MODEL]
            if enabled and any(
                not r.get("disabled") and r.get("defaultReasoningEffort") == "xhigh"
                for r in matches
            ):
                return
            if not enabled and not matches:
                return
        except (SetupError, json.JSONDecodeError, KeyError):
            continue
    raise SetupError(
        "OpenCodex did not confirm the requested live catalog after restart."
    )


def restart_client(ocx):
    # A second "sync" may write nothing and silently skip its restart.
    result = run(ocx, "system", "codex-restart", "--yes", "--json")
    state = json.loads(result.stdout)
    app = state.get("desktopApp") or {}
    relaunched = app.get("relaunch") == "started"
    if (
        state.get("success") is not True
        or state.get("code") not in ("stopped", "nothing_running")
        or state.get("failed") != []
        or state.get("surviving") != []
        or state.get("sshAppServer") not in (None, "restarted")
        or app.get("surviving")
        or not (relaunched or app.get("reason") in ("picker_current", "no_targets"))
    ):
        raise SetupError(
            "Could not confirm the Codex restart. Run the restart command to retry."
        )
    if relaunched:
        print("Codex desktop relaunch started.")
    else:
        print("Codex refreshed. The desktop picker is current or closed.")


def check_selector(provider):
    # Exercise the actual launchd socket with a synthetic task. The selector
    # only describes an action. No task is submitted to either CLI.
    port = int(provider["baseUrl"].split(":")[-1].split("/")[0])
    body = encoded(
        {
            "model": provider["defaultModel"],
            "messages": [{"role": "user", "content": "check"}],
            "tools": [{"function": {"name": "mcp__neon_agent__delegate"}}],
        }
    )
    for _ in range(5):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request(
                "POST",
                "/v1/chat/completions",
                body,
                {"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            if response.status == 200:
                msg = json.loads(response.read(8192))["choices"][0]["message"]
                fn = msg["tool_calls"][0]["function"]
                if fn["name"] == "mcp__neon_agent__delegate" and json.loads(
                    fn["arguments"]
                ) == {"task": "check"}:
                    return
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
        ):
            pass
        finally:
            conn.close()
        time.sleep(0.25)
    raise SetupError("The local selector did not respond correctly.")


def worker_args():
    launcher = executable("codex")
    with open(launcher, "rb") as binary:
        line = binary.readline(256)
    args = [launcher]
    if line.startswith(b"#!") and b"env" in line and b"node" in line:
        args.append(executable("node"))
    return args


def paths(work):
    return {
        "config": work / ".codex" / "config.toml",
        "mcp": work / ".agents" / "mcp_config.json",
        "profile": work / ".agents" / "agents" / "ocx-neon-lead.md",
        "launch": PLIST,
        **{
            n: ROOT / n
            for n in ("agent.py", "selector.py", "worker.py", "runtime.json")
        },
    }


def plan(work, ocx, port):
    py = sys.executable
    runtime = {"workspace": str(work), "ocx": ocx, "agy": authorized(ocx, work)}
    files = paths(work)
    prior = read(files["config"])
    config, edges = project_config(prior, py, ROOT)
    worker = {
        "command": py,
        "args": ["-I", "-B", str(ROOT / "worker.py"), *worker_args()],
    }
    data = {
        "config": config,
        "launch": launch_agent(py, port),
        "mcp": encoded({"mcpServers": {"ocx-astra": worker}}),
        "profile": (SRC / "lead.md").read_bytes(),
        "runtime.json": encoded(runtime),
        **{n: (SRC / n).read_bytes() for n in ("agent.py", "selector.py", "worker.py")},
    }
    for k, path in files.items():
        if k != "config" and read(path) is not None:
            raise SetupError(
                f"{path.name} already exists. Use a clean workspace or remove the previous install first."
            )
    provider = json.loads((SRC / "provider.json").read_bytes())
    provider["baseUrl"] = f"http://127.0.0.1:{port}/v1"
    info = {
        "workspace": str(work),
        "ocx": ocx,
        "provider": provider,
        "hashes": {k: digest(v) for k, v in data.items()},
        "edges": edges,
        "original": None if prior is None else digest(prior),
    }
    return info, data, prior


def belongs(actual, expected):
    if not isinstance(actual, dict):
        return False
    # OpenCodex normalizes the declared reasoning ladder on save.
    normalized = dict(actual)
    if normalized.get("userReasoningEffortModels") == expected["models"]:
        normalized.pop("userReasoningEffortModels")
    return normalized == expected


def changes(info, partial=False):
    files = paths(Path(info["workspace"]))
    edits = []
    for k, path in files.items():
        data = read(path)
        if partial and data is None:
            continue
        if data is None or digest(data) != info["hashes"][k]:
            if partial and k == "config" and digest(data) == info["original"]:
                continue
            raise SetupError(
                f"Local changes to {path.name}. Restore the installed version before removal."
            )
        restore = None
        if k == "config" and info["original"] is not None:
            head, tail = info["edges"]
            restore = data[head:-tail]
            if digest(restore) != info["original"]:
                raise SetupError("Cannot safely restore the original settings.")
        edits.append((path, data, restore))
    return edits


def destroy():
    manifest = MANIFEST if read(MANIFEST) is not None else PENDING
    raw = read(manifest)
    if raw is None:
        print("No managed installation.")
        return
    info = json.loads(raw)
    ocx = info["ocx"]
    edits = changes(info, manifest == PENDING)
    current_provider = current(ocx)
    if current_provider is not None and not belongs(current_provider, info["provider"]):
        raise SetupError("The provider has changed. Refusing to remove it.")
    if manifest == MANIFEST:
        MANIFEST.replace(PENDING)
    # Detach the project first, even if a later proxy refresh fails.
    # A pending transaction can finish removing the other files on retry.
    config = paths(Path(info["workspace"]))["config"]
    for entry in edits.copy():
        if entry[0] == config:
            write(entry[0], entry[2], entry[1])
            edits.remove(entry)
    if current_provider is not None:
        run(ocx, "config", "unset", KEY)
    # Keep the socket reserved until OpenCodex has removed its route.
    refresh(ocx, False)
    if running():
        run("launchctl", "bootout", DOMAIN + "/" + LABEL)
    for path, before, after in edits:
        write(path, after, before)
    PENDING.unlink()
    print(
        "Removed Neon. Existing conversations and workspace authorization were preserved."
    )
    return ocx


def apply(work):
    if not work.is_dir() or work == Path.home() or work == Path(work.anchor):
        raise SetupError("Choose an existing, dedicated project directory.")
    if read(PENDING) is not None:
        raise SetupError("An interrupted operation needs cleanup. Run destroy first.")
    existing = read(MANIFEST)
    if existing is not None:
        info = json.loads(existing)
        if str(work) != info["workspace"]:
            raise SetupError(
                "Another workspace is attached. Run destroy before switching."
            )
        changes(info)
        if not running() or not belongs(current(info["ocx"]), info["provider"]):
            raise SetupError("The install has drifted. Check OpenCodex and launchd.")
        check_selector(info["provider"])
        print("Already applied.")
        return
    ocx = executable("ocx")
    if current(ocx) is not None or running():
        raise SetupError(
            "A Neon provider or selector already exists. Refusing to replace it."
        )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        info, data, prior = plan(work, ocx, sock.getsockname()[1])
    write(PENDING, encoded(info))
    try:
        files = paths(work)
        for k, path in files.items():
            if k != "config":
                write(path, data[k])
        run("launchctl", "bootstrap", DOMAIN, str(PLIST))
        if not running():
            raise SetupError("The selector did not start.")
        check_selector(info["provider"])
        run(ocx, "config", "set", KEY, json.dumps(info["provider"]))
        if not belongs(current(ocx), info["provider"]):
            raise SetupError("OpenCodex did not preserve the provider definition.")
        refresh(ocx, True)
        write(files["config"], data["config"], prior)
        PENDING.replace(MANIFEST)
    except BaseException:
        print("Setup failed. Rolling back managed files.", file=sys.stderr)
        destroy()
        raise
    print("Applied. OpenCodex confirmed Neon XHigh in the live catalog.")
    return ocx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    install = sub.add_parser("apply", help="Install into a trusted workspace")
    install.add_argument("workspace", type=Path)
    remove = sub.add_parser("destroy", help="Remove this installation")
    sub.add_parser(
        "restart",
        help="Retry the Codex client restart without changing the installation",
    )
    for action in (install, remove):
        action.add_argument(
            "--keep-client",
            action="store_true",
            help="Restart OpenCodex but keep the desktop client and active chats running",
        )
    args = parser.parse_args()
    if sys.platform != "darwin" or os.geteuid() == 0:
        raise SetupError("Run as a regular macOS user.")
    os.umask(0o077)
    directory(ROOT)
    if ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise SetupError("The install directory must be private.")
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError(
                "A task or another setup is active. Wait for it to finish."
            )
        if args.action == "restart":
            restart_client(executable("ocx"))
            return
        if args.action == "apply":
            ocx = apply(args.workspace.expanduser().resolve(strict=True))
        else:
            ocx = destroy()
        if ocx and not args.keep_client:
            try:
                restart_client(ocx)
            except (OSError, ValueError, SetupError, subprocess.TimeoutExpired) as exc:
                raise SetupError(
                    "Settings saved. Client restart unconfirmed. Retry with the restart command."
                ) from exc
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, SetupError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"Setup stopped: {exc}")
