"""Unit tests for offline Tkinter desktop GUI (`vn_invoice_mcp.ui.tk_app`) and `vninv gui`."""

from __future__ import annotations

import re
import sys
import tkinter as tk
from collections.abc import Callable, Sequence
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any

import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli import gui_cmd
from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_OK
from vn_invoice_mcp.cli.recon_state import RECON_STATE_FILENAME
from vn_invoice_mcp.ui import tk_app
from vn_invoice_mcp.ui.controller import UiEvent, UiProgressEvent, UiResultEvent
from vn_invoice_mcp.ui.job_protocol import (
    JobAction,
    JobProtocolError,
    JobRequest,
    JobResult,
    SafeFileOpener,
)
from vn_invoice_mcp.ui.tk_app import TkDialogProvider, VnInvoiceTkApp, launch_desktop_app


class _FakeDialogs:
    def __init__(self, *, dir_choice: str = "", file_choice: str = "") -> None:
        self.dir_choice = dir_choice
        self.file_choice = file_choice
        self.infos: list[tuple[str, str]] = []
        self.errors: list[tuple[str, str]] = []

    def ask_directory(self, _title: str) -> str:
        return self.dir_choice

    def ask_open_file(self, _title: str, _filetypes: Sequence[tuple[str, str]]) -> str:
        return self.file_choice

    def show_info(self, title: str, message: str) -> None:
        self.infos.append((title, message))

    def show_error(self, title: str, message: str) -> None:
        self.errors.append((title, message))


class _FakeController:
    def __init__(self, *, accept_submit: bool = True) -> None:
        self.accept_submit = accept_submit
        self.submitted: list[JobRequest] = []
        self.events: list[UiEvent] = []

    def submit(self, request: JobRequest) -> bool:
        self.submitted.append(request)
        return self.accept_submit

    def poll_events(self) -> list[UiEvent]:
        drained = list(self.events)
        self.events.clear()
        return drained


class _FakeDndHook:
    def __init__(self) -> None:
        self.detached = 0

    def attach(self) -> None:
        return None

    def detach(self) -> None:
        self.detached += 1


