"""Removes a jail's staging folder when its supervisor dies before it can.

``python -I -S _janitor.py <folder>``, with stdin a pipe whose write end only
the supervisor holds. The pipe closes however the supervisor ends, SIGKILL
included. The supervisor starts this process in a session of its own, so a
signal to the caller's process group does not reach it.

Only the folder that was there at start, owned by this user, is removed: not a
link, and not another folder that has taken the name since.

Standalone: standard library only, run by path without ``site``.
"""

import os
import shutil
import sys


def main(argv: list[str]) -> int:
    folder = argv[1]
    # Held open to the end, so its inode number cannot be given to another.
    held = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    staged = os.fstat(held)
    if staged.st_uid != os.getuid():
        return 1
    while os.read(0, 4096):
        pass
    try:
        now = os.lstat(folder)
    except FileNotFoundError:
        return 0
    if (now.st_dev, now.st_ino) != (staged.st_dev, staged.st_ino):
        return 1
    shutil.rmtree(folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
