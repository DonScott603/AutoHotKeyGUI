"""Starting, recognising and stopping scripts that run with UI access. No Qt.

Windows does not let an ordinary program send keys to a window owned by a more
privileged one. Voice Access is such a program: it takes the focus as it opens,
and a script's Alt+Shift+B then goes nowhere while the same keys on the
keyboard work. AutoHotkey ships a signed "_UIA" build that is allowed to.

The privilege that lets it through also puts it out of this app's reach, so
none of the usual calls work on it. Measured on Windows 11 with AutoHotkey
v2.0.26: CreateProcess refuses to start it (error 740), the process query
returns no command line for it, and taskkill is denied. Each of the functions
here stands in for one of those.
"""

import ctypes
import re
import subprocess
import sys
import tempfile
from pathlib import Path

if sys.platform == "win32":
    from ctypes import wintypes

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    # Declared because ctypes passes an undeclared argument as a 32-bit int,
    # which can truncate a handle.
    _kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _ENUM_WINDOWS_PROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
    )

    class _ShellExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

_SEE_MASK_NOCLOSEPROCESS = 0x40
_SEE_MASK_NOASYNC = 0x100
# Report a failure to the caller instead of raising a system dialog.
_SEE_MASK_FLAG_NO_UI = 0x400
_WAIT_TIMEOUT = 0x102

_DEFAULT_EXECUTABLE = Path("C:/Program Files/AutoHotkey/v2/AutoHotkey64_UIA.exe")

# A script's hidden main window is titled with its full path. The title can be
# read across the privilege boundary that hides the command line.
_WINDOW_TITLE_RE = re.compile(r"^(?P<path>.+\.ahk) - AutoHotkey v", re.IGNORECASE)

# Run with UI access itself, which is what lets it close the target. It checks
# the name first: the PID was read a moment ago and Windows reuses them.
_STOP_SCRIPT = r"""#Requires AutoHotkey v2.0
#SingleInstance Off
#NoTrayIcon
pid := Integer(A_Args[1])
if (!ProcessExist(pid))
    ExitApp(0)
if (!RegExMatch(ProcessGetName(pid), "i)^AutoHotkey(32|64)?_UIA\.exe$"))
    ExitApp(2)
ProcessClose(pid)
ExitApp(ProcessWaitClose(pid, 5) ? 1 : 0)
"""


class UiAccessProcess:
    """The part of subprocess.Popen the app uses, over a shell-started process.

    The handle the shell returns may end the process, although opening a new
    one to do so is denied, so it is kept for as long as this object lives.
    """

    def __init__(self, handle: int) -> None:
        self._handle = handle
        self.pid: int = _kernel32.GetProcessId(handle)

    def poll(self) -> int | None:
        if _kernel32.WaitForSingleObject(self._handle, 0) == _WAIT_TIMEOUT:
            return None
        code = wintypes.DWORD()
        _kernel32.GetExitCodeProcess(self._handle, ctypes.byref(code))
        return code.value

    def wait(self, timeout: float) -> int:
        _kernel32.WaitForSingleObject(self._handle, int(timeout * 1000))
        code = self.poll()
        if code is None:
            raise subprocess.TimeoutExpired("AutoHotkey", timeout)
        return code

    def terminate(self) -> None:
        if not _kernel32.TerminateProcess(self._handle, 1) and self.poll() is None:
            raise ctypes.WinError(ctypes.get_last_error())

    kill = terminate

    def __del__(self) -> None:
        _kernel32.CloseHandle(self._handle)


def find_executable(plain: Path | None) -> Path | None:
    """The UI Access build beside the AutoHotkey in use, or the default one.

    Beside it first, so the script runs under the version already in use.
    """
    candidates: list[Path] = []
    if plain is not None:
        candidates = [
            plain.with_name(f"{plain.stem}_UIA.exe"),
            plain.with_name("AutoHotkey64_UIA.exe"),
            plain.with_name("AutoHotkey32_UIA.exe"),
        ]
    for candidate in [*candidates, _DEFAULT_EXECUTABLE]:
        if candidate.exists():
            return candidate
    return None


def launch(executable: Path, *arguments: str) -> UiAccessProcess:
    """Start a UI Access program through the shell, or raise OSError."""
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NOASYNC | _SEE_MASK_FLAG_NO_UI
    info.lpVerb = "open"
    info.lpFile = str(executable)
    info.lpParameters = subprocess.list2cmdline(arguments)
    info.nShow = 1
    if not _shell32.ShellExecuteExW(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not info.hProcess:
        raise OSError("Windows started AutoHotkey without returning its process.")
    return UiAccessProcess(info.hProcess)


def script_path_from_title(title: str) -> str | None:
    match = _WINDOW_TITLE_RE.match(title)
    return match.group("path") if match else None


def script_paths_by_pid() -> dict[int, str]:
    """The script each running AutoHotkey process says it is, by window title."""
    if sys.platform != "win32":
        return {}
    found: dict[int, str] = {}

    def visit(window: int, _param: int) -> bool:
        class_name = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(window, class_name, len(class_name))
        if class_name.value == "AutoHotkey":
            title = ctypes.create_unicode_buffer(1024)
            _user32.GetWindowTextW(window, title, len(title))
            path = script_path_from_title(title.value)
            if path:
                pid = wintypes.DWORD()
                _user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
                found[pid.value] = path
        return True

    _user32.EnumWindows(_ENUM_WINDOWS_PROC(visit), 0)
    return found


def stop(pid: int, executable: Path) -> bool:
    """End a UI Access script this app holds no handle for.

    That is any script left running from an earlier session. Returns False for
    a process that is not a UI Access AutoHotkey, or that would not close.
    """
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        script = Path(folder) / "stop.ahk"
        script.write_text(_STOP_SCRIPT, encoding="utf-8")
        try:
            helper = launch(executable, str(script), str(pid))
        except OSError:
            return False
        try:
            return helper.wait(timeout=10) == 0
        except subprocess.TimeoutExpired:
            helper.terminate()
            return False
