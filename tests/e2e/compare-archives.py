"""Compare the paths and contents produced by two builds of the fixture."""

import difflib
import re
import sys
from pathlib import Path


def contents(root):
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        # wget.log contains wall-clock timestamps, transfer timings and rates.
        # Compare all other reports. Compare directories and file contents only,
        # since inode numbers and filesystem timestamps depend on when and
        # where the build ran.
        if relative == Path('.archive/wget.log'):
            continue
        data = path.read_bytes() if path.is_file() else None
        if data is not None and path.suffix == '.html':
            # Strip only the build date in the tool's two provenance fields.
            data = re.sub(
                rb'(\n     Archived(?: by [^\n]+)? on )\d{4}-\d{2}-\d{2}',
                rb'\g<1>DATE',
                data,
            )
            data = re.sub(
                rb'(static archive \(wp-static-archive [^,]+, )\d{4}-\d{2}-\d{2}',
                rb'\g<1>DATE',
                data,
            )
        if data is not None and relative == Path('.archive/report.json'):
            # Each published build is in a folder of its own, named by its time.
            data = re.sub(
                rb'("output": "[^"]*\.builds/)\d{8}-\d{6}/', rb'\g<1>TIME/', data
            )
        yield relative, data


first, second = [dict(contents(Path(arg))) for arg in sys.argv[1:]]
changes = [
    path
    for path in sorted(first.keys() | second.keys())
    if path not in first or path not in second or first[path] != second[path]
]
if changes:
    # Show how the first few text files differ, so a failure in CI says why.
    shown = []
    for path in changes[:3]:
        a, b = first.get(path), second.get(path)
        if a is None or b is None or b'\0' in a + b:
            continue
        diff = difflib.unified_diff(
            a.decode('utf-8', 'replace').splitlines(),
            b.decode('utf-8', 'replace').splitlines(),
            f'first/{path}',
            f'second/{path}',
            lineterm='',
            n=1,
        )
        shown += list(diff)[:40]
    sys.exit(
        'Rebuild changed archive entries:\n'
        + '\n'.join(map(str, changes))
        + ('\n\n' + '\n'.join(shown) if shown else '')
    )
