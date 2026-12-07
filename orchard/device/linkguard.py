"""Write protection for a backup folder seeded with hard links to the original evidence.

An incremental backup needs the previous backup in the folder it writes to: the phone lists the
folder, checks every file its manifest names is there, and then sends only what changed (otherwise
it silently makes a full backup). Copying a 40 GB backup to get that takes time and space, so
Orchard seeds the new folder with hard links to the original files: instant, and no extra space.

A hard link is the same file under a second name, so a write through it would change the original
evidence. pymobiledevice3's device link rewrites received files in place (``open(path, "wb")``) and
moves files over existing ones with ``shutil.move``, which on Windows falls back to copying over
the destination. These guards remove the link (only the new folder's name for the file) just before
any of those writes, so every write creates a new file and the original is never opened for writing.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path


def break_link(path) -> bool:
    """If `path` is a regular file with other hard links, remove this name so a write makes a new file."""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        os.unlink(path)
        return True
    return False


def install(device_link_module) -> None:
    """Wrap DeviceLink.move_items and copy_item so they never write through a hard link.

    Must run before a DeviceLink is constructed: it builds its command table from bound methods.
    """
    DL = device_link_module.DeviceLink
    if getattr(DL, "_orchard_link_guard", False):
        return
    resolve = device_link_module.resolve_device_path
    orig_move, orig_copy = DL.move_items, DL.copy_item

    async def move_items(self, message):
        for _src, dst in dict(message[1]).items():
            break_link(resolve(self.root_path, dst))
        return await orig_move(self, message)

    async def copy_item(self, message):
        break_link(resolve(self.root_path, message[2]))
        return await orig_copy(self, message)

    DL.move_items, DL.copy_item = move_items, copy_item
    DL._orchard_link_guard = True


def upload_guard(root: Path, resolve, on_file=None):
    """A backup filter callback that keeps every file and breaks a hard link before it is rewritten.

    pymobiledevice3 calls the filter for each received file immediately before opening its path
    with ``"wb"``, so this is the moment to give the write a new file.
    """
    def keep(bf) -> bool:
        target = resolve(root, bf.file_name)
        break_link(target)
        if on_file:
            on_file(bf.file_name, bf.device_name)
        return True
    return keep


def seed(src: Path, dest: Path, copy_names=("Info.plist", "Manifest.plist", "Manifest.db", "Status.plist"),
         skip_dirs=("Snapshot",), progress=None) -> dict:
    """Recreate backup folder `src` at `dest` with hard links (copies for the files written in place).

    Falls back to copying when linking is not possible (another drive, or a file system without
    hard links). Returns counts, and the link state of every file for the later integrity check.
    """
    import shutil
    dest.mkdir(parents=True, exist_ok=True)
    out = {"linked": 0, "copied": 0, "bytes_copied": 0, "files": 0, "snapshot": {}}
    entries = []
    for dirpath, dirnames, filenames in os.walk(src):
        rel_dir = Path(dirpath).relative_to(src)
        if rel_dir == Path("."):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for name in filenames:
            entries.append(rel_dir / name)
    total = len(entries)
    for i, rel in enumerate(entries):
        s, d = src / rel, dest / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        st = s.stat()
        out["snapshot"][rel.as_posix()] = (st.st_size, st.st_mtime_ns)
        if rel.parent == Path(".") and rel.name in copy_names:
            shutil.copy2(s, d)
            out["copied"] += 1
            out["bytes_copied"] += st.st_size
        else:
            try:
                os.link(s, d)
                out["linked"] += 1
            except OSError:
                shutil.copy2(s, d)
                out["copied"] += 1
                out["bytes_copied"] += st.st_size
        out["files"] += 1
        if progress and (i % 500 == 0 or i == total - 1):
            progress((i + 1) / max(1, total))
    return out


def verify_unchanged(src: Path, snapshot: dict) -> list:
    """Files of the original backup whose size or modification time changed. Empty means untouched."""
    changed = []
    for rel, (size, mtime) in snapshot.items():
        try:
            st = (src / rel).stat()
        except FileNotFoundError:
            changed.append((rel, "missing"))
            continue
        if st.st_size != size or st.st_mtime_ns != mtime:
            changed.append((rel, "changed"))
    return changed
