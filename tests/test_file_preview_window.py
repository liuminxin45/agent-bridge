import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import workspace_fs as fs


class FilePreviewWindowTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / 'preview.py'

    def info(self, line=0):
        link = str(self.path) + (f'#L{line}' if line else '')
        return fs.inspect_local_file(link, ws=str(self.path.parent), allowed_roots=[str(self.path.parent)])

    def test_window_preserves_numbering_across_oversized_lines(self):
        self.path.write_text("first\n" + ("代" * 150) + "\nlast", encoding="utf8")
        with patch.object(fs, 'LOCAL_PREVIEW_MAX_BYTES', 64):
            self.assertEqual(self.info()['content'], "first")
            middle = self.info(2)
            self.assertTrue(middle['windowClipped'])
            self.assertEqual(middle['content'], "代" * 21)
            self.assertEqual(middle['windowStartLine'], 2)
            self.assertEqual(self.info(3)['content'], 'last')
            self.assertEqual(self.info(3)['windowStartLine'], 3)

    def test_paging_limits_and_target(self):
        self.path.write_text("\n".join(str(i) for i in range(1, 901)), encoding="utf8")
        with patch.object(fs, 'LOCAL_PREVIEW_MAX_BYTES', 2400):
            self.assertEqual(len(self.info()['content'].splitlines()), 451)
            window = self.info(690)
            self.assertEqual(window['totalLines'], 900)
            self.assertEqual(window['content'].splitlines()[690 - window['windowStartLine']], "690")
            self.assertTrue(window['windowPaging'])
            with patch.object(fs, 'LOCAL_WINDOW_SCAN_MAX_BYTES', 3000):
                self.assertFalse(self.info(690)['windowPaging'])
