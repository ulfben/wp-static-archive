#!/usr/bin/env python3
"""lib/media.py: the media checks build.sh makes before it converts a video.

`moov_first` answers whether an MP4's index (`moov`) comes before its media
data (`mdat`). A Flash .f4v that is already H.264/AAC with its index first is
an MP4 inside and is renamed rather than remuxed.
"""

import argparse
import struct
import sys


def moov_first(path):
    """True if PATH's first moov box comes before its first mdat box.

    Walks the top-level boxes by their size, including the 64-bit extended
    size (a 32-bit size of 1 followed by a 64-bit largesize). A truncated or
    invalid box, or a size of 0 ("to the end of the file"), means no."""
    with open(path, 'rb') as f:
        while True:
            header = f.read(8)
            if len(header) < 8:
                return False
            size, kind = struct.unpack('>I4s', header)
            if kind == b'moov':
                return True
            if kind == b'mdat':
                return False
            if size == 1:
                large = f.read(8)
                if len(large) < 8:
                    return False
                size = struct.unpack('>Q', large)[0]
                if size < 16:
                    return False
                f.seek(size - 16, 1)
            else:
                if size < 8:
                    return False
                f.seek(size - 8, 1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('command', choices=('moov-first',))
    ap.add_argument('path', help='the MP4 or F4V file')
    args = ap.parse_args(argv)
    try:
        first = moov_first(args.path)
    except OSError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0 if first else 1


if __name__ == '__main__':
    sys.exit(main())
