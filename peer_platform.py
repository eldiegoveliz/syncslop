"""Native, dependency-free runtime primitives for device-owned peers.

Wire paths use forward slashes and the same portable name rules on every device.
``check_real_path`` is a validation snapshot; use ``SecureRoot`` for file I/O so
the parent directory remains pinned throughout an operation. Windows directory
notifications use ReadDirectoryChangesW, Linux/Android use inotify. Neither
watcher hashes files or repeatedly enumerates an idle tree.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import ctypes
import errno
import fnmatch
import json
import os
from pathlib import Path
import queue
import select
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass

WINDOWS = os.name == "nt"
REPARSE_POINT = 0x400


class UnsafePath(ValueError):
    """A path cannot be represented safely on every supported peer."""


class LockBusy(RuntimeError):
    """Another live process holds this peer's exclusive lock."""


class StaleFile(RuntimeError):
    """A source or destination changed while an operation was prepared."""


if WINDOWS:
    from ctypes import wintypes
    import msvcrt

    class _Overlapped(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE)]

    class _FindData(ctypes.Structure):
        _fields_ = [("dwFileAttributes", wintypes.DWORD), ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME), ("ftLastWriteTime", wintypes.FILETIME),
            ("nFileSizeHigh", wintypes.DWORD), ("nFileSizeLow", wintypes.DWORD),
            ("dwReserved0", wintypes.DWORD), ("dwReserved1", wintypes.DWORD),
            ("cFileName", wintypes.WCHAR * 260), ("cAlternateFileName", wintypes.WCHAR * 14)]

    class _FileBasicInfo(ctypes.Structure):
        _fields_ = [("CreationTime", ctypes.c_int64), ("LastAccessTime", ctypes.c_int64),
                    ("LastWriteTime", ctypes.c_int64), ("ChangeTime", ctypes.c_int64),
                    ("FileAttributes", wintypes.DWORD)]

    class _FileStandardInfo(ctypes.Structure):
        _fields_ = [("AllocationSize", ctypes.c_int64), ("EndOfFile", ctypes.c_int64),
                    ("NumberOfLinks", wintypes.DWORD), ("DeletePending", ctypes.c_ubyte),
                    ("Directory", ctypes.c_ubyte)]

    class _FileIdInfo(ctypes.Structure):
        _fields_ = [("VolumeSerialNumber", ctypes.c_uint64), ("FileId", ctypes.c_ubyte * 16)]

    class _FileAttributeTagInfo(ctypes.Structure):
        _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _kernel.CreateFileW.restype = wintypes.HANDLE
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.CloseHandle.restype = wintypes.BOOL
    _kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_Overlapped)]
    _kernel.LockFileEx.restype = wintypes.BOOL
    _kernel.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, ctypes.POINTER(_Overlapped)]
    _kernel.UnlockFileEx.restype = wintypes.BOOL
    _kernel.MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    _kernel.MoveFileExW.restype = wintypes.BOOL
    _kernel.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    _kernel.GetFileAttributesW.restype = wintypes.DWORD
    _kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                   ctypes.c_void_p, wintypes.DWORD]
    _kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    _kernel.FindFirstFileW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_FindData)]
    _kernel.FindFirstFileW.restype = wintypes.HANDLE
    _kernel.FindClose.argtypes = [wintypes.HANDLE]
    _kernel.FindClose.restype = wintypes.BOOL
    _kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel.CreateEventW.restype = wintypes.HANDLE
    _kernel.ResetEvent.argtypes = [wintypes.HANDLE]
    _kernel.ReadDirectoryChangesW.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
        wintypes.DWORD, wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_Overlapped), ctypes.c_void_p]
    _kernel.ReadDirectoryChangesW.restype = wintypes.BOOL
    _kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel.WaitForSingleObject.restype = wintypes.DWORD
    _kernel.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Overlapped),
        ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
    _kernel.GetOverlappedResult.restype = wintypes.BOOL
    _kernel.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _kernel.CancelIoEx.restype = wintypes.BOOL
    _kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel.OpenProcess.restype = wintypes.HANDLE
    _kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _kernel.GetProcessTimes.restype = wintypes.BOOL
    _INVALID_HANDLE = ctypes.c_void_p(-1).value

    def _win_path(path):
        # GetFullPathNameW (used by abspath) strips a trailing dot/space before
        # the extended prefix can preserve it. Normalize separators/components
        # lexically so native unsafe-name fixtures and checks refer to one name.
        value = os.fspath(path).replace("/", "\\")
        if value.startswith("\\\\?\\"):
            return value
        if not os.path.isabs(value):
            if os.path.splitdrive(value)[0]:
                raise UnsafePath("Drive-relative paths cannot be opened safely")
            value = os.path.join(os.getcwd(), value)
        value = os.path.normpath(value)
        if value.startswith("\\\\"):
            return "\\\\?\\UNC\\" + value[2:]
        return "\\\\?\\" + value

    def _win_open(path, access=0, share=3, flags=0x02200000):
        handle = _kernel.CreateFileW(_win_path(path), access, share, None, 3, flags, None)
        if handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def _win_existing_name(path):
        value = _FindData()
        handle = _kernel.FindFirstFileW(_win_path(path), ctypes.byref(value))
        if handle == _INVALID_HANDLE:
            error = ctypes.get_last_error()
            if error in (2, 3):
                return None
            raise ctypes.WinError(error)
        try:
            return value.cFileName
        finally:
            _kernel.FindClose(handle)

    @dataclass(frozen=True)
    class _NativeStat:
        st_mode: int
        st_dev: int
        st_ino: int
        st_nlink: int
        st_size: int
        st_atime_ns: int
        st_mtime_ns: int
        st_ctime_ns: int
        st_birthtime_ns: int
        st_file_attributes: int
        st_reparse_tag: int
        st_uid: int = 0
        st_gid: int = 0

        @property
        def st_atime(self):
            return self.st_atime_ns / 1_000_000_000

        @property
        def st_mtime(self):
            return self.st_mtime_ns / 1_000_000_000

        @property
        def st_ctime(self):
            return self.st_ctime_ns / 1_000_000_000

        @property
        def st_birthtime(self):
            return self.st_birthtime_ns / 1_000_000_000

    def _win_stat(handle):
        # CPython 3.13 path stat and fd stat disagree about creation/change time
        # (python/cpython#157671). Query both through the same native handle API,
        # retaining ChangeTime and the complete volume + 128-bit file identity.
        def query(kind, structure):
            value = structure()
            if not _kernel.GetFileInformationByHandleEx(handle, kind, ctypes.byref(value), ctypes.sizeof(value)):
                raise ctypes.WinError(ctypes.get_last_error())
            return value

        basic = query(0, _FileBasicInfo)
        standard = query(1, _FileStandardInfo)
        identity = query(18, _FileIdInfo)
        tag = query(9, _FileAttributeTagInfo).ReparseTag if basic.FileAttributes & REPARSE_POINT else 0
        mode = (stat.S_IFDIR | 0o111 if standard.Directory else stat.S_IFREG) | 0o444
        if not basic.FileAttributes & 1:  # FILE_ATTRIBUTE_READONLY
            mode |= 0o222
        if tag == 0xA000000C:  # IO_REPARSE_TAG_SYMLINK; other tags still fail _linked.
            mode = stat.S_IFLNK | (mode & 0o777)
        epoch = 116444736000000000
        return _NativeStat(mode, identity.VolumeSerialNumber, int.from_bytes(bytes(identity.FileId), "little"),
            standard.NumberOfLinks, standard.EndOfFile, (basic.LastAccessTime - epoch) * 100,
            (basic.LastWriteTime - epoch) * 100, (basic.ChangeTime - epoch) * 100,
            (basic.CreationTime - epoch) * 100, basic.FileAttributes, tag)


