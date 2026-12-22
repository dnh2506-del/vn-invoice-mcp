"""Unit tests for `vn_invoice_mcp.ui.win32_dnd` (64-bit/32-bit ctypes, GC pin, Unicode DnD)."""

from __future__ import annotations

import ctypes
import gc
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from vn_invoice_mcp.ui.win32_dnd import (
    GWLP_WNDPROC,
    HDROP_COUNT_QUERY,
    WM_DROPFILES,
    CtypesWin32Api,
    Win32DropHook,
    _load_default_win32_libs,
)


class _FakeWinFunc:
    def __init__(self, impl: Callable[..., Any]) -> None:
        self._impl = impl
        self.argtypes: list[Any] = []
        self.restype: Any = None
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        return self._impl(*args)


def _make_fake_libs(
    *,
    parent_hwnd: int = 2002,
    prev_wndproc: int = 3003,
    dropped_paths: tuple[str, ...] = ("Hóa đơn tháng 12.xml", "bang_ke.xlsx"),
    query_raises: bool = False,
) -> tuple[Any, Any, Any, dict[str, _FakeWinFunc]]:
    state: dict[str, int] = {"wndproc": prev_wndproc}

    def _get_parent(_hwnd: int) -> int:
        return parent_hwnd

    def _set_wndproc(_hwnd: int, _index: int, new_val: int) -> int:
        old = state["wndproc"]
        state["wndproc"] = new_val
        return old

    def _call_wndproc(prev: int, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        return prev + hwnd + msg + wparam + lparam

    def _drag_accept(_hwnd: int, _accept: int) -> None:
        return None

    def _drag_query(_hdrop: int, idx: int, buf: Any, _size: int) -> int:
        if query_raises:
            raise RuntimeError("hdrop read failed")
        if idx == HDROP_COUNT_QUERY:
            return len(dropped_paths)
        target = dropped_paths[idx]
        if buf is None:
            return len(target)
        buf.value = target
        return len(target)

    def _drag_finish(_hdrop: int) -> None:
        return None

    funcs: dict[str, _FakeWinFunc] = {
        "GetParent": _FakeWinFunc(_get_parent),
        "SetWindowLongPtrW": _FakeWinFunc(_set_wndproc),
        "SetWindowLongW": _FakeWinFunc(_set_wndproc),
        "CallWindowProcW": _FakeWinFunc(_call_wndproc),
        "DragAcceptFiles": _FakeWinFunc(_drag_accept),
        "DragQueryFileW": _FakeWinFunc(_drag_query),
        "DragFinish": _FakeWinFunc(_drag_finish),
    }
    user32 = SimpleNamespace(
        GetParent=funcs["GetParent"],
        SetWindowLongPtrW=funcs["SetWindowLongPtrW"],
        SetWindowLongW=funcs["SetWindowLongW"],
        CallWindowProcW=funcs["CallWindowProcW"],
    )
    shell32 = SimpleNamespace(
        DragAcceptFiles=funcs["DragAcceptFiles"],
        DragQueryFileW=funcs["DragQueryFileW"],
        DragFinish=funcs["DragFinish"],
    )
    return user32, shell32, ctypes.CFUNCTYPE, funcs


@pytest.mark.unit
@pytest.mark.parametrize("pointer_size", [8, 4])
def test_ctypes_win32_api_argtypes_restype_and_unicode_paths(pointer_size: int) -> None:
    """Verify explicit 64-bit/32-bit `argtypes`/`restype` and Unicode Vietnamese DnD queries."""
    user32, shell32, factory, funcs = _make_fake_libs()
    api = CtypesWin32Api(
        user32=user32,
        shell32=shell32,
        winfunctype_factory=factory,
        pointer_size=pointer_size,
    )
    assert api.pointer_size == pointer_size
    assert funcs["GetParent"].argtypes == [ctypes.c_void_p]
    assert funcs["GetParent"].restype == ctypes.c_void_p
    assert funcs["CallWindowProcW"].argtypes == [
        ctypes.c_ssize_t,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    assert funcs["CallWindowProcW"].restype == ctypes.c_ssize_t
    assert funcs["DragAcceptFiles"].argtypes == [ctypes.c_void_p, ctypes.c_int]
    assert funcs["DragAcceptFiles"].restype is None
    assert funcs["DragQueryFileW"].argtypes == [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_wchar_p,
        ctypes.c_uint,
    ]
    assert funcs["DragQueryFileW"].restype == ctypes.c_uint
    assert funcs["DragFinish"].argtypes == [ctypes.c_void_p]
    assert funcs["DragFinish"].restype is None

    if pointer_size == 8:
        assert funcs["SetWindowLongPtrW"].argtypes == [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_ssize_t,
        ]
        assert funcs["SetWindowLongPtrW"].restype == ctypes.c_ssize_t
    else:
        assert funcs["SetWindowLongW"].argtypes == [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_long,
        ]
        assert funcs["SetWindowLongW"].restype == ctypes.c_long

    assert api.get_parent(1001) == 2002
    assert api.set_window_long_ptr(2002, GWLP_WNDPROC, 4004) == 3003
    assert api.call_window_proc(3003, 2002, 1, 2, 3) == 5011
    api.drag_accept_files(2002, True)
    assert funcs["DragAcceptFiles"].calls[-1] == (2002, 1)
    api.drag_accept_files(2002, False)
    assert funcs["DragAcceptFiles"].calls[-1] == (2002, 0)
    assert api.drag_query_file_count(77) == 2
    assert api.drag_query_file_path(77, 0) == "Hóa đơn tháng 12.xml"
    assert api.drag_query_file_path(77, 1) == "bang_ke.xlsx"
    api.drag_finish(77)
    assert funcs["DragFinish"].calls[-1] == (77,)

    cb_ref, ptr = api.make_wndproc(lambda _h, _m, _w, _l: 9)
    assert cb_ref is not None
    assert ptr != 0


@pytest.mark.unit
def test_ctypes_win32_api_invalid_pointer_size_and_empty_path() -> None:
    """Reject unsupported pointer width and handle zero-length dropped filename cleanly."""
    user32, shell32, factory, _ = _make_fake_libs(dropped_paths=("",))
    with pytest.raises(ValueError, match="Unsupported pointer size"):
        CtypesWin32Api(
            user32=user32,
            shell32=shell32,
            winfunctype_factory=factory,
            pointer_size=16,
        )
    api = CtypesWin32Api(
        user32=user32, shell32=shell32, winfunctype_factory=factory, pointer_size=8
    )
    assert api.drag_query_file_path(55, 0) == ""


@pytest.mark.unit
def test_load_default_win32_libs_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover non-Windows rejection, missing ctypes attrs, and valid mocked Windows lookup."""
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(OSError):
        _load_default_win32_libs()

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", None, raising=False)
    with pytest.raises(OSError):
        _load_default_win32_libs()

    fake_user32 = object()
    fake_shell32 = object()
    fake_factory = object()
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=fake_user32, shell32=fake_shell32),
        raising=False,
    )
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", fake_factory, raising=False)
    got_u, got_s, got_f = _load_default_win32_libs()
    assert got_u is fake_user32
    assert got_s is fake_shell32
    assert got_f is fake_factory


@pytest.mark.unit
def test_win32_drop_hook_lifecycle_gc_pin_and_passthrough() -> None:
    """Verify parent resolution, GC hard-ref pinning, WM_DROPFILES, DragFinish, and detach."""
    user32, shell32, factory, funcs = _make_fake_libs(parent_hwnd=2002, prev_wndproc=3003)
    api = CtypesWin32Api(
        user32=user32, shell32=shell32, winfunctype_factory=factory, pointer_size=8
    )
    received: list[list[str]] = []
    hook = Win32DropHook(1001, received.append, api=api)
    assert hook.is_attached is False
    assert hook.target_hwnd == 0

    hook.attach()
    assert hook.is_attached is True
    assert hook.target_hwnd == 2002
    assert hook._wndproc_ref is not None
    # Idempotent attach
    hook.attach()
    assert len(funcs["SetWindowLongPtrW"].calls) == 1

    # Hard reference survives GC while attached.
    gc.collect()
    assert hook._wndproc_ref is not None

    # Handle WM_DROPFILES -> extracts Unicode paths and calls DragFinish.
    assert hook._handle_message(2002, WM_DROPFILES, 88, 0) == 0
    assert received == [["Hóa đơn tháng 12.xml", "bang_ke.xlsx"]]
    assert funcs["DragFinish"].calls[-1] == (88,)

    # Non-drop message passes through CallWindowProcW.
    assert hook._handle_message(2002, 0x000F, 1, 2) == 3003 + 2002 + 0x000F + 1 + 2

    # Detach restores previous WndProc BEFORE releasing hard reference.
    hook.detach()
    assert hook.is_attached is False
    assert hook._wndproc_ref is None
    assert hook.target_hwnd == 0
    assert funcs["SetWindowLongPtrW"].calls[-1] == (2002, GWLP_WNDPROC, 3003)
    # Idempotent detach
    hook.detach()
    assert len(funcs["SetWindowLongPtrW"].calls) == 2


@pytest.mark.unit
def test_win32_drop_hook_fallback_hwnd_error_and_drag_finish_finally() -> None:
    """Fallback to widget HWND when parent=0, roll back on error, always call DragFinish."""
    # SetWindowLongPtrW returns 0 -> raises OSError and clears ref.
    u_fail, s_fail, f_fail, _ = _make_fake_libs(parent_hwnd=0, prev_wndproc=0)
    api_fail = CtypesWin32Api(
        user32=u_fail, shell32=s_fail, winfunctype_factory=f_fail, pointer_size=8
    )
    hook_fail = Win32DropHook(1001, lambda _p: None, api=api_fail)
    with pytest.raises(OSError):
        hook_fail.attach()
    assert hook_fail.is_attached is False
    assert hook_fail._wndproc_ref is None

    # DragQueryFileW raises -> DragFinish is still invoked in finally.
    u_err, s_err, f_err, funcs_err = _make_fake_libs(
        parent_hwnd=0, prev_wndproc=5005, query_raises=True
    )
    api_err = CtypesWin32Api(user32=u_err, shell32=s_err, winfunctype_factory=f_err, pointer_size=8)
    hook_err = Win32DropHook(1001, lambda _p: None, api=api_err)
    hook_err.attach()
    assert hook_err.target_hwnd == 1001
    with pytest.raises(RuntimeError, match="hdrop read failed"):
        hook_err._handle_message(1001, WM_DROPFILES, 99, 0)
    assert funcs_err["DragFinish"].calls[-1] == (99,)
    hook_err.detach()