@pytest.mark.unit
def test_tk_app_paths_dialogs_actions_queue_and_destroy(tmp_path: Path) -> None:
    """Mount real withdrawn `tk.Tk`, exercise browse/actions/queue/destroy without modals."""
    xml_dir = tmp_path / "xml_src"
    xml_dir.mkdir()
    excel_file = tmp_path / "bang_ke.xlsx"
    excel_file.write_bytes(b"xlsx")
    review_dir = tmp_path / "review"
    review_dir.mkdir()
    review_xlsx = review_dir / "recon_report.xlsx"
    review_xlsx.write_bytes(b"xlsx")
    (review_dir / RECON_STATE_FILENAME).write_text("{}", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    dialogs = _FakeDialogs(dir_choice=str(xml_dir), file_choice=str(excel_file))
    controller = _FakeController()
    opened: list[str] = []
    opener = SafeFileOpener(opener=opened.append)
    hook = _FakeDndHook()

    root = tk.Tk()
    root.withdraw()
    try:
        ui = VnInvoiceTkApp(
            root,
            initial_paths=[str(xml_dir), str(excel_file), str(tmp_path / "missing.txt")],
            controller=controller,  # type: ignore[arg-type]
            file_opener=opener,
            dialogs=dialogs,
            dnd_hook_factory=lambda _r, _cb: hook,
            poll_interval_ms=50,
        )
        assert ui.xml_var.get() == str(xml_dir)
        assert ui.excel_var.get() == str(excel_file)

        # Applying review report populates excel_var too.
        ui.apply_dropped_paths([review_xlsx])
        assert ui.excel_var.get() == str(review_xlsx)

        # Browse buttons use injected dialogs without blocking.
        ui.xml_var.set("")
        ui.excel_var.set("")
        ui.out_var.set("")
        ui.browse_xml()
        ui.browse_excel()
        dialogs.dir_choice = str(out_dir)
        ui.browse_out_dir()
        assert ui.xml_var.get() == str(xml_dir)
        assert ui.excel_var.get() == str(excel_file)
        assert ui.out_var.get() == str(out_dir)

        # Open report before any run shows info dialog.
        ui.open_last_report()
        assert len(dialogs.infos) == 1

        # Missing-field validations trigger error dialogs (no modals).
        ui.xml_var.set("")
        ui.excel_var.set("")
        ui.out_var.set("")
        ui.run_audit()
        ui.run_recon()
        ui.run_apply_review()
        ui.run_shadow()
        assert len(dialogs.errors) == 4

        # Valid submissions for all 4 actions.
        ui.xml_var.set(str(xml_dir))
        ui.excel_var.set(str(excel_file))
        ui.out_var.set(str(out_dir))
        ui.run_audit()
        ui.run_recon()
        ui.run_apply_review()
        ui.run_shadow()
        assert [r.action for r in controller.submitted] == [
            JobAction.AUDIT,
            JobAction.RECON,
            JobAction.APPLY_REVIEW,
            JobAction.SHADOW,
        ]

        # Busy guard shows error dialog.
        controller.accept_submit = False
        ui.run_shadow()
        assert len(dialogs.errors) == 5
        controller.accept_submit = True

        # Queue polling: progress + recon success (auto-opens .xlsx) + failed job.
        controller.events.extend(
            [
                UiProgressEvent(action="recon", message_vi="Đang đối soát..."),
                UiResultEvent(
                    result=JobResult(
                        ok=True,
                        exit_code=EXIT_OK,
                        action="recon",
                        summary={"green_count": 4, "yellow_count": 1, "red_count": 2},
                        output_paths=(str(review_xlsx),),
                        message_vi="Hoàn tất đối soát.",
                    )
                ),
            ]
        )
        ui._poll_queue()
        assert ui.green_var.get() == "4"
        assert ui.yellow_var.get() == "1"
        assert ui.red_var.get() == "2"
        assert opened == [str(review_xlsx)]

        # Re-open last report explicitly.
        ui.open_last_report()
        assert len(opened) == 2

        # Failed result shows error dialog without crashing.
        controller.events.append(
            UiResultEvent(
                result=JobResult(
                    ok=False,
                    exit_code=EXIT_INPUT_ERROR,
                    action="audit",
                    message_vi="Lỗi đọc XML.",
                )
            )
        )
        ui._poll_queue()
        assert dialogs.errors[-1] == ("Lỗi tác vụ", "Lỗi đọc XML.")

        # Opener error reports error cleanly.
        ui._last_report_path = str(tmp_path / "danger.exe")
        ui.open_last_report()
        assert dialogs.errors[-1][0] == "Không mở được báo cáo"

        # Child widget <Destroy> event is ignored; root destroy cancels timer & detaches hook.
        child = tk.Frame(root)
        fake_child_event: Any = type("Evt", (), {"widget": child})()
        ui._on_destroy(fake_child_event)
        assert hook.detached == 0
        assert ui._after_id is not None

        root.update()
    finally:
        root.destroy()

    assert hook.detached == 1


@pytest.mark.unit
def test_tk_dialog_provider_and_dnd_factory_and_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover `TkDialogProvider`, `_default_dnd_hook_factory`, and `launch_desktop_app`."""
    provider = TkDialogProvider()
    monkeypatch.setattr(filedialog, "askdirectory", lambda title: f"dir:{title}")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda title, filetypes: f"file:{title}")
    info_calls: list[tuple[str, str]] = []
    err_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(messagebox, "showinfo", lambda t, m: info_calls.append((t, m)))
    monkeypatch.setattr(messagebox, "showerror", lambda t, m: err_calls.append((t, m)))

    assert provider.ask_directory("T") == "dir:T"
    assert provider.ask_open_file("F", [("Excel", "*.xlsx")]) == "file:F"
    provider.show_info("I", "msg")
    provider.show_error("E", "err")
    assert info_calls == [("I", "msg")]
    assert err_calls == [("E", "err")]

    # Non-Windows returns None from default DnD factory.
    monkeypatch.setattr(sys, "platform", "linux")
    assert tk_app._default_dnd_hook_factory(object(), lambda _p: None) is None  # type: ignore[arg-type]

    # Mocked Windows success and fail-soft exception.
    monkeypatch.setattr(sys, "platform", "win32")

    class _DummyRoot:
        def update_idletasks(self) -> None:
            return None

        def winfo_id(self) -> int:
            return 1001

    class _GoodHook:
        def __init__(self, _hwnd: int, _cb: Callable[[list[str]], None]) -> None:
            self.attached = False

        def attach(self) -> None:
            self.attached = True

        def detach(self) -> None:
            return None

    monkeypatch.setattr(tk_app, "Win32DropHook", _GoodHook)
    created = tk_app._default_dnd_hook_factory(_DummyRoot(), lambda _p: None)  # type: ignore[arg-type]
    assert isinstance(created, _GoodHook) and created.attached is True

    class _BadHook:
        def __init__(self, _hwnd: int, _cb: Callable[[list[str]], None]) -> None:
            raise OSError("hook denied")

    monkeypatch.setattr(tk_app, "Win32DropHook", _BadHook)
    assert tk_app._default_dnd_hook_factory(_DummyRoot(), lambda _p: None) is None  # type: ignore[arg-type]

    # Test launch_desktop_app with real withdrawn root and mocked mainloop.
    root = tk.Tk()
    root.withdraw()
    try:
        entered: list[bool] = []
        monkeypatch.setattr(root, "mainloop", lambda: entered.append(True))
        code = launch_desktop_app(
            root=root,
            controller=_FakeController(),  # type: ignore[arg-type]
            dialogs=_FakeDialogs(),
            dnd_hook_factory=lambda _r, _cb: _FakeDndHook(),
        )
        assert code == EXIT_OK
        assert entered == [True]
    finally:
        root.destroy()


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


@pytest.mark.unit
def test_cli_gui_help_and_desktop_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """`vninv gui --help` is visible and `vninv gui <paths>` delegates to `_launch_gui`."""
    runner = CliRunner()
    plain_env = {"NO_COLOR": "1", "TERM": "dumb"}
    root_help = runner.invoke(app, ["--help"], env=plain_env)
    assert root_help.exit_code == EXIT_OK
    root_text = _strip_ansi(root_help.stdout)
    assert "gui" in root_text
    assert "_guard" not in root_text

    gui_help = runner.invoke(app, ["gui", "--help"], env=plain_env)
    assert gui_help.exit_code == EXIT_OK
    gui_text = _strip_ansi(gui_help.stdout)
    assert "--job-file" in gui_text
    assert "--result-file" in gui_text

    seen: list[list[str]] = []
    monkeypatch.setattr(gui_cmd, "_launch_gui", lambda paths: (seen.append(paths), EXIT_OK)[1])
    res_ok = runner.invoke(app, ["gui", "sample_dir"])
    assert res_ok.exit_code == EXIT_OK
    assert seen == [["sample_dir"]]

    monkeypatch.setattr(gui_cmd, "_launch_gui", lambda _paths: EXIT_INPUT_ERROR)
    res_err = runner.invoke(app, ["gui"])
    assert res_err.exit_code == EXIT_INPUT_ERROR
    assert isinstance(JobProtocolError(EXIT_INPUT_ERROR, "x"), Exception)
