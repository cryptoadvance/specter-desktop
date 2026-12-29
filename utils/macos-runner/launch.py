#!/usr/bin/env python3
"""Run one repository-scoped GitHub Actions runner in a disposable Tart clone."""

import argparse
import json
import os
import platform
import re
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

TEMPLATE = "specter-sequoia"


def run(*args, timeout=60, check=True, **kwargs):
    return subprocess.run(args, timeout=timeout, text=True, check=check, **kwargs)


def api(path, method="GET", data=None):
    args = ["gh", "api", "--hostname", "github.com", path, "-X", method]
    if data:
        args += ["--input", "-"]
    result = run(
        *args,
        input=json.dumps(data) if data else None,
        capture_output=True,
        check=False,
        env=dict(os.environ, GH_DEBUG=""),
    )
    if result.returncode:
        if method == "DELETE" and "(HTTP 404)" in result.stderr:
            # Confirm we still have permission to list runners before accepting 404.
            api(path.rsplit("/", 1)[0])
            return {}
        status = re.search(r"\(HTTP (\d{3})\)", result.stderr)
        code = f" (HTTP {status.group(1)})" if status else ""
        raise RuntimeError(
            f"GitHub {method} {path} failed{code}; check gh access and runners"
        )
    if result.stdout.strip():
        return json.loads(result.stdout)
    return {}


def check_repo(repo):
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*", repo):
        raise ValueError("Expected OWNER/REPO")
    info = api(f"repos/{repo}")
    if info["visibility"] != "private" or info["full_name"].lower() != repo.lower():
        raise ValueError("Only an exact, private GitHub repository is allowed")


def boot(vm, process):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("VM exited before guest agent became ready")
        try:
            if (
                run(
                    "tart",
                    "exec",
                    vm,
                    "/usr/bin/true",
                    timeout=8,
                    capture_output=True,
                    check=False,
                ).returncode
                == 0
            ):
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    raise RuntimeError("Tart guest agent not ready after 3 minutes")


def session(repo):
    vm = "specter-" + uuid.uuid4().hex[:12]
    print(f"Disposable VM / runner: {vm}", flush=True)
    process = runner_id = None
    path = f"repos/{repo}/actions/runners"
    clone_attempted = False
    try:
        clone_attempted = True
        run("tart", "clone", TEMPLATE, vm, timeout=300)
        process = subprocess.Popen(
            ["tart", "run", vm, "--no-graphics", "--no-clipboard", "--net-softnet"],
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        boot(vm, process)
        script = Path(__file__).with_name("prepare.sh").read_text()
        run("tart", "exec", vm, "/bin/bash", "-c", script, timeout=600)
        if not repo:
            print("Guest prepared. No GitHub registration requested.")
            return
        check_repo(repo)
        jit = api(
            f"{path}/generate-jitconfig",
            "POST",
            {
                "name": vm,
                "runner_group_id": 1,
                "labels": ["specter-tart"],
                "work_folder": "_work",
            },
        )
        runner_id = int(jit["runner"]["id"])
        print(
            f"Runner {runner_id}: waiting for one job in {repo} (60 min total)",
            flush=True,
        )
        run(
            "tart",
            "exec",
            "-i",
            vm,
            "/bin/bash",
            "-c",
            'set -eu; cd "$HOME/specter-runner"; IFS= read -r jit; exec ./run.sh --jitconfig "$jit"',
            input=jit["encoded_jit_config"] + "\n",
            timeout=3600,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print("Runner exited. Check the job result in GitHub Actions.")
    finally:
        # A second signal must not interrupt teardown of a networked guest.
        previous_handlers = {
            sig: signal.signal(sig, signal.SIG_IGN)
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        }
        failing = sys.exc_info()[0] is not None
        try:
            if process and process.poll() is None:
                try:
                    run(
                        "tart",
                        "stop",
                        vm,
                        "--timeout",
                        "5",
                        check=False,
                        timeout=20,
                        start_new_session=True,
                    )
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=20)
        finally:
            try:
                if clone_attempted:
                    # A stop can race guest shutdown; retry deletion once.
                    for attempt in range(2):
                        try:
                            result = run(
                                "tart",
                                "delete",
                                vm,
                                check=False,
                                timeout=60,
                                start_new_session=True,
                            )
                            if result.returncode == 0:
                                break
                        except subprocess.TimeoutExpired:
                            pass
                        if attempt == 1:
                            if failing:
                                print(
                                    f"Could not confirm deletion of {vm}; check tart list",
                                    file=sys.stderr,
                                )
                            else:
                                raise RuntimeError(
                                    f"Could not delete disposable VM {vm}"
                                )
                        else:
                            time.sleep(2)
            finally:
                try:
                    if runner_id:
                        api(f"{path}/{runner_id}", "DELETE")
                finally:
                    for sig, handler in previous_handlers.items():
                        signal.signal(sig, handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "repo", nargs="?", help="private OWNER/REPO; omit for VM preflight"
    )
    parser.add_argument(
        "--isolated",
        action="store_true",
        required=True,
        help="confirm the network and repository controls in README.md",
    )
    args = parser.parse_args()
    if (
        platform.system() != "Darwin"
        or platform.machine() != "arm64"
        or not os.getuid()
    ):
        parser.error("Run as a non-root user on Apple Silicon macOS")
    if args.repo:
        check_repo(args.repo)
    with subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())]) as awake:
        try:
            session(args.repo)
        finally:
            awake.terminate()


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    main()
