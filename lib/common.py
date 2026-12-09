"""Shared file I/O and page walking for the archive stages.

An archive shares most of its files with the WordPress install it was built
from: with COPY_MODE=hardlink, writing to an archive file in place would also
change the install's copy. Every write here unlinks a hard-linked file first,
so the archive gets a file of its own.

Archive content is read and written with surrogateescape, so bytes that are
not UTF-8 survive a read and a write unchanged. Logs and reports, which are
read for display only, pass errors='replace'. The error handler is explicit at
every call site.
"""

import os
import stat
import tempfile
from collections.abc import Iterator, Sequence
from typing import NamedTuple


class Site(NamedTuple):
    """An archive's root folder, its URL and its path below the URL's host."""

    root: str
    url: str
    sub: str


def _prepare(path: str | os.PathLike[str]) -> str:
    return os.fspath(path)


def _not_a_link(path: str) -> None:
    try:
        linked = os.stat(path).st_nlink > 1
    except FileNotFoundError:
        return
    if linked:
        os.unlink(path)


def read_text(path: str | os.PathLike[str], errors: str = 'surrogateescape') -> str:
    with open(_prepare(path), encoding='utf-8', errors=errors) as fh:
        return fh.read()


def write_text(
    path: str | os.PathLike[str], text: str, errors: str = 'surrogateescape'
) -> None:
    path = _prepare(path)
    _not_a_link(path)
    with open(path, 'w', encoding='utf-8', errors=errors) as fh:
        fh.write(text)


def write_bytes(path: str | os.PathLike[str], data: bytes) -> None:
    path = _prepare(path)
    _not_a_link(path)
    with open(path, 'wb') as fh:
        fh.write(data)


def _umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


def write_atomic(
    path: str | os.PathLike[str],
    data: str | bytes,
    *,
    errors: str = 'surrogateescape',
    mode: int | None = None,
) -> None:
    """Replace PATH with DATA in one step, through a unique hidden temp file.

    The temp file is in the same folder as PATH, so the replace never crosses
    a filesystem. An existing file's mode is kept unless MODE is given; a new
    file gets the mode an ordinary open would. A hard link at PATH is replaced,
    not written through: the other name keeps its bytes.
    """
    path = _prepare(path)
    folder = os.path.dirname(path) or '.'
    try:
        kept = stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        kept = None
    fd, tmp = tempfile.mkstemp(
        dir=folder, prefix='.' + os.path.basename(path) + '.', suffix='.tmp'
    )
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(data.encode('utf-8', errors) if isinstance(data, str) else data)
        wanted = mode if mode is not None else kept
        os.chmod(tmp, wanted if wanted is not None else 0o666 & ~_umask())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def walk_files(
    root: str | os.PathLike[str],
    suffixes: str | Sequence[str] | None = None,
    *,
    casefold: bool = False,
    skip_archive: bool = True,
) -> Iterator[str]:
    """Every file below ROOT with one of SUFFIXES, or every file if None.

    A folder named .archive is left out when SKIP_ARCHIVE is true. With
    CASEFOLD, the suffix match ignores case."""
    wanted = None
    if suffixes is not None:
        wanted = (suffixes,) if isinstance(suffixes, str) else tuple(suffixes)
        if casefold:
            wanted = tuple(x.lower() for x in wanted)
    for folder, dirs, files in os.walk(root):
        if skip_archive:
            dirs[:] = [x for x in dirs if x != '.archive']
        for name in files:
            if wanted is None:
                yield os.path.join(folder, name)
            else:
                compared = name.lower() if casefold else name
                if compared.endswith(wanted):
                    yield os.path.join(folder, name)


def walk_pages(root: str | os.PathLike[str]) -> Iterator[str]:
    """Every .html page below ROOT, in os.walk order, .archive left out."""
    yield from walk_files(root, '.html')
