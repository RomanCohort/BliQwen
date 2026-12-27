#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Cross-machine-safe manifest paths and atomic success publication."""
from contextlib import contextmanager
import errno
import io
import json
import os
from pathlib import Path
import time


def posix_relpath(path, start):
    """Manifest paths cross Windows -> Linux scp, so always emit POSIX separators."""
    return os.path.relpath(path, start).replace("\\", "/")


def invalidate_success_manifest(manifest, history_dir, reason):
    """Preserve an old success report, then remove it from the success path."""
    if not os.path.exists(manifest):
        return None
    os.makedirs(history_dir, exist_ok=True)
    stamp = "%s-%d-%d" % (
        time.strftime("%Y%m%d-%H%M%S"), os.getpid(), time.time_ns() % 1000000
    )
    target = os.path.join(history_dir, "%s-%s.json" % (stamp, reason))
    os.replace(manifest, target)
    return target


def write_manifest_atomic(manifest, value):
    """A failed or partial write must never look like a successful run."""
    os.makedirs(os.path.dirname(manifest), exist_ok=True)
    temp = "%s.%d.tmp" % (manifest, os.getpid())
    try:
        with io.open(temp, "w", encoding="utf-8") as f:
            f.write(json.dumps(value, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, manifest)
    finally:
        if os.path.exists(temp):
            os.remove(temp)


@contextmanager
def exclusive_lock(path):
    """An OS lock releases when the owning process exits, including on failure."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b'\0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            acquire = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            yield False
            return
        try:
            yield True
        finally:
            handle.seek(0)
            release()
