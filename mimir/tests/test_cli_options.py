"""The options of the ``mimir`` command."""
from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

from mimir.client.ui.cli import main as cli


def _start(*argv: str) -> mock.AsyncMock:
    """Run the console entry point on *argv*; the session it would have opened."""
    with mock.patch("sys.argv", ["mimir", *argv]), \
            mock.patch.object(cli, "main", new_callable=mock.AsyncMock) as session:
        cli.main_sync()
    return session


class CliOptionsTests(unittest.TestCase):
    def test_the_model_is_read(self):
        _start("--model", "m").assert_awaited_once_with(model="m")

    def test_an_option_is_not_guessed_from_its_first_letters(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stopped:
            _start("--mode", "plan")
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("--mode", err.getvalue())


if __name__ == "__main__":
    unittest.main()
