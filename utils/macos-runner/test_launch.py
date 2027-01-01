import itertools
import subprocess
import unittest
from unittest.mock import Mock, patch

import launch


class TestRunner(unittest.TestCase):
    def test_api_failure_reports_only_http_status(self):
        with patch.object(
            launch, "run", return_value=Mock(returncode=1, stderr="secret (HTTP 403)")
        ):
            with self.assertRaisesRegex(RuntimeError, r"HTTP 403") as error:
                launch.api("repos/me/build/actions/runners/71", "DELETE")
            self.assertNotIn("secret", str(error.exception))

    def test_refuse_non_private_or_renamed(self):
        for visibility, name in [("public", "me/build"), ("private", "other/build")]:
            with (
                patch.object(
                    launch,
                    "api",
                    return_value={"visibility": visibility, "full_name": name},
                ),
                self.assertRaises(ValueError),
            ):
                launch.check_repo("me/build")

    def test_release_mode_allows_public_but_not_renamed(self):
        with patch.object(
            launch,
            "api",
            return_value={"visibility": "public", "full_name": "me/build"},
        ):
            launch.check_repo("me/build", release=True)
        with (
            patch.object(
                launch,
                "api",
                return_value={"visibility": "public", "full_name": "other/build"},
            ),
            self.assertRaises(ValueError),
        ):
            launch.check_repo("me/build", release=True)

    def test_release_run_must_be_tag_push_of_release_workflow(self):
        good = {
            "path": ".github/workflows/release.yml",
            "event": "push",
            "head_branch": "v2.6.0-pre1",
        }
        bad = [
            dict(good, path=".github/workflows/test.yml"),
            dict(good, event="pull_request"),
            dict(good, head_branch="master"),
            dict(good, head_branch="v2.6.0; rm -rf"),
        ]
        with patch.object(launch, "api", return_value=good):
            launch.check_release_run("me/build", 5)
        for info in bad:
            with (
                self.subTest(info=info),
                patch.object(launch, "api", return_value=info),
                self.assertRaises(ValueError),
            ):
                launch.check_release_run("me/build", 5)

    def test_existing_variable_is_never_overwritten(self):
        with patch.object(
            launch,
            "api",
            return_value={"variables": [{"name": launch.VARIABLE, "value": "[]"}]},
        ) as api:
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                launch.set_variable("me/build", "specter-mac-x")
            self.assertEqual(api.call_count, 1)


SPECTERD, ELECTRON = launch.MACOS_JOBS


def jobs(*entries):
    """entries: (name, attempt, status, labels[, conclusion[, id]])"""
    out = []
    for i, (name, attempt, status, labels, *rest) in enumerate(entries):
        out.append(
            {
                "name": name,
                "id": rest[1] if len(rest) > 1 else 10 + i,
                "run_attempt": attempt,
                "status": status,
                "labels": labels,
                "conclusion": rest[0] if rest else None,
            }
        )
    return {
        "jobs": [
            {
                "name": "Build pip package",
                "id": 1,
                "status": "completed",
                "labels": ["ubuntu-latest"],
                "run_attempt": 1,
            }
        ]
        + out
    }


FAILED = jobs(
    (SPECTERD, 1, "completed", ["macos-15"], "cancelled"),
    (ELECTRON, 1, "completed", ["macos-15"], "skipped"),
)
RUN = {
    "path": ".github/workflows/release.yml",
    "event": "push",
    "head_branch": "v2.6.0-pre2",
    "status": "completed",
    "run_attempt": 1,
}
JOBS = "/runs/5/jobs?filter=latest&per_page=100"


def fake_api(responses, run=RUN, attempt_starts=True, late_attempt=False):
    """Scripted gh api: the run's attempt increases once re-run is POSTed."""
    calls = []
    state = {"attempt": run["run_attempt"]}

    def api(path, method="GET", data=None):
        calls.append((method, path, data))
        if late_attempt and path.endswith(f"/variables/{launch.VARIABLE}"):
            state["attempt"] += 1  # shows up only after wait_for_attempt gave up
        if path.endswith("/rerun-failed-jobs") and attempt_starts:
            state["attempt"] += 1
        if path == "repos/me/build/actions/runs/5":
            rerun = state["attempt"] > run["run_attempt"]
            status = "queued" if rerun else run["status"]
            return dict(run, run_attempt=state["attempt"], status=status)
        if path.endswith("/variables") and method == "POST":
            state["variable"] = data["value"]
        if path.endswith(f"/variables/{launch.VARIABLE}") and method == "DELETE":
            state.pop("variable", None)
        if method == "GET" and "variables?" in path:
            for match, response in responses:
                if match(method, path):
                    return response() if callable(response) else response
            value = state.get("variable")
            named = [{"name": launch.VARIABLE, "value": value}] if value else []
            return {"variables": named}
        if method in ("POST", "DELETE"):
            return {}
        for match, response in responses:
            if match(method, path):
                return response() if callable(response) else response
        raise AssertionError(f"unexpected {method} {path}")

    return api, calls