def stat_path(path):
    """Take a no-follow snapshot with the same identity/time semantics as stat_read.

    Windows queries real handles: full 128-bit file ID, volume serial, native
    metadata ChangeTime, and reparse attributes. Unsupported providers fail
    closed rather than substituting a weaker identity or creation timestamp.
    """
    if not WINDOWS:
        return os.stat(path, follow_symlinks=False)
    handle = _win_open(path, access=0x80, share=7)
    try:
        return _win_stat(handle)
    finally:
        _kernel.CloseHandle(handle)


def stat_read(stream):
    """Snapshot an already-open file (or descriptor) without reopening its path."""
    descriptor = stream if isinstance(stream, int) else stream.fileno()
    if not WINDOWS:
        return os.fstat(descriptor)
    return _win_stat(msvcrt.get_osfhandle(descriptor))


def validate_relative(value: str) -> str:
    """Validate a canonical protocol path, rejecting DOS aliases and traversal."""
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise UnsafePath("Expected a nonempty relative path with forward slashes")
    for part in value.split("/"):
        if (part in ("", ".", "..") or part[-1:] in (".", " ") or
                any(ord(c) < 32 or c in '<>:"|?*' or 0xD800 <= ord(c) <= 0xDFFF for c in part)):
            raise UnsafePath("Path contains an unsafe component")
        base = part.split(".", 1)[0].rstrip(" ").upper()
        if (base in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} or
                base in {prefix + digit for prefix in ("COM", "LPT") for digit in "123456789¹²³"}):
            raise UnsafePath("DOS device names cannot be synchronized")
        if len(part.encode("utf-16-le")) // 2 > 255:
            raise UnsafePath("A path component exceeds the portable filesystem limit")
    return value


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & REPARSE_POINT)


