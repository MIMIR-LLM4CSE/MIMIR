"""A file to edit, in a directory the files server is rooted at."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from mimir.servers.workspace import server_files

from .files import write


class EditCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        rooted = mock.patch.object(server_files, "ROOT_DIR_ABS", self.root)
        rooted.start()
        self.addCleanup(rooted.stop)

    def _write(self, text: str, name: str = "t.py") -> str:
        path = os.path.join(self.root, name)
        write(path, text)
        return path