class FastClock:
    def __enter__(self):
        clock = itertools.count(0, 50)
        self.patches = [
            patch.object(launch.time, "sleep"),
            patch.object(launch.time, "monotonic", side_effect=lambda: next(clock)),
        ]
        for p in self.patches:
            p.start()

    def __exit__(self, *_):
        for p in self.patches:
            p.stop()


class TestReleaseHandoff(unittest.TestCase):
    def handoff(self, responses, **kwargs):
        api, calls = fake_api(responses, **kwargs)
        with patch.object(launch, "api", side_effect=api), FastClock():
            try:
                return launch.release_handoff("me/build", 5, "L"), calls
            except Exception as error:
                error.calls = calls
                raise

    def test_variable_lives_only_until_new_attempt_exists(self):
        attempt, calls = self.handoff([(lambda m, p: p.endswith(JOBS), FAILED)])
        self.assertEqual(attempt, 2)
        writes = [(m, p) for m, p, _ in calls if m != "GET"]
        self.assertEqual(
            writes,
            [
                ("POST", "repos/me/build/actions/variables"),
                ("POST", "repos/me/build/actions/runs/5/rerun-failed-jobs"),
                ("DELETE", f"repos/me/build/actions/variables/{launch.VARIABLE}"),
            ],
        )
        value = [d for m, p, d in calls if p.endswith("/variables")][0]["value"]
        self.assertEqual(value, '["L"]')

    def test_retry_cleanup_without_repeating_rerun(self):
        with patch.object(
            launch, "delete_variable", side_effect=[RuntimeError(), None]
        ) as delete:
            attempt, calls = self.handoff(
                [
                    (lambda m, p: p.endswith(JOBS), FAILED),
                ]
            )
        self.assertEqual(attempt, 2)
        self.assertEqual(delete.call_count, 2)
        self.assertEqual(sum(p.endswith("/rerun-failed-jobs") for _, p, _ in calls), 1)

    def test_failed_cleanup_warns_and_cancels_started_attempt(self):
        with patch.object(
            launch, "delete_variable", side_effect=RuntimeError()
        ) as delete, patch("sys.stderr") as err:
            with self.assertRaises(RuntimeError) as failure:
                self.handoff(
                    [
                        (lambda m, p: p.endswith(JOBS), FAILED),
                    ]
                )
        self.assertEqual(delete.call_count, 3)
        self.assertIn("gh variable delete MACOS_RUNS_ON", str(err.write.call_args_list))
        self.assertEqual(
            failure.exception.calls[-1][:2],
            ("POST", "repos/me/build/actions/runs/5/cancel"),
        )

    def test_cleanup_retry_leaves_replacement_alone(self):
        other = {"variables": [{"name": launch.VARIABLE, "value": '["o"]'}]}
        listings = iter([{"variables": []}, other])
        with patch.object(
            launch, "delete_variable", side_effect=RuntimeError()
        ) as delete:
            with self.assertRaisesRegex(ValueError, "changed; leaving it alone"):
                self.handoff(
                    [
                        (lambda m, p: p.endswith(JOBS), FAILED),
                        (lambda m, p: "variables?" in p, lambda: next(listings)),
                    ]
                )
        delete.assert_called_once()

    def test_reusable_electron_job(self):
        queued = jobs((ELECTRON + " / Package", 2, "queued", ["L"], None))
        with patch.object(launch, "api", return_value=queued):
            job = launch.next_job("me/build", 5, "L", 60, 2)
            assert job is not None
            self.assertEqual(job["name"], ELECTRON + " / Package")

    def test_running_run_is_refused_without_writes(self):
        with self.assertRaisesRegex(RuntimeError, "wait until it has finished") as e:
            self.handoff([], run=dict(RUN, status="in_progress"))
        self.assertTrue(all(m == "GET" for m, _, _ in e.exception.calls))

    def test_attempt_that_never_starts_still_deletes_variable(self):
        with patch("sys.stderr") as err:
            with self.assertRaisesRegex(RuntimeError, "did not start") as error:
                self.handoff(
                    [(lambda m, p: p.endswith(JOBS), FAILED)], attempt_starts=False
                )
        writes = [(m, p) for m, p, _ in error.exception.calls if m != "GET"]
        self.assertEqual(writes[-1][0], "DELETE")
        self.assertIn("gh run cancel 5", str(err.write.call_args_list))

    def test_lost_delete_reply_counts_as_cleaned_up(self):
        def lost_reply(repo):
            launch.api(f"repos/{repo}/actions/variables/{launch.VARIABLE}", "DELETE")
            raise RuntimeError("connection reset")

        with patch.object(launch, "delete_variable", side_effect=lost_reply):
            attempt, calls = self.handoff([(lambda m, p: p.endswith(JOBS), FAILED)])
        self.assertEqual(attempt, 2)
        self.assertFalse(any(p.endswith("/cancel") for _, p, _ in calls))

    def test_late_attempt_is_cancelled(self):
        with self.assertRaisesRegex(RuntimeError, "did not start") as error:
            self.handoff(
                [(lambda m, p: p.endswith(JOBS), FAILED)],
                attempt_starts=False,
                late_attempt=True,
            )
        self.assertEqual(
            error.exception.calls[-1][:2],
            ("POST", "repos/me/build/actions/runs/5/cancel"),
        )

    def test_finished_run_without_electron_job_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "finished without"):
            self.handoff([(lambda m, p: p.endswith(JOBS), jobs())])

    def test_succeeded_electron_job_is_not_rebuilt(self):
        done = jobs((ELECTRON, 1, "completed", ["macos-15"], "success"))
        with self.assertRaisesRegex(RuntimeError, "already succeeded") as error:
            self.handoff([(lambda m, p: p.endswith(JOBS), done)])
        self.assertTrue(all(m == "GET" for m, _, _ in error.exception.calls))


