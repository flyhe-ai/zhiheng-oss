"""Process-lifetime file locks and non-destructive process probes."""
import os

if os.name != 'nt':
    from fcntl import LOCK_EX, LOCK_NB, flock
else:
    import ctypes
    from ctypes import wintypes
    import errno
    import msvcrt

    LOCK_EX, LOCK_NB = 2, 4

    def flock(file, operation):
        position = file.tell()
        try:
            file.seek(0)
            mode = msvcrt.LK_NBLCK if operation & LOCK_NB else msvcrt.LK_LOCK
            try:
                msvcrt.locking(file.fileno(), mode, 1)
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EDEADLK):
                    raise BlockingIOError(errno.EAGAIN, 'File lock is held') from exc
                raise
        finally:
            file.seek(position)


def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    # os.kill(pid, 0) terminates a process on Windows. Use a query-only handle.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5  # Access denied is not proof of death.
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)
