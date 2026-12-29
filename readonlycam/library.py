"""Índice de grabaciones. El cliente solo ve identificadores opacos, nunca rutas."""

from __future__ import annotations

import calendar
import errno
import hashlib
import os
import re
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path

TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska"}
STAMP = re.compile(r"(\d{4})-(\d\d)-(\d\d)[_T ](\d\d)-(\d\d)-(\d\d)")
MAX_DEPTH, MAX_FILES = 6, 200_000
RECORDING_NOW = 90


@dataclass(frozen=True)
class Clip:
    id: str
    parts: tuple[str, ...]
    folder: str
    day: str
    start: int  # segundos desde medianoche, hora del servidor
    end: int
    size: int
    mtime: float
    mime: str


def _id(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:32]


def _started(name: str, mtime: float) -> float:
    """Hora del nombre del archivo; acepta hora local o UTC, la que cuadre con mtime."""
    found = STAMP.search(name)
    if found:
        try:
            fields = time.strptime("-".join(found.groups()), "%Y-%m-%d-%H-%M-%S")
            options = [time.mktime(fields), float(calendar.timegm(fields))]
            fits = [t for t in options if -5 <= mtime - t <= 24 * 3600]
            if fits:
                return min(max(fits), mtime)
        except (ValueError, OverflowError):
            pass
    return mtime


class Library:
    def __init__(self, root: Path, ttl: float = 20):
        self._root, self._ttl = root, ttl
        self._lock = threading.Lock()
        self._at = float("-inf")
        self._clips: dict[str, Clip] = {}
        self._folders: dict[str, str] = {}
        self.unreadable = 0

    def _scan(self) -> None:
        clips: dict[str, Clip] = {}
        folders: dict[str, str] = {}
        unreadable = 0
        pending: list[tuple[str, ...]] = [()]
        while pending and len(clips) < MAX_FILES:
            parts = pending.pop()
            try:
                entries = list(os.scandir(self._root.joinpath(*parts)))
            except OSError:
                unreadable += 1
                continue
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if len(parts) < MAX_DEPTH:
                            pending.append((*parts, entry.name))
                        continue
                    mime = TYPES.get(os.path.splitext(entry.name)[1].lower())
                    if not mime or not entry.is_file(follow_symlinks=False):
                        continue
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    unreadable += 1
                    continue
                if not info.st_size:
                    continue
                folder_path = "/".join(parts)
                folder = _id(folder_path)
                folders[folder] = folder_path
                begun = time.localtime(_started(entry.name, info.st_mtime))
                start = begun.tm_hour * 3600 + begun.tm_min * 60 + begun.tm_sec
                span = max(0, int(info.st_mtime - time.mktime(begun)))
                clip = Clip(
                    _id("/".join((*parts, entry.name))), (*parts, entry.name), folder,
                    time.strftime("%Y-%m-%d", begun), start, start + span,
                    info.st_size, info.st_mtime, mime,
                )
                clips[clip.id] = clip
        self._clips, self._folders, self.unreadable = clips, folders, unreadable
        self._at = time.monotonic()

    def _fresh(self) -> None:
        with self._lock:
            if time.monotonic() - self._at > self._ttl:
                self._scan()

    def folders(self, names: dict[str, str]) -> list[dict]:
        self._fresh()
        rows = [
            {"id": key, "name": names.get(path) or path.rsplit("/", 1)[-1] or "Grabaciones"}
            for key, path in self._folders.items()
        ]
        return sorted(rows, key=lambda r: r["name"].lower())

    def days(self, folder: str) -> list[str]:
        self._fresh()
        return sorted({c.day for c in self._clips.values() if c.folder == folder}, reverse=True)

    def clips(self, folder: str, day: str) -> list[dict]:
        self._fresh()
        now = time.time()
        rows = [
            {"id": c.id, "start": c.start, "end": c.end, "size": c.size, "type": c.mime,
             "busy": now - c.mtime < RECORDING_NOW}
            for c in self._clips.values() if c.folder == folder and c.day == day
        ]
        return sorted(rows, key=lambda r: r["start"])

    def open(self, clip_id: str) -> tuple[int, os.stat_result, Clip] | None:
        """Abre un clip indexado sin seguir enlaces simbólicos en ningún tramo."""
        clip = self._clips.get(clip_id)
        if clip is None:
            self._fresh()
            clip = self._clips.get(clip_id)
        if clip is None:
            return None
        try:
            fd = open_beneath(self._root, clip.parts)
        except OSError:
            return None
        return fd, os.fstat(fd), clip


def open_beneath(root: Path, parts: tuple[str, ...]) -> int:
    """openat() componente por componente con O_NOFOLLOW; solo archivos regulares."""
    here = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in parts[:-1]:
            deeper = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=here)
            os.close(here)
            here = deeper
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=here)
    finally:
        os.close(here)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "no es un archivo regular")
    return fd