class TestNextJob(unittest.TestCase):
    def next_jobs(self, polls):
        polls = iter(polls)
        api, _ = fake_api([(lambda m, p: p.endswith(JOBS), lambda: next(polls))])
        with patch.object(launch, "api", side_effect=api), FastClock():
            return launch.next_job("me/build", 5, "L", 3600, 2)

    def test_serves_specterd_first_and_ignores_stale_attempt(self):
        job = self.next_jobs(
            [
                FAILED,  # old attempt still listed
                jobs(
                    (SPECTERD, 2, "queued", ["L"]),
                    (ELECTRON, 1, "completed", ["macos-15"], "skipped"),
                ),
            ]
        )
        self.assertEqual(job["name"], SPECTERD)

    def test_waits_for_electron_to_be_listed(self):
        job = self.next_jobs(
            [
                jobs(
                    (SPECTERD, 2, "completed", ["L"], "success")
                ),  # Electron not listed yet
                jobs(
                    (SPECTERD, 2, "completed", ["L"], "success"),
                    (ELECTRON, 2, "queued", ["L"]),
                ),
            ]
        )
        self.assertEqual(job["name"], ELECTRON)

    def test_kept_specterd_from_earlier_attempt_is_not_served(self):
        job = self.next_jobs(
            [
                jobs(
                    (SPECTERD, 1, "completed", ["macos-15"], "success"),
                    (ELECTRON, 2, "queued", ["L"]),
                )
            ]
        )
        self.assertEqual(job["name"], ELECTRON)

    def test_returns_none_once_electron_completed(self):
        self.assertIsNone(
            self.next_jobs(
                [
                    jobs(
                        (SPECTERD, 2, "completed", ["L"], "success"),
                        (ELECTRON, 2, "completed", ["L"], "success"),
                    )
                ]
            )
        )

    def test_job_routed_elsewhere_fails_with_hint(self):
        with self.assertRaisesRegex(RuntimeError, "does the tagged release.yml"):
            self.next_jobs([jobs((SPECTERD, 2, "queued", ["macos-15"]))])


