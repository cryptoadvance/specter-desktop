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
            launch, "api", return_value={"variables": [{"name": launch.VARIABLE}]}
        ) as api:
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                launch.set_variable("me/build", "specter-mac-x")
            self.assertEqual(api.call_count, 1)


def job(attempt, status, labels, conclusion=None, job_id=9):
    return {
        "jobs": [
            {
                "name": "Build specterd (macOS arm64)",
                "id": 1,
                "status": "completed",
                "labels": ["macos-15"],
            },
            {
                "name": launch.ELECTRON_JOB,
                "id": job_id,
                "run_attempt": attempt,
                "status": status,
                "labels": labels,
                "conclusion": conclusion,
            },
        ]
    }


class TestReleaseHandoff(unittest.TestCase):
    RUN = {
        "path": ".github/workflows/release.yml",
        "event": "push",
        "head_branch": "v2.6.0-pre2",
        "status": "completed",
        "run_attempt": 2,
    }

    def handoff(self, responses, attempts=None):
        calls = []
        state = {"attempt": self.RUN["run_attempt"]}

        def api(path, method="GET", data=None):
            calls.append((method, path, data))
            if path.endswith("/rerun-failed-jobs") and attempts is None:
                state["attempt"] += 1
            if path == "repos/me/build/actions/runs/5":
                return dict(self.RUN_OVERRIDE, run_attempt=state["attempt"])
            for match, response in responses:
                if match(method, path):
                    return response() if callable(response) else response
            raise AssertionError(f"unexpected {method} {path}")

        clock = itertools.count(0, 50)
        with patch.object(launch, "api", side_effect=api), patch.object(
            launch.time, "sleep"
        ), patch.object(launch.time, "monotonic", side_effect=lambda: next(clock)):
            try:
                return launch.release_handoff("me/build", 5, "L", 600), calls
            except Exception as error:
                error.calls = calls
                raise

    RUN_OVERRIDE = RUN
    JOBS = "/runs/5/jobs?filter=latest&per_page=100"
    WRITES = [
        (lambda m, p: m == "GET" and "variables?" in p, {"variables": []}),
        (lambda m, p: m in ("POST", "DELETE"), {}),
    ]

    def test_variable_lives_only_until_new_attempt_exists(self):
        polls = iter(
            [
                job(2, "completed", ["macos-15"], "cancelled"),  # pre-check
                job(2, "completed", ["macos-15"], "cancelled"),  # stale
                {"jobs": job(3, "queued", [])["jobs"][:1]},  # waits on needs
                job(3, "queued", ["L"]),
            ]
        )
        job_id, calls = self.handoff(
            [(lambda m, p: p.endswith(self.JOBS), lambda: next(polls))] + self.WRITES
        )
        self.assertEqual(job_id, 9)
        writes = [(m, p) for m, p, _ in calls if m != "GET"]
        self.assertEqual(
            writes,
            [
                ("POST", "repos/me/build/actions/variables"),
                ("POST", "repos/me/build/actions/runs/5/rerun-failed-jobs"),
                ("DELETE", f"repos/me/build/actions/variables/{launch.VARIABLE}"),
            ],
        )
        paths = [p for _, p, _ in calls]
        deleted = paths.index(f"repos/me/build/actions/variables/{launch.VARIABLE}")
        polled = [i for i, p in enumerate(paths) if p.endswith(self.JOBS)]
        self.assertEqual(len([i for i in polled if i < deleted]), 1)  # pre-check only
        value = [d for m, p, d in calls if p.endswith("/variables")][0]["value"]
        self.assertEqual(value, '["L"]')

    def test_running_run_is_refused_without_writes(self):
        self.RUN_OVERRIDE = dict(self.RUN, status="in_progress")
        with self.assertRaisesRegex(RuntimeError, "wait until it has finished") as e:
            self.handoff(self.WRITES)
        self.assertTrue(all(m == "GET" for m, _, _ in e.exception.calls))

    def test_attempt_that_never_starts_still_deletes_variable(self):
        with self.assertRaisesRegex(RuntimeError, "did not start") as error:
            self.handoff(
                [
                    (
                        lambda m, p: p.endswith(self.JOBS),
                        job(2, "completed", ["macos-15"], "cancelled"),
                    )
                ]
                + self.WRITES,
                attempts="stuck",
            )
        self.assertEqual(error.exception.calls[-1][0], "DELETE")

    def test_job_routed_elsewhere_fails_with_hint(self):
        polls = iter(
            [
                job(2, "completed", ["macos-15"], "cancelled"),
                job(3, "queued", ["macos-15"]),
            ]
        )
        with self.assertRaisesRegex(RuntimeError, "does the tagged release.yml"):
            self.handoff(
                [(lambda m, p: p.endswith(self.JOBS), lambda: next(polls))]
                + self.WRITES
            )

    def test_failure_after_handoff_cancels_run(self):
        # The job waits for a label nothing else will serve; cancel it.
        with (
            patch.object(launch, "check_repo"),
            patch.object(launch, "release_handoff", return_value=9),
            patch.object(launch, "api") as api,
            patch.object(launch, "run") as run,
            patch.object(launch.time, "sleep"),
        ):
            run.side_effect = [
                subprocess.TimeoutExpired("tart clone", 300),
                Mock(returncode=0),
            ]
            with self.assertRaises(subprocess.TimeoutExpired):
                launch.session("me/build", release_run=5)
            api.assert_called_once_with("repos/me/build/actions/runs/5/cancel", "POST")

    def test_successful_job_does_not_cancel_run(self):
        with (
            patch.object(launch, "check_repo"),
            patch.object(launch, "release_handoff", return_value=9),
            patch.object(launch, "other_queued_jobs", return_value=[]),
            patch.object(launch, "check_job_ran_here"),
            patch.object(launch, "boot"),
            patch.object(launch, "run", return_value=Mock(returncode=0)),
            patch.object(launch.subprocess, "Popen") as start,
            patch.object(launch, "api") as api,
        ):
            start.return_value.poll.return_value = None
            api.return_value = {"runner": {"id": 71}, "encoded_jit_config": "x"}
            launch.session("me/build", release_run=5)
            self.assertNotIn("cancel", str(api.call_args_list))
            jit = [c for c in api.call_args_list if "jitconfig" in c.args[0]][0]
            self.assertTrue(jit.args[2]["labels"][0].startswith("specter-mac-"))

    def test_other_queued_job_with_label_is_found(self):
        def api(path, method="GET", data=None):
            if "status=queued" in path:
                return {"workflow_runs": [{"id": 77}, {"id": 5}]}
            if "actions/runs?status=" in path:
                return {"workflow_runs": []}
            if "/runs/77/" in path:
                return job(1, "queued", ["L"], job_id=4)
            return job(3, "queued", ["L"])

        with patch.object(launch, "api", side_effect=api):
            self.assertEqual(launch.other_queued_jobs("me/build", "L", 9), [4])

    def test_finished_run_without_electron_job_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "finished without"):
            self.handoff(
                [
                    (lambda m, p: p == "repos/me/build/actions/runs/5", self.RUN),
                    (lambda m, p: "/jobs?" in p, {"jobs": []}),
                ]
            )

    def test_succeeded_job_is_not_rebuilt(self):
        with self.assertRaisesRegex(RuntimeError, "already succeeded") as error:
            self.handoff(
                [
                    (lambda m, p: p == "repos/me/build/actions/runs/5", self.RUN),
                    (
                        lambda m, p: "/jobs?" in p,
                        job(2, "completed", ["macos-15"], "success"),
                    ),
                ]
            )
        self.assertTrue(all(m == "GET" for m, _, _ in error.exception.calls))

    def test_runner_that_took_another_job_is_reported(self):
        with patch.object(launch, "api", return_value={"runner_name": "someone-else"}):
            with self.assertRaisesRegex(RuntimeError, "may have taken another job"):
                launch.check_job_ran_here("me/build", 9, "specter-abc")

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
