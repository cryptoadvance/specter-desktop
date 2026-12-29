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
