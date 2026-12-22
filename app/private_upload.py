"""Bounded private upload storage. Callers must authorize access and persist metadata."""

import json
import math
import os
from contextlib import nullcontext
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import tempfile


from app.upload_capacity import UploadCapacityExceeded


class UploadRejected(ValueError):
    pass


class PrivateUploadStore:
    def __init__(self, root, *, max_bytes, timeout=15, ffprobe='ffprobe', ffmpeg='ffmpeg', quota=None):
        if type(max_bytes) is not int or max_bytes <= 0 or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('positive byte limit and timeout required')
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root_stat = self.root.lstat()
        if (not stat.S_ISDIR(root_stat.st_mode)
                or stat.S_IMODE(root_stat.st_mode) != 0o700
                or not hasattr(os, 'geteuid')
                or root_stat.st_uid != os.geteuid()):
            raise ValueError('storage root must be an owned private directory with mode 0700')
        self.max_bytes, self.timeout = max_bytes, timeout
        self.ffprobe, self.ffmpeg = ffprobe, ffmpeg
        self._quota = quota
        self._root_identity = (root_stat.st_dev, root_stat.st_ino)

    def _check_quota_root(self, root):
        info = os.fstat(root)
        if (info.st_dev, info.st_ino) != self._root_identity:
            raise ValueError('quota root does not match upload root')

    def check_free_space(self, required):
        try:
            free = shutil.disk_usage(self.root).free
        except OSError as exc:
            raise UploadCapacityExceeded('upload capacity unavailable') from exc
        if free < required:
            raise UploadCapacityExceeded('upload capacity exhausted')

    def _validate(self, path):
        try:
            result = subprocess.run([self.ffprobe, '-v', 'error', '-show_entries',
                'format=format_name,duration:stream=codec_type,codec_name,width,height',
                '-of', 'json', str(path)], capture_output=True, check=True, timeout=self.timeout)
            info = json.loads(result.stdout)
            fmt = info['format']
            duration = float(fmt['duration'])
            videos = [s for s in info['streams'] if s.get('codec_type') == 'video']
            if ('mp4' not in fmt['format_name'].split(',') or not math.isfinite(duration)
                    or not 0 < duration <= 60 or len(videos) != 1):
                raise UploadRejected('unsupported container or duration')
            stream = videos[0]
            if (stream.get('codec_name') != 'h264' or type(stream.get('width')) is not int
                    or type(stream.get('height')) is not int or not 0 < stream['width'] <= 1920
                    or not 0 < stream['height'] <= 1080):
                raise UploadRejected('unsupported video')
            subprocess.run([self.ffmpeg, '-v', 'error', '-xerror', '-i', str(path),
                '-map', '0:v:0', '-f', 'null', '-'], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=True, timeout=self.timeout)
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, UploadRejected):
                raise
            raise UploadRejected('video validation failed') from exc

    def save(self, stream, persist):
        """Persist callback must commit metadata before returning; exceptions roll back the file."""
        if self._quota is not None:
            with self._quota.reserve(self.max_bytes) as root:
                self._check_quota_root(root)
                return self._save_at(root, stream, persist)
        fd, name = tempfile.mkstemp(prefix='.upload-', dir=self.root)
        path = Path(name)
        final = None
        try:
            total = 0
            with os.fdopen(fd, 'wb') as output:
                while True:
                    chunk = stream.read(min(65536, self.max_bytes + 1 - total))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise UploadRejected('upload too large')
                    self.check_free_space(len(chunk))
                    output.write(chunk)
            self._validate(path)
            ref = secrets.token_hex(32)
            destination = self.root / ref
            os.link(path, destination, follow_symlinks=False)
            final = destination
            path.unlink()
            persist(ref)
            return ref
        except BaseException:
            if final is not None:
                final.unlink(missing_ok=True)
            raise
        finally:
            path.unlink(missing_ok=True)

    def save_reserved(self, root, stream, persist):
        """Save using a borrowed root descriptor with a caller-owned reservation.

        The caller must reserve the full peak, enforce free space, and keep the
        descriptor and reservation alive until this method returns.
        """
        self._check_quota_root(root)
        return self._save_at(root, stream, persist)

    def _save_at(self, root, stream, persist):
        name = '.upload-' + secrets.token_hex(32)
        final = None
        created = False
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=root)
            created = True
            with os.fdopen(fd, 'wb') as output:
                total = 0
                while True:
                    chunk = stream.read(min(65536, self.max_bytes + 1 - total))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise UploadRejected('upload too large')
                    output.write(chunk)
            # The descriptor remains open throughout validation, even if the
            # original root pathname is renamed or replaced.
            self._validate(f'/proc/{os.getpid()}/fd/{root}/{name}')
            ref = secrets.token_hex(32)
            with self._quota.publication() if self._quota is not None else nullcontext():
                os.link(name, ref, src_dir_fd=root, dst_dir_fd=root, follow_symlinks=False)
                final = ref
                try:
                    os.unlink(name, dir_fd=root)
                except BaseException:
                    os.unlink(ref, dir_fd=root)
                    final = None
                    raise
                created = False
            persist(ref)
            return ref
        except BaseException:
            if final is not None:
                os.unlink(final, dir_fd=root)
            raise
        finally:
            if created:
                os.unlink(name, dir_fd=root)

    def open(self, ref):
        """Open a known reference; caller must perform authorization before calling."""
        if not isinstance(ref, str) or not re.fullmatch(r'[0-9a-f]{64}', ref):
            raise ValueError('invalid media reference')
        if self._quota is not None:
            with self._quota.open_root() as root:
                self._check_quota_root(root)
                fd = os.open(ref, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=root)
        else:
            fd = os.open(self.root / ref, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        return os.fdopen(fd, 'rb')
