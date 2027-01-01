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
# Release mode: the macOS jobs of release.yml read their runs-on from this.
VARIABLE = "MACOS_RUNS_ON"
RELEASE_WORKFLOW = ".github/workflows/release.yml"
# In `needs` order; one disposable VM per job, one after the other.
MACOS_JOBS = ("Build specterd (macOS arm64)", "Build Electron (macOS)")
ELECTRON_JOB = MACOS_JOBS[-1]
RELEASE_TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?")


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


def check_repo(repo, release=False):
    """Smoke runs need a private repo. Release runs may use a public one:
    the per-launch label and the queue check keep other jobs off the runner."""
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*", repo):
        raise ValueError("Expected OWNER/REPO")
    info = api(f"repos/{repo}")
    if info["full_name"].lower() != repo.lower():
        raise ValueError(f"{repo} resolves to {info['full_name']}; use the exact name")
    if not release and info["visibility"] != "private":
        raise ValueError("Smoke runs need an exact, private repository")


def check_release_run(repo, run_id):
    """Accept only a tag-push run of the release workflow."""
    info = api(f"repos/{repo}/actions/runs/{run_id}")
    if (
        not info["path"].startswith(RELEASE_WORKFLOW)
        or info["event"] != "push"
        or not RELEASE_TAG.fullmatch(info["head_branch"] or "")
    ):
        raise ValueError(f"Run {run_id} is not a release tag run of {RELEASE_WORKFLOW}")
    return info