def validate_root(root) -> Path:
    """Accept existing absolute drive/UNC/POSIX directories, refusing aliases."""
    if WINDOWS:
        raw = os.fspath(root).replace("/", "\\")
        if raw.upper().startswith(("\\\\.\\", "\\\\?\\GLOBALROOT\\")):
            raise UnsafePath("Device namespace roots cannot be selected")
        if Path(raw).drive and not Path(raw).is_absolute():
            raise UnsafePath("Drive-relative roots cannot be selected")
    path = Path(root).absolute()
    # Do not resolve first: that would silently follow a junction or symlink.
    for ancestor in reversed((path, *path.parents)):
        info = stat_path(ancestor)
        if _linked(info):
            raise UnsafePath("A selected root or its ancestors is a link/reparse point")
        if not stat.S_ISDIR(info.st_mode):
            raise UnsafePath("Selected root must be a directory")
    return path


def check_real_path(root, relative: str, *, create_parents=False) -> Path:
    root = validate_root(root)
    parts = validate_relative(relative).split("/")
    current = root
    for index, part in enumerate(parts):
        if WINDOWS:
            # Query one name through the OS index, avoiding an entire parent
            # enumeration on each change. Also catches DOS 8.3 short aliases.
            existing_name = _win_existing_name(current / part)
            if existing_name is not None and existing_name != part:
                raise UnsafePath("Path aliases an existing name by case or short name")
        current = current / part
        try:
            info = stat_path(current)
        except FileNotFoundError:
            if index < len(parts) - 1 and create_parents:
                current.mkdir()
                info = stat_path(current)
            else:
                # Missing parents cannot redirect a path. Operations that create
                # them use a pinned directory descriptor/Windows handle below.
                return current.joinpath(*parts[index + 1:])
        if _linked(info):
            raise UnsafePath("Symlinks and reparse points are excluded")
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise UnsafePath("A parent component is not a directory")
    return current


@contextmanager
def _parent_guard(path, *, create_parents=False):
    """Pin the parent chain, preventing a concurrent link substitution.

    Windows handles omit FILE_SHARE_DELETE, so checked directories cannot be
    replaced while held. POSIX operations use openat descriptors with NOFOLLOW.
    """
    path = Path(path).absolute()
    handles = []
    try:
        if WINDOWS:
            for parent in reversed((path.parent, *path.parent.parents)):
                if not parent.exists() and create_parents:
                    parent.mkdir()
                handle = _win_open(parent, access=0x80)
                handles.append(handle)
                # The open reparse handle pins the directory object before its
                # attributes are checked. Its no-delete sharing pins the name.
                attributes = _win_stat(handle).st_file_attributes
                if attributes & REPARSE_POINT or not attributes & 0x10:
                    raise UnsafePath("Parent is a reparse point or not a directory")
            yield None
        else:
            # Platform-owned ancestors may allow traversal without listing.
            flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            descriptor = os.open(path.anchor, flags)
            handles.append(descriptor)
            for component in path.parent.parts[1:]:
                try:
                    descriptor = os.open(component, flags, dir_fd=descriptor)
                except FileNotFoundError:
                    if not create_parents:
                        raise
                    os.mkdir(component, 0o700, dir_fd=descriptor)
                    descriptor = os.open(component, flags, dir_fd=descriptor)
                handles.append(descriptor)
            # O_PATH pins the chain but cannot be fsync'ed or fchmod'ed. Reopen
            # the pinned parent itself, never its potentially replaced name.
            descriptor = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                 dir_fd=descriptor)
            handles.append(descriptor)
            yield descriptor
    finally:
        for handle in reversed(handles):
            if WINDOWS:
                _kernel.CloseHandle(handle)
            else:
                os.close(handle)


