"""One way to write a file that holds secrets.

``open(path, 'w')`` creates a file every local account can read, and tightening
it afterwards leaves a moment where it still could be. It also writes through a
link, and most of these files sit in a directory the app itself can change.
"""

import os
from typing import Optional, Union


def write_secret_file(path: str, content: Union[str, bytes], *, mode: Optional[int] = 0o600,
                      group: Optional[int] = None) -> None:
    """Write *content* to *path*, readable by its owner only.

    A file that already exists is rewritten in place, so a container that has
    it mounted keeps seeing it, and its mode is tightened before the new
    content goes in. A link at *path* is replaced, never followed.

    *mode* and *group* are for the few files a service account has to read
    too (``0o640`` and that account's group). ``mode=None`` keeps the mode of
    a file that is already there, for one whose other readers are not known.
    """
    data = content.encode('utf-8') if isinstance(content, str) else content
    if os.path.islink(path):
        os.unlink(path)
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    # 0600 until the group is right, so no other group ever gets a look.
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, 'wb') as handle:
        if os.name != 'nt' and mode is not None:
            os.fchmod(fd, 0o600)
            if group is not None:
                os.fchown(fd, -1, group)
            if mode != 0o600:
                os.fchmod(fd, mode)
        handle.truncate(0)
        handle.write(data)


def is_inside(root: str, path: str) -> bool:
    """Whether *path* is *root* or below it once every link is followed."""
    root, path = os.path.realpath(root), os.path.realpath(path)
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:  # different drives
        return False


def open_inside(root: str, name: str):
    """Open *name* under *root* as text, unless a link takes it out of there.

    For files a repository or an app supplies: the panel reads as root, and a
    ``Procfile`` that links to its own config would be read and shown."""
    path = os.path.join(root, name)
    if not is_inside(root, path):
        raise PermissionError(f'{name} is a link that leads out of its folder')
    return open(path, 'r', encoding='utf-8')


def tighten(path: str, mode: int = 0o600) -> None:
    """Take read access away from everyone else on a file written before.

    Best effort: a missing file or one we do not own is left as it is."""
    if os.name == 'nt' or os.path.islink(path):
        return
    try:
        current = os.stat(path).st_mode & 0o777
        if current & ~mode:
            os.chmod(path, current & mode)
    except OSError:
        pass
