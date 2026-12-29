import subprocess
import unittest
from unittest.mock import Mock, patch

import launch


class TestRunner(unittest.TestCase):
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