def fsync_directory(path):
    """Persist a POSIX directory entry; Windows uses write-through replacement.

    Windows exposes no supported unprivileged equivalent of POSIX directory
    fsync. File bytes are FlushFileBuffers'ed by os.fsync before MoveFileExW
    WRITE_THROUGH. Actual sudden-power-loss guarantees depend on the filesystem.
    """
    if not WINDOWS:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _replace_pinned(staged, target, source_fd=None, target_fd=None):
    if WINDOWS:
        if not _kernel.MoveFileExW(_win_path(staged), _win_path(target), 0x1 | 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.replace(Path(staged).name, Path(target).name,
                   src_dir_fd=source_fd, dst_dir_fd=target_fd)
        os.fsync(target_fd)
        if source_fd != target_fd:
            os.fsync(source_fd)


def atomic_replace(staged, target):
    """Durably replace a file on the same filesystem, never delete first."""
    staged, target = Path(staged).absolute(), Path(target).absolute()
    with _parent_guard(staged) as source_fd, _parent_guard(target) as target_fd:
        staged_info = stat_path(staged)
        if _linked(staged_info) or not stat.S_ISREG(staged_info.st_mode):
            raise UnsafePath("Staged file must be a regular file")
        try:
            if _linked(stat_path(target)):
                raise UnsafePath("Destination is a link or reparse point")
        except FileNotFoundError:
            pass
        with staged.open("r+b") as stream:
            os.fsync(stream.fileno())
        _replace_pinned(staged, target, source_fd, target_fd)


def stat_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _check_expected(existing, expected_stat):
    if expected_stat is None:
        return
    expected = (None if expected_stat is False else
                stat_identity(expected_stat) if hasattr(expected_stat, "st_ino") else tuple(expected_stat))
    actual = stat_identity(existing) if existing else None
    if expected != actual:
        raise StaleFile("Destination changed before operation")


@contextmanager
def _read_regular(path, parent_fd=None):
    if WINDOWS:
        handle = _win_open(path, access=0x80000000, flags=0x00200000)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            _kernel.CloseHandle(handle)
            raise
    else:
        fd = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_fd)
    with os.fdopen(fd, "rb") as stream:
        info = stat_read(stream)
        if not stat.S_ISREG(info.st_mode) or _linked(info):
            raise UnsafePath("Only regular files can be read")
        yield stream


def _atomic_stream(target, writer, *, expected_stat=None):
    target = Path(target).absolute()
    with _parent_guard(target, create_parents=True) as parent_fd:
        temporary = target.parent / (".syncslop-write-" + uuid.uuid4().hex)
        if WINDOWS:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_BINARY, 0o600)
        else:
            fd = os.open(temporary.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=parent_fd)
        try:
            with os.fdopen(fd, "wb") as stream:
                writer(stream)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                existing = (stat_path(target) if WINDOWS else
                            os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False))
            except FileNotFoundError:
                existing = None
            if existing and _linked(existing):
                raise UnsafePath("Destination is a symlink or reparse point")
            _check_expected(existing, expected_stat)
            _replace_pinned(temporary, target, parent_fd, parent_fd)
        finally:
            try:
                if WINDOWS:
                    temporary.unlink()
                else:
                    os.unlink(temporary.name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass


def atomic_copy(source, destination, *, expected_stat=None, cancellation=None):
    """Snapshot a regular source into a flushed temporary file then replace.

    Open/read failures and changes observed during copying leave the previous
    destination intact. Parent descriptors/handles hold path confinement.
    """
    source = Path(source).absolute()
    with _parent_guard(source) as source_fd, _read_regular(source, source_fd) as stream:
        before = stat_identity(stat_read(stream))

        def copy(output):
            while True:
                if cancellation is not None and cancellation.is_set():
                    raise InterruptedError("File copy was cancelled")
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                output.write(chunk)
            if cancellation is not None and cancellation.is_set():
                raise InterruptedError("File copy was cancelled")
            if stat_identity(stat_read(stream)) != before:
                raise StaleFile("Source changed during copying")
        _atomic_stream(destination, copy, expected_stat=expected_stat)


def durable_write_json(path, value):
    encoded = (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    _atomic_stream(path, lambda stream: stream.write(encoded))


class SecureRoot:
    def __init__(self, root):
        self.root = validate_root(root)

    def path(self, relative, *, create_parents=False):
        return check_real_path(self.root, relative, create_parents=create_parents)

    def atomic_write(self, relative, content: bytes, *, expected_stat=None):
        target = self.path(relative)
        _atomic_stream(target, lambda stream: stream.write(content), expected_stat=expected_stat)
        return target

    def atomic_copy(self, relative, source, *, expected_stat=None, cancellation=None):
        target = self.path(relative)
        atomic_copy(source, target, expected_stat=expected_stat, cancellation=cancellation)
        return target

    def remove(self, relative, *, expected_stat=None, directory=False):
        try:
            return self._remove(relative, expected_stat=expected_stat, directory=directory)
        except FileNotFoundError:
            _check_expected(None, expected_stat)
            return False

    def _remove(self, relative, *, expected_stat, directory):
        target = self.path(relative)
        with _parent_guard(target) as parent_fd:
            try:
                existing = (stat_path(target) if WINDOWS else
                            os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False))
            except FileNotFoundError:
                existing = None
            if existing is not None and _linked(existing):
                raise UnsafePath("Destination is a symlink or reparse point")
            _check_expected(existing, expected_stat)
            if existing is None:
                return False
            if directory:
                if not stat.S_ISDIR(existing.st_mode):
                    raise StaleFile("Destination is no longer a directory")
                if WINDOWS:
                    target.rmdir()
                else:
                    os.rmdir(target.name, dir_fd=parent_fd)
            else:
                if not stat.S_ISREG(existing.st_mode):
                    raise UnsafePath("Only regular files can be removed")
                if WINDOWS:
                    target.unlink()
                else:
                    os.unlink(target.name, dir_fd=parent_fd)
            if not WINDOWS:
                os.fsync(parent_fd)
            return True

    def mkdir(self, relative):
        target = self.path(relative)
        with _parent_guard(target, create_parents=True) as parent_fd:
            try:
                if WINDOWS:
                    target.mkdir()
                else:
                    os.mkdir(target.name, 0o755, dir_fd=parent_fd)
            except FileExistsError:
                existing = stat_path(target) if WINDOWS else os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
                if _linked(existing) or not stat.S_ISDIR(existing.st_mode):
                    raise UnsafePath("Destination is a reparse point or not a directory")
            if not WINDOWS:
                os.fsync(parent_fd)
        return target

    @contextmanager
    def open_read(self, relative):
        target = self.path(relative)
        with _parent_guard(target) as parent_fd, _read_regular(target, parent_fd) as stream:
            yield stream


class InstanceLock:
    def __init__(self, path):
        self.path, self.stream, self.overlapped = Path(path), None, None

    def acquire(self):
        if self.stream is not None:
            raise RuntimeError("Lock is already held by this instance")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _parent_guard(self.path) as parent_fd:
            flags = os.O_RDWR | os.O_CREAT
            if WINDOWS:
                handle = _kernel.CreateFileW(_win_path(self.path), 0xC0000000, 3, None, 4, 0x00200000, None)
                if handle == _INVALID_HANDLE:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
                except BaseException:
                    _kernel.CloseHandle(handle)
                    raise
            else:
                flags |= os.O_NOFOLLOW | os.O_CLOEXEC
                fd = os.open(self.path.name, flags, 0o600, dir_fd=parent_fd)
        stream = os.fdopen(fd, "r+b", buffering=0)
        try:
            info = stat_read(fd)
            if _linked(info) or not stat.S_ISREG(info.st_mode):
                raise UnsafePath("Instance lock must be a regular file")
            if WINDOWS:
                self.overlapped = _Overlapped()
                if not _kernel.LockFileEx(msvcrt.get_osfhandle(fd), 3, 0, 1, 0,
                                          ctypes.byref(self.overlapped)):
                    error = ctypes.get_last_error()
                    if error in (33, 997):
                        raise LockBusy("Another peer process holds the lock")
                    raise ctypes.WinError(error)
            else:
                import fcntl
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise LockBusy("Another peer process holds the lock") from error
            self.stream = stream
            return self
        except BaseException:
            stream.close()
            raise

    def release(self):
        if self.stream is not None:
            try:
                if WINDOWS:
                    _kernel.UnlockFileEx(msvcrt.get_osfhandle(self.stream.fileno()), 0, 1, 0,
                                         ctypes.byref(self.overlapped))
                else:
                    import fcntl
                    fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
            finally:
                self.stream.close()
                self.stream = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *args):
        self.release()