class TestReleaseSession(unittest.TestCase):
    def session(self, served, fail_on=None):
        queue = iter(served + [None])
        ran = []

        def vm_job(repo, label, job_id):
            ran.append(job_id)
            if job_id == fail_on:
                raise RuntimeError("job failed")

        with (
            patch.object(launch, "check_repo"),
            patch.object(launch, "release_handoff", return_value=2),
            patch.object(launch, "next_job", side_effect=lambda *a: next(queue)),
            patch.object(launch, "vm_job", side_effect=vm_job),
            patch.object(launch, "api") as api,
        ):
            try:
                launch.session("me/build", release_run=5)
            finally:
                self.ran, self.api = ran, api

    def test_one_vm_per_macos_job_in_order(self):
        self.session([{"name": SPECTERD, "id": 11}, {"name": ELECTRON, "id": 12}])
        self.assertEqual(self.ran, [11, 12])
        self.api.assert_not_called()

    def test_failure_cancels_run_and_stops(self):
        with self.assertRaisesRegex(RuntimeError, "job failed"):
            self.session(
                [{"name": SPECTERD, "id": 11}, {"name": ELECTRON, "id": 12}], fail_on=11
            )
        self.assertEqual(self.ran, [11])
        self.api.assert_called_once_with("repos/me/build/actions/runs/5/cancel", "POST")


