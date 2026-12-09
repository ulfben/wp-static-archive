"""lib/media.py: the MP4 box check before a Flash video is renamed."""

import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))

import media  # noqa: E402


def box(kind, payload=b'', extended=False):
    if extended:
        return struct.pack('>I4sQ', 1, kind, 16 + len(payload)) + payload
    return struct.pack('>I4s', 8 + len(payload), kind) + payload


class MoovFirst(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def file(self, data):
        path = self.root / 'video.mp4'
        path.write_bytes(data)
        return path

    def test_moov_before_mdat(self):
        self.assertTrue(
            media.moov_first(self.file(box(b'ftyp') + box(b'moov') + box(b'mdat')))
        )

    def test_mdat_before_moov(self):
        self.assertFalse(
            media.moov_first(self.file(box(b'ftyp') + box(b'mdat') + box(b'moov')))
        )

    def test_truncated_header(self):
        self.assertFalse(media.moov_first(self.file(b'\x00\x00\x00')))

    def test_truncated_extended_size(self):
        self.assertFalse(
            media.moov_first(self.file(struct.pack('>I4s', 1, b'free') + b'\x00\x00'))
        )

    def test_extended_size_box_is_skipped(self):
        data = box(b'free', b'xx', extended=True) + box(b'moov') + box(b'mdat')
        self.assertTrue(media.moov_first(self.file(data)))

    def test_extended_size_mdat_comes_first(self):
        data = box(b'mdat', b'xx', extended=True) + box(b'moov')
        self.assertFalse(media.moov_first(self.file(data)))

    def test_a_zero_size_is_invalid(self):
        self.assertFalse(media.moov_first(self.file(struct.pack('>I4s', 0, b'free'))))

    def test_a_size_below_the_header_is_invalid(self):
        self.assertFalse(media.moov_first(self.file(struct.pack('>I4s', 4, b'free'))))

    def test_box_payload_is_not_scanned(self):
        data = box(b'free', b'moov', extended=True) + box(b'moov')
        self.assertTrue(media.moov_first(self.file(data)))

    def test_cli_exit_status_is_the_answer(self):
        first = self.root / 'first.mp4'
        first.write_bytes(box(b'moov') + box(b'mdat'))
        later = self.root / 'later.mp4'
        later.write_bytes(box(b'mdat') + box(b'moov'))
        script = os.path.join(ROOT, 'lib', 'media.py')
        self.assertEqual(
            0,
            subprocess.run(
                [sys.executable, '-I', script, 'moov-first', str(first)]
            ).returncode,
        )
        self.assertEqual(
            1,
            subprocess.run(
                [sys.executable, '-I', script, 'moov-first', str(later)]
            ).returncode,
        )
        self.assertEqual(
            2,
            subprocess.run(
                [
                    sys.executable,
                    '-I',
                    script,
                    'moov-first',
                    str(self.root / 'gone.mp4'),
                ]
            ).returncode,
        )


if __name__ == '__main__':
    unittest.main()
