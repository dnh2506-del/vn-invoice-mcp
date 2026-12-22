"""Safe 64-bit/32-bit Win32 native drag-and-drop hook (`WM_DROPFILES`) via stdlib ctypes."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from typing import Any, Protocol

GWLP_WNDPROC = -4
WM_DROPFILES = 0x0233
HDROP_COUNT_QUERY = 0xFFFFFFFF


class Win32DndApi(Protocol):
    """Platform-neutral interface abstracting Win32 window subclassing and HDROP queries."""

    def get_parent(self, hwnd: int) -> int: ...

    def set_window_long_ptr(self, hwnd: int, index: int, new_value: int) -> int: ...

    def call_window_proc(
        self, prev_proc: int, hwnd: int, msg: int, wparam: int, lparam: int
    ) -> int: ...

    def drag_accept_files(self, hwnd: int, accept: bool) -> None: ...

    def drag_query_file_count(self, hdrop: int) -> int: ...

    def drag_query_file_path(self, hdrop: int, index: int) -> str: ...

    def drag_finish(self, hdrop: int) -> None: ...

    def make_wndproc(self, callback: Callable[[int, int, int, int], int]) -> tuple[object, int]: ...


def _load_default_win32_libs() -> tuple[Any, Any, Any]:
    if sys.platform != "win32":
        raise OSError("Win32 drag-and-drop is only supported on Windows.")
    windll = getattr(ctypes, "windll", None)
    winfunctype = getattr(ctypes, "WINFUNCTYPE", None)
    if windll is None or winfunctype is None:
        raise OSError("ctypes.windll or ctypes.WINFUNCTYPE is unavailable.")
    return windll.user32, windll.shell32, winfunctype


class CtypesWin32Api:
    """Explicit 64-bit/32-bit typed wrapper around `user32` and `shell32` DnD APIs."""

    def __init__(
        self,
        *,
        user32: Any = None,
        shell32: Any = None,
        winfunctype_factory: Any = None,
        pointer_size: int | None = None,
    ) -> None:
        if user32 is None or shell32 is None or winfunctype_factory is None:
            def_user32, def_shell32, def_factory = _load_default_win32_libs()
            user32 = def_user32 if user32 is None else user32
            shell32 = def_shell32 if shell32 is None else shell32
            winfunctype_factory = (
                def_factory if winfunctype_factory is None else winfunctype_factory
            )

        self._user32 = user32
        self._shell32 = shell32
        self._winfunctype_factory = winfunctype_factory
        self._pointer_size = (
            pointer_size if pointer_size is not None else ctypes.sizeof(ctypes.c_void_p)
        )
        if self._pointer_size not in (4, 8):
            raise ValueError(f"Unsupported pointer size: {self._pointer_size}")

        self._get_parent = user32.GetParent
        self._get_parent.argtypes = [ctypes.c_void_p]
        self._get_parent.restype = ctypes.c_void_p

        if self._pointer_size == 8:
            self._set_wndproc = user32.SetWindowLongPtrW
            self._set_wndproc.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            self._set_wndproc.restype = ctypes.c_ssize_t
        else:
            self._set_wndproc = user32.SetWindowLongW
            self._set_wndproc.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
            self._set_wndproc.restype = ctypes.c_long

        self._call_wndproc = user32.CallWindowProcW
        self._call_wndproc.argtypes = [
            ctypes.c_ssize_t,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        self._call_wndproc.restype = ctypes.c_ssize_t

        self._drag_accept_files = shell32.DragAcceptFiles
        self._drag_accept_files.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._drag_accept_files.restype = None

        self._drag_query_file = shell32.DragQueryFileW
        self._drag_query_file.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_wchar_p,
            ctypes.c_uint,
        ]
        self._drag_query_file.restype = ctypes.c_uint

        self._drag_finish = shell32.DragFinish
        self._drag_finish.argtypes = [ctypes.c_void_p]
        self._drag_finish.restype = None

    @property
    def pointer_size(self) -> int:
        """Configured pointer width in bytes (4 or 8)."""
        return self._pointer_size

    def get_parent(self, hwnd: int) -> int:
        """Return parent HWND or 0 when `hwnd` is already top-level."""
        return int(self._get_parent(hwnd) or 0)

    def set_window_long_ptr(self, hwnd: int, index: int, new_value: int) -> int:
        """Replace window attribute using pointer-width-safe `SetWindowLong(Ptr)W`."""
        return int(self._set_wndproc(hwnd, index, new_value) or 0)

    def call_window_proc(
        self, prev_proc: int, hwnd: int, msg: int, wparam: int, lparam: int
    ) -> int:
        """Forward unhandled window messages to the previous WndProc."""
        return int(self._call_wndproc(prev_proc, hwnd, msg, wparam, lparam) or 0)

    def drag_accept_files(self, hwnd: int, accept: bool) -> None:
        """Enable or disable `WM_DROPFILES` delivery on `hwnd`."""
        self._drag_accept_files(hwnd, 1 if accept else 0)

    def drag_query_file_count(self, hdrop: int) -> int:
        """Query the number of dropped paths in an `HDROP` handle."""
        return int(self._drag_query_file(hdrop, HDROP_COUNT_QUERY, None, 0) or 0)

    def drag_query_file_path(self, hdrop: int, index: int) -> str:
        """Read a single Unicode path at `index` from an `HDROP` handle."""
        length = int(self._drag_query_file(hdrop, index, None, 0) or 0)
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        self._drag_query_file(hdrop, index, buffer, length + 1)
        return str(buffer.value)

    def drag_finish(self, hdrop: int) -> None:
        """Release memory associated with an `HDROP` handle."""
        self._drag_finish(hdrop)

    def make_wndproc(self, callback: Callable[[int, int, int, int], int]) -> tuple[object, int]:
        """Build a native WndProc callback and return `(hard_ref, function_pointer_int)`."""
        wndproc_type = self._winfunctype_factory(
            ctypes.c_ssize_t,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        )

        def _wrapped(hwnd: int | None, msg: int, wparam: int, lparam: int) -> int:
            return int(callback(int(hwnd or 0), int(msg), int(wparam), int(lparam)))

        cb = wndproc_type(_wrapped)
        ptr = ctypes.cast(cb, ctypes.c_void_p).value
        if ptr is None or ptr == 0:
            raise RuntimeError("Failed to obtain native address for WndProc callback.")
        return cb, int(ptr)


class Win32DropHook:
    """Subclass a top-level Win32 window to receive `WM_DROPFILES` with safe GC pinning."""

    def __init__(
        self,
        widget_hwnd: int,
        on_drop: Callable[[list[str]], None],
        *,
        api: Win32DndApi | None = None,
    ) -> None:
        self._widget_hwnd = widget_hwnd
        self._on_drop = on_drop
        self._api: Win32DndApi = api if api is not None else CtypesWin32Api()
        self._target_hwnd: int = 0
        self._prev_wndproc: int = 0
        self._wndproc_ref: object | None = None
        self._attached: bool = False

    @property
    def is_attached(self) -> bool:
        """Return True while the subclass hook is actively installed."""
        return self._attached

    @property
    def target_hwnd(self) -> int:
        """Top-level HWND targeted by the hook (0 before `attach()`)."""
        return self._target_hwnd

    def _handle_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_DROPFILES:
            dropped: list[str] = []
            try:
                count = self._api.drag_query_file_count(wparam)
                for idx in range(count):
                    path_text = self._api.drag_query_file_path(wparam, idx)
                    if path_text:
                        dropped.append(path_text)
            finally:
                self._api.drag_finish(wparam)
            if dropped:
                self._on_drop(dropped)
            return 0
        return self._api.call_window_proc(self._prev_wndproc, hwnd, msg, wparam, lparam)

    def attach(self) -> None:
        """Resolve top-level HWND, pin callback reference, subclass WndProc, enable drops."""
        if self._attached:
            return
        parent = self._api.get_parent(self._widget_hwnd)
        target = parent if parent != 0 else self._widget_hwnd
        cb_ref, cb_ptr = self._api.make_wndproc(self._handle_message)
        self._wndproc_ref = cb_ref
        self._target_hwnd = target
        prev = self._api.set_window_long_ptr(target, GWLP_WNDPROC, cb_ptr)
        if prev == 0:
            self._wndproc_ref = None
            self._target_hwnd = 0
            raise OSError("SetWindowLong(Ptr)W failed to install drag-and-drop hook.")
        self._prev_wndproc = prev
        self._attached = True
        self._api.drag_accept_files(target, True)

    def detach(self) -> None:
        """Idempotently restore previous WndProc BEFORE releasing the callback hard-reference."""
        if not self._attached:
            return
        self._attached = False
        try:
            self._api.drag_accept_files(self._target_hwnd, False)
            if self._prev_wndproc != 0:
                self._api.set_window_long_ptr(self._target_hwnd, GWLP_WNDPROC, self._prev_wndproc)
        finally:
            self._prev_wndproc = 0
            self._target_hwnd = 0
            self._wndproc_ref = None


__all__ = [
    "GWLP_WNDPROC",
    "HDROP_COUNT_QUERY",
    "WM_DROPFILES",
    "CtypesWin32Api",
    "Win32DndApi",
    "Win32DropHook",
]