class TestVm(unittest.TestCase):
    def test_runner_that_took_another_job_is_reported(self):
        with patch.object(launch, "api", return_value={"runner_name": "someone-else"}):
            with self.assertRaisesRegex(RuntimeError, "may have taken another job"):
                launch.check_job_ran_here("me/build", 9, "specter-abc")

    def test_failed_job_is_reported(self):
        with patch.object(
            launch,
            "api",
            return_value={
                "runner_name": "specter-abc",
                "status": "completed",
                "conclusion": "failure",
            },
        ):
            with self.assertRaisesRegex(RuntimeError, "failure"):
                launch.check_job_ran_here("me/build", 9, "specter-abc")

    def test_release_vm_checks_queue_and_registers_only_our_label(self):
        with (
            patch.object(launch, "other_queued_jobs", return_value=[]) as others,
            patch.object(launch, "check_job_ran_here"),
            patch.object(launch, "boot"),
            patch.object(launch, "run", return_value=Mock(returncode=0)),
            patch.object(launch.subprocess, "Popen") as start,
            patch.object(launch, "api") as api,
        ):
            start.return_value.poll.return_value = None
            api.return_value = {"runner": {"id": 71}, "encoded_jit_config": "x"}
            launch.vm_job("me/build", "specter-mac-x", 12)
            others.assert_called_once_with("me/build", "specter-mac-x", 12)
            jit = [c for c in api.call_args_list if "jitconfig" in c.args[0]][0]
            self.assertEqual(jit.args[2]["labels"], ["specter-mac-x"])

    def test_other_queued_job_with_label_refuses(self):
        with (
            patch.object(launch, "other_queued_jobs", return_value=[4]),
            patch.object(launch, "boot"),
            patch.object(launch, "run", return_value=Mock(returncode=0)),
            patch.object(launch.subprocess, "Popen") as start,
            patch.object(launch, "api") as api,
        ):
            start.return_value.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, r"Other jobs \[4\]"):
                launch.vm_job("me/build", "specter-mac-x", 12)
            self.assertNotIn("jitconfig", str(api.call_args_list))

    def test_other_queued_jobs_finds_foreign_job_with_label(self):
        def api(path, method="GET", data=None):
            if "status=queued" in path:
                return {"workflow_runs": [{"id": 77}, {"id": 5}]}
            if "actions/runs?status=" in path:
                return {"workflow_runs": []}
            if "/runs/77/" in path:
                return jobs((SPECTERD, 1, "queued", ["L"], None, 4))
            return jobs((SPECTERD, 2, "queued", ["L"], None, 9))

        with patch.object(launch, "api", side_effect=api):
            self.assertEqual(launch.other_queued_jobs("me/build", "L", 9), [4])

    def test_lifecycle(self):
        for error in [None, subprocess.TimeoutExpired("guest", 1), KeyboardInterrupt()]:
            with (
                self.subTest(error=error),
                patch.object(launch, "run") as run,
                patch.object(launch.subprocess, "Popen") as start,
                patch.object(launch, "api") as api,
            ):
                start.return_value.poll.return_value = None
                api.side_effect = [
                    {"visibility": "private", "full_name": "me/build"},
                    {"runner": {"id": 71}, "encoded_jit_config": "dummy"},
                    None,
                ]

                def command(*args, error=error, **kwargs):
                    if "-i" in args and error:
                        raise error
                    return Mock(returncode=0)

                run.side_effect = command
                if error:
                    with self.assertRaises(type(error)):
                        launch.session("me/build")
                else:
                    launch.session("me/build")
                calls = run.call_args_list
                vm = calls[0].args[-1]
                self.assertIn("--net-softnet", start.call_args.args[0])
                self.assertIn("--no-clipboard", start.call_args.args[0])
                self.assertEqual(calls[-1].args, ("tart", "delete", vm))
                self.assertEqual(
                    api.call_args.args, ("repos/me/build/actions/runners/71", "DELETE")
                )
                self.assertNotIn("dummy", str([c.args for c in calls]))
                self.assertEqual(
                    [c.kwargs["input"] for c in calls if "-i" in c.args], ["dummy\n"]
                )

    def test_stop_timeout_kills_guest_before_retrying_delete(self):
        with (
            patch.object(launch, "run") as run,
            patch.object(launch.subprocess, "Popen") as start,
            patch.object(launch, "boot"),
        ):
            start.return_value.poll.return_value = None
            events = []

            def command(*args, **kwargs):
                events.append(args[:2])
                if args[:2] == ("tart", "stop"):
                    self.assertEqual(
                        launch.signal.getsignal(launch.signal.SIGINT),
                        launch.signal.SIG_IGN,
                    )
                    self.assertTrue(kwargs["start_new_session"])
                    raise subprocess.TimeoutExpired("tart stop", 20)
                if args[:2] == ("tart", "delete"):
                    self.assertTrue(kwargs["start_new_session"])
                    return Mock(returncode=int(events.count(("tart", "delete")) == 1))
                return Mock(returncode=0)

            run.side_effect = command
            start.return_value.kill.side_effect = lambda: events.append(
                ("process", "kill")
            )
            start.return_value.wait.side_effect = lambda **_: events.append(
                ("process", "wait")
            )
            with patch.object(launch.time, "sleep") as sleep:
                launch.session(None)
            sleep.assert_called_once_with(2)
            self.assertLess(
                events.index(("process", "kill")), events.index(("tart", "delete"))
            )
            self.assertEqual(events.count(("tart", "delete")), 2)

    def test_process_wait_timeout_also_kills_guest(self):
        with (
            patch.object(launch, "run", return_value=Mock(returncode=0)),
            patch.object(launch.subprocess, "Popen") as start,
            patch.object(launch, "boot"),
        ):
            start.return_value.poll.return_value = None
            start.return_value.wait.side_effect = [
                subprocess.TimeoutExpired("tart run", 20),
                None,
            ]
            launch.session(None)
            start.return_value.kill.assert_called_once_with()
            self.assertEqual(start.return_value.wait.call_count, 2)

    def test_interrupted_clone_attempts_deletion(self):
        with patch.object(launch, "run") as run:
            run.side_effect = [
                subprocess.TimeoutExpired("tart clone", 300),
                Mock(returncode=0),
            ]
            with self.assertRaises(subprocess.TimeoutExpired):
                launch.session(None)
            self.assertEqual(run.call_args_list[-1].args[:2], ("tart", "delete"))

    def test_failed_clone_without_vm_does_not_hide_clone_error(self):
        with patch.object(launch, "run") as run, patch.object(launch.time, "sleep"):
            run.side_effect = [
                subprocess.TimeoutExpired("tart clone", 300),
                Mock(returncode=1),
                Mock(returncode=1),
            ]
            with self.assertRaises(subprocess.TimeoutExpired):
                launch.session(None)
            self.assertEqual(run.call_count, 3)

    def test_delete_failure_still_deregisters_runner(self):
        with (
            patch.object(launch, "run") as run,
            patch.object(launch.subprocess, "Popen") as start,
            patch.object(launch, "api") as api,
        ):
            start.return_value.poll.return_value = None
            api.side_effect = [
                {"visibility": "private", "full_name": "me/build"},
                {"runner": {"id": 71}, "encoded_jit_config": "dummy"},
                None,
            ]
            run.side_effect = lambda *args, **kwargs: Mock(
                returncode=1 if args[:2] == ("tart", "delete") else 0
            )
            with patch.object(launch.time, "sleep"):
                with self.assertRaisesRegex(
                    RuntimeError, "Could not delete disposable VM"
                ):
                    launch.session("me/build")
            self.assertEqual(
                len(
                    [c for c in run.call_args_list if c.args[:2] == ("tart", "delete")]
                ),
                2,
            )
            self.assertEqual(api.call_args.args[-1], "DELETE")
