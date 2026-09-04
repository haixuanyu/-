import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server.paths import SOURCE_ROOT, resource_root


class DesktopResourceRootTests(unittest.TestCase):
    def test_default_resource_root_is_the_source_checkout(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WUZIDITU_RESOURCE_DIR", None)
            self.assertEqual(resource_root(), SOURCE_ROOT)

    def test_configured_resource_root_is_absolute_and_expanded(self):
        with tempfile.TemporaryDirectory(prefix="wuziditu-resource-") as directory:
            configured = str(Path(directory) / "assets")
            with patch.dict(os.environ, {"WUZIDITU_RESOURCE_DIR": configured}):
                self.assertEqual(resource_root(), Path(configured).resolve())


if __name__ == "__main__":
    unittest.main()
