import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, call, patch

audit = import_module("audit-dependencies")


class AuditTest(unittest.TestCase):
    def test_tag_lookup_outage(self):
        feed = Mock(return_value={})
        first = audit.Source("first", "repo1", "v{version}", feed)
        second = audit.Source("second", "repo2", "v{version}", feed)
        config = audit.Config([], [first, second], {})
        failure = subprocess.CalledProcessError(128, "git ls-remote")
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory).joinpath("summary")
            with (
                redirect_stdout(io.StringIO()) as output,
                patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(summary)),
                patch("time.sleep") as sleep,
                patch("subprocess.check_output") as git,
            ):
                git.side_effect = [
                    failure,
                    failure,
                    failure,
                    subprocess.TimeoutExpired("git ls-remote", 30),
                    "abc\trefs/tags/v2.0\n",
                ]
                with self.assertRaises(SystemExit) as exit:
                    audit.audit_sources(config, {"first": "1.0", "second": "2.0"})
            self.assertEqual(exit.exception.code, 1)
            self.assertEqual(sleep.call_args_list, [call(2), call(4), call(2)])
            feed.assert_called_once_with(second, "2.0", "abc")
            self.assertIn("::error::Audit incomplete", output.getvalue())
            self.assertIn(
                "first 1.0 | | Tag lookup failed | Audit incomplete",
                summary.read_text(),
            )