exclusive_lock = InstanceLock


def make_private_directory(path):
    """Create per-user storage with actual ACL/mode restrictions, failing closed."""
    path = Path(path).absolute()
    with _parent_guard(path / ".private-guard", create_parents=True) as descriptor:
        if WINDOWS:
            _make_private_windows(path)
        else:
            if os.fstat(descriptor).st_uid != os.getuid():
                raise PermissionError("Private state directory must belong to this user")
            os.fchmod(descriptor, 0o700)
    return path


def _make_private_windows(path):
    # SID notation makes this independent of localized account/group names.
    sid = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"],
                                  text=True, creationflags=subprocess.CREATE_NO_WINDOW)
    import csv
    user_sid = next(csv.reader([sid.strip()]))[1]
    # An exact protected DACL removes even preexisting explicit broad grants.
    # SetNamedSecurityInfo also propagates inheritable entries to child objects.
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    convert.restype = wintypes.BOOL
    get_dacl = advapi.GetSecurityDescriptorDacl
    get_dacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL),
                        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
    get_dacl.restype = wintypes.BOOL
    apply = advapi.SetNamedSecurityInfoW
    apply.argtypes = [wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD] + [ctypes.c_void_p] * 4
    apply.restype = wintypes.DWORD
    _kernel.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel.LocalFree.restype = ctypes.c_void_p
    descriptor = ctypes.c_void_p()
    sddl = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;" + user_sid + ")"
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
        if not get_dacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not present.value or not dacl.value:
            raise PermissionError("Private directory DACL was not constructed")
        error = apply(_win_path(path), 1, 0x80000004, None, None, dacl, None)
        if error:
            raise ctypes.WinError(error)
    finally:
        _kernel.LocalFree(descriptor)