def macos_jobs(repo, run_id):
    """The run's macOS jobs by name. GitHub lists a job only once its `needs`
    have finished, so the Electron job may be missing for a while."""
    jobs = api(f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100")
    found = {}
    for job in jobs["jobs"]:
        name = job["name"]
        # Reusable workflows prefix the called job with the caller's name.
        if name == f"{ELECTRON_JOB} / Package":
            name = ELECTRON_JOB
        if name in MACOS_JOBS:
            if name in found:
                raise RuntimeError(f"Expected one '{name}' job in run {run_id}")
            found[name] = job
    return found


def variable_value(repo):
    """Current value of our variable, or None if it does not exist.

    Lists instead of GETting it by name, so a missing variable is a normal
    answer rather than an HTTP 404 error."""
    listing = api(f"repos/{repo}/actions/variables?per_page=100")
    for variable in listing["variables"]:
        if variable["name"] == VARIABLE:
            return variable["value"]
    return None


def set_variable(repo, label):
    path = f"repos/{repo}/actions/variables"
    if variable_value(repo) is not None:
        raise RuntimeError(
            f"{VARIABLE} already exists in {repo}; another launch may be running. "
            "Delete it only if you are sure it is stale."
        )
    api(path, "POST", {"name": VARIABLE, "value": json.dumps([label])})


def delete_variable(repo):
    api(f"repos/{repo}/actions/variables/{VARIABLE}", "DELETE")


def cleanup_variable(repo, label):
    """Retry transient failures, but never retry DELETE on a replacement."""
    for attempt in range(3):
        try:
            if attempt:
                time.sleep(attempt)
                value = variable_value(repo)
                if value is None:
                    # The earlier DELETE went through; only its reply was lost.
                    return
                if value != json.dumps([label]):
                    raise ValueError(f"{VARIABLE} changed; leaving it alone")
            delete_variable(repo)
            return
        except (
            RuntimeError,
            OSError,
            subprocess.SubprocessError,
            ValueError,
            KeyError,
        ) as error:
            if attempt == 2 or isinstance(error, (ValueError, KeyError)):
                print(
                    f"ERROR: Check {VARIABLE} immediately. Only if it still points to "
                    f"{label}, remove it manually before another release: "
                    f"gh variable delete {VARIABLE} --repo {repo}",
                    file=sys.stderr,
                )
                raise


def next_job(repo, run_id, label, timeout, attempt):
    """Return the next macOS job of `attempt` waiting for our label, or None
    once this attempt's Electron job has completed.

    Jobs from earlier attempts (kept, not re-run, or still listed right
    after the re-run) are ignored."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = {
            name: job
            for name, job in macos_jobs(repo, run_id).items()
            if job["run_attempt"] >= attempt
        }
        for name in MACOS_JOBS:
            job = current.get(name)
            if not job or job["status"] == "completed":
                continue
            if job["status"] == "queued" and label in job["labels"]:
                return job
            if job["labels"] and label not in job["labels"]:
                raise RuntimeError(
                    f"'{name}' was queued for {job['labels']}, not {label}; "
                    f"does the tagged release.yml read vars.{VARIABLE}?"
                )
        electron = current.get(ELECTRON_JOB)
        if electron and electron["status"] == "completed":
            return None
        time.sleep(15)
    raise RuntimeError(f"No macOS job queued within {timeout // 60} minutes")


def other_queued_jobs(repo, label, job_id):
    """Ids of any other queued job asking for our label."""
    others = []
    for status in ("queued", "in_progress", "waiting", "pending", "requested"):
        runs = api(f"repos/{repo}/actions/runs?status={status}&per_page=100")
        for run_info in runs["workflow_runs"]:
            jobs = api(
                f"repos/{repo}/actions/runs/{run_info['id']}/jobs?filter=latest&per_page=100"
            )
            others += [
                j["id"]
                for j in jobs["jobs"]
                if j["id"] != job_id
                and j["status"] != "completed"
                and label in j["labels"]
            ]
    return sorted(set(others))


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


def wait_for_attempt(repo, run_id, attempt, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if api(f"repos/{repo}/actions/runs/{run_id}")["run_attempt"] >= attempt:
            return
        time.sleep(3)
    raise RuntimeError(f"Run {run_id} attempt {attempt} did not start")


def abandon_attempt(repo, run_id, attempt):
    """Cancel a requested re-run nobody will serve, or say how to if it has
    not shown up yet (its macOS jobs could otherwise wait 24 h)."""
    info = api(f"repos/{repo}/actions/runs/{run_id}")
    if info["run_attempt"] >= attempt:
        if info["status"] != "completed":
            api(f"repos/{repo}/actions/runs/{run_id}/cancel", "POST")
        return
    print(
        f"ERROR: Re-run of run {run_id} was requested but attempt {attempt} is "
        f"not visible yet. If it appears, cancel it: gh run cancel {run_id} "
        f"--repo {repo}",
        file=sys.stderr,
    )


def release_handoff(repo, run_id, label):
    """Re-run the failed jobs with the macOS jobs routed to our label;
    return the new attempt number.

    GitHub reads `vars` when an attempt starts (setting the variable during
    a running attempt has no effect), so only finished runs are accepted and
    the variable is deleted as soon as the new attempt exists: seconds, not
    the duration of the remaining builds."""
    info = check_release_run(repo, run_id)
    if info["status"] != "completed":
        raise RuntimeError(
            f"Run {run_id} is {info['status']}; wait until it has finished "
            "(vars are read when an attempt starts, not mid-run)"
        )
    electron = macos_jobs(repo, run_id).get(ELECTRON_JOB)
    if not electron:
        raise RuntimeError(f"Run {run_id} finished without a '{ELECTRON_JOB}' job")
    if electron["conclusion"] == "success":
        raise RuntimeError(f"'{ELECTRON_JOB}' already succeeded in run {run_id}")
    attempt = info["run_attempt"] + 1
    set_variable(repo, label)
    requested = False
    try:
        try:
            api(f"repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs", "POST")
            requested = True
            wait_for_attempt(repo, run_id, attempt)
        finally:
            cleanup_variable(repo, label)
    except Exception:
        # session() has not taken responsibility for this attempt yet.
        if requested:
            abandon_attempt(repo, run_id, attempt)
        raise
    print(f"Re-running failed jobs of run {run_id} (attempt {attempt})", flush=True)
    return attempt


def check_job_ran_here(repo, job_id, vm):
    job = api(f"repos/{repo}/actions/jobs/{job_id}")
    if job.get("runner_name") != vm:
        raise RuntimeError(
            f"Job {job_id} ran on {job.get('runner_name')!r}, not {vm}; "
            "this runner may have taken another job. Inspect Actions now."
        )
    print(f"Job {job_id} ran on {vm}: {job['status']} / {job['conclusion']}")
    if job["conclusion"] != "success":
        raise RuntimeError(f"Job {job_id} {job['conclusion']}; see GitHub Actions")


def vm_job(repo, label="specter-tart", job_id=None):
    """One disposable VM serving at most one job. Without `repo` it only
    prepares the guest (preflight); with `job_id` it checks the job ran here."""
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
        if job_id:
            others = other_queued_jobs(repo, label, job_id)
            if others:
                raise RuntimeError(
                    f"Other jobs {others} ask for {label}; refusing to start"
                )
        else:
            check_repo(repo)
        jit = api(
            f"{path}/generate-jitconfig",
            "POST",
            {
                "name": vm,
                "runner_group_id": 1,
                "labels": [label],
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
        if job_id:
            check_job_ran_here(repo, job_id, vm)
        else:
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


def session(repo, release_run=None, queue_timeout=3 * 3600):
    if not release_run:
        return vm_job(repo)
    check_repo(repo, release=True)
    label = "specter-mac-" + uuid.uuid4().hex
    attempt = release_handoff(repo, release_run, label)
    done = False
    try:
        # Each VM is booted only once its job waits for the label.
        while True:
            print(f"Waiting for a macOS job queued for {label}", flush=True)
            job = next_job(repo, release_run, label, queue_timeout, attempt)
            if job is None:
                break
            print(f"'{job['name']}' (job {job['id']}) is queued", flush=True)
            vm_job(repo, label, job["id"])
        done = True
        print(f"All macOS jobs of run {release_run} built here.")
    finally:
        if not done:
            # Nothing else will ever take the single-use label; without this
            # the next job waits 24 h. Cancel so the run can be re-run later.
            previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
            try:
                api(f"repos/{repo}/actions/runs/{release_run}/cancel", "POST")
                print(f"Cancelled run {release_run}", file=sys.stderr)
            finally:
                signal.signal(signal.SIGINT, previous)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "repo",
        nargs="?",
        help="OWNER/REPO (private unless --release-run); omit for VM preflight",
    )
    parser.add_argument(
        "--release-run",
        type=int,
        metavar="RUN_ID",
        help="re-run this finished release run with its macOS jobs built here",
    )
    parser.add_argument(
        "--queue-timeout",
        type=int,
        default=180,
        metavar="MINUTES",
        help="how long to wait for each macOS job to queue (default 180)",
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
    if args.release_run and not args.repo:
        parser.error("--release-run needs OWNER/REPO")
    if args.repo:
        check_repo(args.repo, release=bool(args.release_run))
    if args.release_run:
        check_release_run(args.repo, args.release_run)
    with subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())]) as awake:
        try:
            session(args.repo, args.release_run, args.queue_timeout * 60)
        finally:
            awake.terminate()


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    main()