@dataclass(frozen=True)
class PrivatePaths:
    root: Path
    state: Path
    secrets: Path
    cache: Path

    @classmethod
    def for_user(cls, base=None):
        if base is None:
            if WINDOWS:
                base = Path(os.environ["LOCALAPPDATA"]) / "Syncslop"
            else:
                base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "syncslop"
        root = make_private_directory(base)
        return cls(root, *(make_private_directory(root / name) for name in ("state", "secrets", "cache")))


def process_identity(pid=None):
    """Identify a process by start time, so a recycled PID cannot be signaled."""
    pid = os.getpid() if pid is None else int(pid)
    if WINDOWS:
        handle = _kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            values = [wintypes.FILETIME() for _ in range(4)]
            if not _kernel.GetProcessTimes(handle, *(ctypes.byref(v) for v in values)):
                return None
            if values[1].dwLowDateTime or values[1].dwHighDateTime:
                return None
            created = values[0].dwLowDateTime | (values[0].dwHighDateTime << 32)
            return {"pid": pid, "start": str(created)}
        finally:
            _kernel.CloseHandle(handle)
    try:
        # comm may itself contain spaces and parentheses. Fields after its final
        # ')' start at proc stat field 3; starttime is field 22.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return {"pid": pid, "start": fields[19]}
    except (FileNotFoundError, ProcessLookupError):
        return None


def process_matches(identity):
    return isinstance(identity, dict) and process_identity(identity.get("pid", 0)) == identity


def launch_background(command, *, cwd=None, log_path=None):
    """Launch a detached worker; durable PID identity belongs to its own startup."""
    output = open(log_path, "ab", buffering=0) if log_path else subprocess.DEVNULL
    try:
        kwargs = {"stdin": subprocess.DEVNULL, "stdout": output, "stderr": output,
                  "cwd": cwd, "close_fds": True}
        if WINDOWS:
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(command, **kwargs)
    finally:
        if hasattr(output, "close"):
            output.close()


@dataclass(frozen=True)
class WatchEvent:
    root: Path
    path: str
    kind: str
    is_directory: bool = False
    collection: str = ""


def _roots(roots):
    if isinstance(roots, (str, Path)):
        roots = [roots]
    return {str(key): validate_root(root) for key, root in
            (roots.items() if isinstance(roots, dict) else ((str(i), root) for i, root in enumerate(roots)))}


class _WatchBase:
    def __init__(self, roots, excludes=(), *, max_events=8192):
        self.roots = _roots(roots)
        self.excludes = excludes
        self.max_events = max_events
        self.events = deque()
        self.condition = threading.Condition()
        self.closed = False
        self.gaps = set()

    def _excluded(self, collection, path):
        patterns = self.excludes.get(collection, ()) if isinstance(self.excludes, dict) else self.excludes
        prefixes = ["/".join(path.split("/")[:index]) for index in range(1, len(path.split("/")) + 1)]
        return any(fnmatch.fnmatchcase(prefix, pattern.rstrip("/")) or
                   fnmatch.fnmatchcase(Path(prefix).name, pattern.rstrip("/"))
                   for prefix in prefixes for pattern in patterns)

    def _emit(self, collection, path, kind, is_directory=False):
        if kind != "gap":
            try:
                validate_relative(path)
            except UnsafePath:
                # Unsafe native names cannot become valid remote paths. A scan
                # records these as a visible issue, instead of silently dropping.
                kind, path = "gap", ""
            if path and self._excluded(collection, path):
                return
        with self.condition:
            if self.closed:
                return
            if len(self.events) >= self.max_events:
                self.events.clear()
                self.gaps.update(self.roots)
            if kind == "gap":
                self.gaps.add(collection)
            else:
                self.events.append(WatchEvent(self.roots[collection], path, kind, is_directory, collection))
            self.condition.notify_all()

    def _drain(self):
        with self.condition:
            if self.closed:
                self.gaps.clear()
                self.events.clear()
                return []
            result = [WatchEvent(self.roots[key], "", "gap", True, key) for key in sorted(self.gaps)]
            self.gaps.clear()
            result.extend(self.events)
            self.events.clear()
            return result

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class _LinuxWatcher(_WatchBase):
    """Incremental recursive inotify registration with a bounded startup slice."""
    MASK = 0x00000002 | 0x00000004 | 0x00000008 | 0x00000040 | 0x00000080 | 0x00000100 | 0x00000200 | 0x00000400 | 0x00000800

    def __init__(self, roots, excludes=(), *, max_events=8192, startup_entries=256):
        super().__init__(roots, excludes, max_events=max_events)
        self.startup_entries = startup_entries
        # CDLL(None) selects the running C library, including Android bionic.
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.inotify_init1.argtypes = [ctypes.c_int]
        self.libc.inotify_init1.restype = ctypes.c_int
        self.libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self.libc.inotify_add_watch.restype = ctypes.c_int
        self.fd = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1 failed")
        self.paths, self.by_path = {}, {}
        self.pending = deque()
        self.iterator = None
        self.iterator_key = None
        try:
            for key in self.roots:
                self._add(key, "")
                self._emit(key, "", "gap")
        except BaseException:
            self.close()
            raise

    @property
    def ready(self):
        return not self.pending and self.iterator is None

    def _add(self, collection, relative):
        key = (collection, relative)
        if key in self.by_path or (relative and self._excluded(collection, relative)):
            return
        target = self.roots[collection] if not relative else check_real_path(self.roots[collection], relative)
        descriptor = self.libc.inotify_add_watch(self.fd, os.fsencode(target), self.MASK | 0x01000000 | 0x02000000)
        if descriptor < 0:
            raise OSError(ctypes.get_errno(), "Could not watch directory", str(target))
        self.paths[descriptor], self.by_path[key] = key, descriptor
        self.pending.append(key)
        self._emit(collection, relative, "gap")

    def _register_slice(self):
        remaining = self.startup_entries
        while remaining > 0 and (self.pending or self.iterator is not None):
            if self.iterator is None:
                self.iterator_key = self.pending.popleft()
                collection, relative = self.iterator_key
                try:
                    target = (self.roots[collection] if not relative else
                              check_real_path(self.roots[collection], relative))
                    self.iterator = os.scandir(target)
                except (OSError, UnsafePath):
                    self._emit(collection, "", "gap")
                    remaining -= 1
                    continue
            try:
                entry = next(self.iterator)
                remaining -= 1
                collection, relative = self.iterator_key
                child = relative + "/" + entry.name if relative else entry.name
                if entry.is_dir(follow_symlinks=False) and not _linked(entry.stat(follow_symlinks=False)):
                    try:
                        self._add(collection, child)
                    except (OSError, UnsafePath):
                        self._emit(collection, "", "gap")
            except StopIteration:
                self.iterator.close()
                self.iterator = None
                remaining -= 1

    def poll(self, timeout=0):
        if self.closed:
            return []
        self._register_slice()
        if not self.ready or self.events or self.gaps:
            timeout = 0
        if select.select([self.fd], [], [], max(0, timeout))[0]:
            # A busy producer must not keep one poll running indefinitely; the
            # kernel retains unread events for the next bounded engine turn.
            for _ in range(16):
                try:
                    data = os.read(self.fd, 65536)
                except BlockingIOError:
                    break
                offset = 0
                while offset + 16 <= len(data):
                    descriptor, mask, cookie, length = struct.unpack_from("iIII", data, offset)
                    raw = data[offset + 16:offset + 16 + length].split(b"\0", 1)[0]
                    offset += 16 + length
                    if mask & 0x00004000:  # IN_Q_OVERFLOW
                        for collection in self.roots:
                            self._emit(collection, "", "gap")
                        continue
                    if descriptor not in self.paths:
                        continue
                    collection, parent = self.paths[descriptor]
                    name = os.fsdecode(raw)
                    path = parent + "/" + name if parent and name else parent or name
                    if mask & 0x00008000:  # IN_IGNORED
                        self.by_path.pop(self.paths.pop(descriptor), None)
                        self._emit(collection, "", "gap")
                        continue
                    directory = bool(mask & 0x40000000)
                    kind = "delete" if mask & (0x200 | 0x40 | 0x400 | 0x800) else "create" if mask & (0x100 | 0x80) else "change"
                    if directory and mask & (0x100 | 0x80):
                        try:
                            self._add(collection, path)
                        except (OSError, UnsafePath):
                            self._emit(collection, "", "gap")
                    if directory and mask & (0x40 | 0x800):
                        # Existing descriptors follow moved directories. Drop
                        # their stale paths and reconcile registration after a
                        # move, otherwise writes could be attributed outside root.
                        for watched, item in list(self.paths.items()):
                            if item[0] == collection and (item[1] == path or item[1].startswith(path + "/")):
                                self.by_path.pop(item, None)
                                self.paths.pop(watched, None)
                                self.libc.inotify_rm_watch(self.fd, watched)
                        self._emit(collection, "", "gap")
                    if path:
                        self._emit(collection, path, kind, directory)
        return self._drain()

    def close(self):
        if not self.closed:
            self.closed = True
            if self.iterator is not None:
                self.iterator.close()
                self.iterator = None
            os.close(self.fd)


class _WindowsWatcher(_WatchBase):
    def __init__(self, roots, excludes=(), *, max_events=8192, startup_entries=256):
        if not WINDOWS:
            raise RuntimeError("ReadDirectoryChangesW requires native Windows")
        super().__init__(roots, excludes, max_events=max_events)
        self.threads, self.handles = [], {}
        self.stop_event = threading.Event()
        self.errors = queue.Queue()
        try:
            for key in self.roots:
                ready = threading.Event()
                thread = threading.Thread(target=self._run, args=(key, ready), daemon=True,
                                          name="syncslop-watch-" + key)
                self.threads.append(thread)
                thread.start()
                if not ready.wait(5):
                    raise TimeoutError("Windows native watcher did not start")
                if not self.errors.empty():
                    raise self.errors.get()
                self._emit(key, "", "gap")
        except BaseException:
            self.close()
            raise

    @property
    def ready(self):
        return True

    def _run(self, key, ready):
        handle = event = None
        try:
            handle = _win_open(self.roots[key], access=1, share=7, flags=0x42000000)
            event = _kernel.CreateEventW(None, True, False, None)
            if not event:
                raise ctypes.WinError(ctypes.get_last_error())
            self.handles[key] = handle
            # DWORD alignment, <=64KiB for SMB directory notifications.
            buffer = (ctypes.c_uint32 * 16384)()
            overlapped = _Overlapped()
            overlapped.hEvent = event
            while not self.stop_event.is_set():
                _kernel.ResetEvent(event)
                if not _kernel.ReadDirectoryChangesW(handle, buffer, ctypes.sizeof(buffer), True,
                        0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x40 | 0x100, None,
                        ctypes.byref(overlapped), None):
                    error = ctypes.get_last_error()
                    if error != 997:
                        raise ctypes.WinError(error)
                ready.set()
                # close() may have raced between the loop check and queuing this
                # request. Cancel it here too; cancelling an earlier completed
                # request alone would leave this thread waiting indefinitely.
                if self.stop_event.is_set():
                    _kernel.CancelIoEx(handle, None)
                wait_result = _kernel.WaitForSingleObject(event, 0xFFFFFFFF)
                if wait_result != 0:
                    raise ctypes.WinError(ctypes.get_last_error())
                count = wintypes.DWORD()
                if not _kernel.GetOverlappedResult(handle, ctypes.byref(overlapped), ctypes.byref(count), False):
                    error = ctypes.get_last_error()
                    if error == 995 and self.stop_event.is_set():
                        break
                    if error == 1022:
                        self._emit(key, "", "gap")
                        continue
                    raise ctypes.WinError(error)
                if self.stop_event.is_set():
                    break
                if not count.value:
                    self._emit(key, "", "gap")
                    continue
                data = bytes(buffer)[:count.value]
                offset = 0
                while offset + 12 <= len(data):
                    next_offset, action, length = struct.unpack_from("III", data, offset)
                    if offset + 12 + length > len(data) or length % 2:
                        self._emit(key, "", "gap")
                        break
                    path = data[offset + 12:offset + 12 + length].decode("utf-16-le").replace("\\", "/")
                    kind = {1: "create", 2: "delete", 3: "change", 4: "delete", 5: "create"}.get(action, "change")
                    directory = (self.roots[key] / path).is_dir() if kind != "delete" else False
                    self._emit(key, path, kind, directory)
                    if not next_offset:
                        break
                    offset += next_offset
        except BaseException as error:
            self.errors.put(error)
            self._emit(key, "", "gap")
            ready.set()
        finally:
            self.handles.pop(key, None)
            if event:
                _kernel.CloseHandle(event)
            if handle:
                _kernel.CloseHandle(handle)

    def poll(self, timeout=0):
        if self.closed:
            return []
        if not self.errors.empty():
            raise self.errors.get()
        with self.condition:
            if not self.events and not self.gaps and not self.closed:
                self.condition.wait(max(0, timeout))
        if not self.errors.empty():
            raise self.errors.get()
        return self._drain()

    def close(self):
        if not self.closed:
            with self.condition:
                self.closed = True
                self.gaps.clear()
                self.events.clear()
                self.condition.notify_all()
            self.stop_event.set()
            for handle in list(self.handles.values()):
                _kernel.CancelIoEx(handle, None)
            for thread in self.threads:
                thread.join(5)
                if thread.is_alive():
                    raise RuntimeError("Native watcher did not stop after I/O cancellation")
            with self.condition:
                self.condition.notify_all()


NativeWatcher = _WindowsWatcher if WINDOWS else _LinuxWatcher


def watch(roots, excludes=(), **kwargs):
    return NativeWatcher(roots, excludes, **kwargs)
