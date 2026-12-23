"""Offline stdlib Tkinter desktop GUI for `vninv gui` (zero float, zero network ports)."""

from __future__ import annotations

import contextlib
import os
import sys
import tkinter as tk
from collections.abc import Callable, Sequence
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Protocol, cast

from vn_invoice_mcp.cli.exit_codes import EXIT_OK
from vn_invoice_mcp.ui.controller import (
    UiController,
    UiProgressEvent,
    UiResultEvent,
    classify_dropped_paths,
    suggest_output_dir,
)
from vn_invoice_mcp.ui.job_protocol import (
    BUILTIN_BANK_PROFILE_CHOICES,
    BUILTIN_PROFILE_CHOICES,
    EXPORT_TARGET_CHOICES,
    FLOW_MODE_CHOICES,
    GRANULARITY_CHOICES,
    JobAction,
    JobProtocolError,
    JobRequest,
    JobResult,
    SafeFileOpener,
)
from vn_invoice_mcp.ui.win32_dnd import Win32DropHook


class DialogProvider(Protocol):
    """Injectable dialog abstraction preventing modal hangs in automated UI tests."""

    def ask_directory(self, title: str, *, initialdir: str | None = None) -> str: ...

    def ask_open_file(
        self,
        title: str,
        filetypes: Sequence[tuple[str, str]],
        *,
        initialdir: str | None = None,
    ) -> str: ...

    def show_info(self, title: str, message: str) -> None: ...

    def show_error(self, title: str, message: str) -> None: ...


class TkDialogProvider:
    """Default dialog provider delegating to stdlib `tkinter.filedialog` and `messagebox`."""

    def ask_directory(self, title: str, *, initialdir: str | None = None) -> str:
        """Prompt user to pick a directory."""
        if initialdir:
            norm_init = os.path.normpath(initialdir)
            return str(filedialog.askdirectory(title=title, initialdir=norm_init) or "")
        return str(filedialog.askdirectory(title=title) or "")

    def ask_open_file(
        self,
        title: str,
        filetypes: Sequence[tuple[str, str]],
        *,
        initialdir: str | None = None,
    ) -> str:
        """Prompt user to pick a file."""
        if initialdir:
            norm_init = os.path.normpath(initialdir)
            return str(
                filedialog.askopenfilename(
                    title=title, filetypes=list(filetypes), initialdir=norm_init
                )
                or ""
            )
        return str(filedialog.askopenfilename(title=title, filetypes=list(filetypes)) or "")

    def show_info(self, title: str, message: str) -> None:
        """Display an informational message dialog."""
        messagebox.showinfo(title, message)

    def show_error(self, title: str, message: str) -> None:
        """Display an error message dialog."""
        messagebox.showerror(title, message)


def _norm_path_str(raw: str | Path) -> str:
    cleaned = str(raw).strip()
    return os.path.normpath(cleaned) if cleaned else ""


def _nearest_existing_dir(raw: str) -> Path | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    candidate = Path(cleaned)
    if candidate.is_dir():
        return candidate
    cur = candidate.parent
    while True:
        if cur.is_dir():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


class DndHookProtocol(Protocol):
    """Minimal protocol for an attachable/detachable drag-and-drop hook."""

    def attach(self) -> None: ...

    def detach(self) -> None: ...


DndHookFactory = Callable[[tk.Tk, Callable[[list[str]], None]], DndHookProtocol | None]


def _default_dnd_hook_factory(
    root: tk.Tk, on_drop: Callable[[list[str]], None]
) -> DndHookProtocol | None:
    if sys.platform != "win32":
        return None
    try:
        root.update_idletasks()
        hook = Win32DropHook(root.winfo_id(), on_drop)
        hook.attach()
        return hook
    except Exception:
        return None


class VnInvoiceTkApp:
    """Offline Vietnamese ttk desktop interface wrapping `UiController`."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        initial_paths: Sequence[str] = (),
        controller: UiController | None = None,
        file_opener: SafeFileOpener | None = None,
        dialogs: DialogProvider | None = None,
        dnd_hook_factory: DndHookFactory | None = None,
        poll_interval_ms: int = 100,
    ) -> None:
        self._root = root
        self._controller = controller if controller is not None else UiController()
        self._file_opener = file_opener if file_opener is not None else SafeFileOpener()
        self._dialogs: DialogProvider = dialogs if dialogs is not None else TkDialogProvider()
        self._poll_interval_ms = max(10, poll_interval_ms)
        self._after_id: str | None = None
        self._destroyed = False
        self._last_report_path: str | None = None
        self._last_browse_dir: Path | None = None

        self.xml_var = tk.StringVar(master=root, value="")
        self.excel_var = tk.StringVar(master=root, value="")
        self.bank_var = tk.StringVar(master=root, value="")
        self.out_var = tk.StringVar(master=root, value="")
        self.profile_var = tk.StringVar(master=root, value="auto")
        self.bank_profile_var = tk.StringVar(master=root, value="auto")
        self.flow_mode_var = tk.StringVar(master=root, value="payable")
        self.review_sheet_var = tk.BooleanVar(master=root, value=True)
        self.green_var = tk.StringVar(master=root, value="0")
        self.yellow_var = tk.StringVar(master=root, value="0")
        self.red_var = tk.StringVar(master=root, value="0")
        self.status_var = tk.StringVar(master=root, value="Sẵn sàng (offline, không mở cổng mạng).")
        self.cnb_payroll_var = tk.StringVar(master=root, value="")
        self.cnb_c12_var = tk.StringVar(master=root, value="")
        self.cnb_d02_var = tk.StringVar(master=root, value="")
        self.cnb_batch_var = tk.StringVar(master=root, value="")
        self.cnb_bank_var = tk.StringVar(master=root, value="")
        self.cnb_period_var = tk.StringVar(master=root, value="2026-08")
        self.cnb_region_var = tk.StringVar(master=root, value="1")
        self.export_target_var = tk.StringVar(master=root, value="misa")
        self.export_granularity_var = tk.StringVar(master=root, value="line")
        self.export_threshold_var = tk.StringVar(master=root, value="5000000")
        self.export_bank_json_var = tk.StringVar(master=root, value="")
        self.export_out_var = tk.StringVar(master=root, value="")

        self._root.title("vn-invoice-mcp - Kiểm tra & Đối soát Hóa đơn (Offline)")
        self._root.minsize(920, 560)
        self._build_widgets()

        hook_factory = (
            dnd_hook_factory if dnd_hook_factory is not None else _default_dnd_hook_factory
        )
        self._dnd_hook: DndHookProtocol | None = hook_factory(self._root, self.apply_dropped_paths)

        self._root.bind("<Destroy>", self._on_destroy, add="+")
        if initial_paths:
            self.apply_dropped_paths(initial_paths)
        self._schedule_poll()

    def _build_widgets(self) -> None:
        main = ttk.Frame(self._root, padding=12)
        main.pack(fill="both", expand=True)

        notebook = ttk.Notebook(main)
        notebook.pack(fill="x")
        self._notebook = notebook

        tab_inv = ttk.Frame(notebook, padding=8)
        tab_cnb = ttk.Frame(notebook, padding=8)
        tab_exp = ttk.Frame(notebook, padding=8)
        notebook.add(tab_inv, text="Hóa đơn & Công nợ")
        notebook.add(tab_cnb, text="Đối soát C&B (BHXH)")
        notebook.add(tab_exp, text="Xuất Kế toán (MISA/Fast/VAT)")

        form = ttk.LabelFrame(
            tab_inv, text="Đầu vào (chọn file, dán đường dẫn hoặc kéo-thả)", padding=10
        )
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="Thư mục / file XML:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.xml_var).grid(
            row=0, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(form, text="Browse...", command=self.browse_xml).grid(row=0, column=2, pady=4)

        ttk.Label(form, text="File Excel / CSV:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.excel_var).grid(
            row=1, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(form, text="Browse...", command=self.browse_excel).grid(row=1, column=2, pady=4)

        ttk.Label(form, text="File Sao kê Ngân hàng:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.bank_var).grid(
            row=2, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(form, text="Browse...", command=self.browse_bank).grid(row=2, column=2, pady=4)

        ttk.Label(form, text="Thư mục xuất báo cáo:").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.out_var).grid(
            row=3, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(form, text="Browse...", command=self.browse_out_dir).grid(
            row=3, column=2, pady=4
        )

        opts = ttk.Frame(form)
        opts.grid(row=4, column=0, columnspan=3, sticky="ew", pady=4)
        ttk.Label(opts, text="Profile cột Excel:").pack(side="left")
        ttk.Combobox(
            opts,
            textvariable=self.profile_var,
            values=BUILTIN_PROFILE_CHOICES,
            state="readonly",
            width=18,
        ).pack(side="left", padx=6)
        ttk.Label(opts, text="Profile Ngân hàng:").pack(side="left", padx=(8, 0))
        ttk.Combobox(
            opts,
            textvariable=self.bank_profile_var,
            values=BUILTIN_BANK_PROFILE_CHOICES,
            state="readonly",
            width=8,
        ).pack(side="left", padx=6)
        ttk.Label(opts, text="Luồng tiền:").pack(side="left", padx=(8, 0))
        ttk.Combobox(
            opts,
            textvariable=self.flow_mode_var,
            values=FLOW_MODE_CHOICES,
            state="readonly",
            width=10,
        ).pack(side="left", padx=6)
        ttk.Checkbutton(
            opts,
            text="Tạo sheet duyệt Vàng",
            variable=self.review_sheet_var,
        ).pack(side="left", padx=8)

        actions = ttk.Frame(tab_inv, padding=(0, 6, 0, 2))
        actions.pack(fill="x")
        ttk.Button(actions, text="Kiểm tra hóa đơn (Audit)", command=self.run_audit).pack(
            side="left", padx=4
        )
        ttk.Button(actions, text="Đối soát & Mở Excel (Recon)", command=self.run_recon).pack(
            side="left", padx=4
        )
        ttk.Button(actions, text="Đối soát 3 chiều (3-Way)", command=self.run_recon_3way).pack(
            side="left", padx=4
        )
        ttk.Button(
            actions, text="Áp dụng duyệt Vàng (Apply Review)", command=self.run_apply_review
        ).pack(side="left", padx=4)

        actions_util = ttk.Frame(tab_inv, padding=(0, 2, 0, 6))
        actions_util.pack(fill="x")
        ttk.Button(actions_util, text="Sinh dữ liệu giả (Shadow)", command=self.run_shadow).pack(
            side="left", padx=4
        )
        ttk.Button(actions_util, text="Xóa ô", command=self.clear_tab_invoice).pack(
            side="left", padx=4
        )
        ttk.Button(actions_util, text="Mở báo cáo", command=self.open_last_report).pack(
            side="right", padx=4
        )

        # Tab 2: C&B / BHXH reconciliation
        cnb_form = ttk.LabelFrame(
            tab_cnb,
            text="Đầu vào C&B / BHXH (chọn file, dán đường dẫn hoặc kéo-thả file/thư mục)",
            padding=8,
        )
        cnb_form.pack(fill="x")
        cnb_form.columnconfigure(1, weight=1)
        cnb_rows = (
            ("Bảng lương (.xlsx/.csv):", self.cnb_payroll_var, self.browse_cnb_payroll),
            ("C12-TS (tùy chọn):", self.cnb_c12_var, self.browse_cnb_c12),
            ("D02-LT (tùy chọn):", self.cnb_d02_var, self.browse_cnb_d02),
            ("Chi lương lô (tùy chọn):", self.cnb_batch_var, self.browse_cnb_batch),
            ("Sao kê NH (tùy chọn):", self.cnb_bank_var, self.browse_cnb_bank),
            ("Thư mục xuất báo cáo:", self.out_var, self.browse_out_dir),
        )
        for r_idx, (label, var, cmd) in enumerate(cnb_rows):
            ttk.Label(cnb_form, text=label).grid(row=r_idx, column=0, sticky="w", pady=2)
            ttk.Entry(cnb_form, textvariable=var).grid(
                row=r_idx, column=1, sticky="ew", padx=6, pady=2
            )
            ttk.Button(cnb_form, text="Browse...", command=cmd).grid(row=r_idx, column=2, pady=2)
        cnb_opts = ttk.Frame(tab_cnb, padding=(0, 6, 0, 2))
        cnb_opts.pack(fill="x")
        ttk.Label(cnb_opts, text="Kỳ (YYYY-MM):").pack(side="left")
        ttk.Entry(cnb_opts, textvariable=self.cnb_period_var, width=10).pack(side="left", padx=6)
        ttk.Label(cnb_opts, text="Vùng (1-4):").pack(side="left", padx=(8, 0))
        ttk.Combobox(
            cnb_opts,
            textvariable=self.cnb_region_var,
            values=("1", "2", "3", "4"),
            state="readonly",
            width=4,
        ).pack(side="left", padx=6)

        cnb_actions = ttk.Frame(tab_cnb, padding=(0, 2, 0, 6))
        cnb_actions.pack(fill="x")
        ttk.Button(cnb_actions, text="Chạy đối soát C&B (BHXH)", command=self.run_recon_cnb).pack(
            side="left", padx=4
        )
        ttk.Button(cnb_actions, text="Sinh mẫu C&B", command=self.run_shadow_cnb).pack(
            side="left", padx=4
        )
        ttk.Button(cnb_actions, text="Xóa ô", command=self.clear_tab_cnb).pack(side="left", padx=4)
        ttk.Button(cnb_actions, text="Mở báo cáo", command=self.open_last_report).pack(
            side="right", padx=4
        )

        # Tab 3: Accounting Exporters (MISA / Fast / VAT schedule)
        exp_form = ttk.LabelFrame(
            tab_exp,
            text="Xuất dữ liệu Kế toán — MISA / Fast / GTGT (chọn file hoặc kéo-thả XML/JSON)",
            padding=8,
        )
        exp_form.pack(fill="x")
        exp_form.columnconfigure(1, weight=1)
        ttk.Label(exp_form, text="Thư mục / file XML:").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(exp_form, textvariable=self.xml_var).grid(
            row=0, column=1, sticky="ew", padx=6, pady=2
        )
        ttk.Button(exp_form, text="Browse...", command=self.browse_xml).grid(
            row=0, column=2, pady=2
        )
        ttk.Label(exp_form, text="JSON 3-Way (tùy chọn):").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(exp_form, textvariable=self.export_bank_json_var).grid(
            row=1, column=1, sticky="ew", padx=6, pady=2
        )
        ttk.Button(exp_form, text="Browse...", command=self.browse_export_bank_json).grid(
            row=1, column=2, pady=2
        )
        ttk.Label(exp_form, text="File/thư mục xuất (.xlsx):").grid(
            row=2, column=0, sticky="w", pady=2
        )
        ttk.Entry(exp_form, textvariable=self.export_out_var).grid(
            row=2, column=1, sticky="ew", padx=6, pady=2
        )
        ttk.Button(exp_form, text="Browse...", command=self.browse_export_out).grid(
            row=2, column=2, pady=2
        )
        exp_opts = ttk.Frame(tab_exp, padding=(0, 6, 0, 2))
        exp_opts.pack(fill="x")
        ttk.Label(exp_opts, text="Đích:").pack(side="left")
        ttk.Combobox(
            exp_opts,
            textvariable=self.export_target_var,
            values=EXPORT_TARGET_CHOICES[:3],
            state="readonly",
            width=14,
        ).pack(side="left", padx=6)
        ttk.Label(exp_opts, text="Mức chi tiết:").pack(side="left", padx=(8, 0))
        ttk.Combobox(
            exp_opts,
            textvariable=self.export_granularity_var,
            values=GRANULARITY_CHOICES,
            state="readonly",
            width=8,
        ).pack(side="left", padx=6)
        ttk.Label(exp_opts, text="Ngưỡng TTKDTM (VND):").pack(side="left", padx=(8, 0))
        ttk.Entry(exp_opts, textvariable=self.export_threshold_var, width=12).pack(
            side="left", padx=6
        )

        exp_actions = ttk.Frame(tab_exp, padding=(0, 2, 0, 6))
        exp_actions.pack(fill="x")
        ttk.Button(exp_actions, text="Xuất bảng kế toán", command=self.run_export_accounting).pack(
            side="left", padx=4
        )
        ttk.Button(exp_actions, text="Xóa ô", command=self.clear_tab_export).pack(
            side="left", padx=4
        )
        ttk.Button(exp_actions, text="Mở báo cáo", command=self.open_last_report).pack(
            side="right", padx=4
        )

        summary = ttk.LabelFrame(main, text="Tóm tắt đối soát", padding=8)
        summary.pack(fill="x", pady=(0, 8))
        ttk.Label(summary, text="Xanh:").pack(side="left", padx=(4, 2))
        ttk.Label(summary, textvariable=self.green_var, width=6).pack(side="left", padx=(0, 16))
        ttk.Label(summary, text="Vàng:").pack(side="left", padx=(4, 2))
        ttk.Label(summary, textvariable=self.yellow_var, width=6).pack(side="left", padx=(0, 16))
        ttk.Label(summary, text="Đỏ:").pack(side="left", padx=(4, 2))
        ttk.Label(summary, textvariable=self.red_var, width=6).pack(side="left", padx=(0, 16))
        ttk.Label(summary, textvariable=self.status_var).pack(side="left", padx=8)

        log_frame = ttk.LabelFrame(main, text="Nhật ký trạng thái", padding=6)
        log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_frame, height=10, state="disabled", wrap="word")
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _schedule_poll(self) -> None:
        if self._destroyed:
            return
        self._after_id = self._root.after(self._poll_interval_ms, self._poll_queue)

    def _poll_queue(self) -> None:
        self._after_id = None
        if self._destroyed:
            return
        for event in self._controller.poll_events():
            if isinstance(event, UiProgressEvent):
                self.status_var.set(event.message_vi)
                self._append_log(event.message_vi)
            elif isinstance(event, UiResultEvent):
                self._apply_result(event.result)
        self._schedule_poll()

    def _on_destroy(self, event: tk.Event[tk.Misc]) -> None:
        if event.widget is not self._root:
            return
        self._destroyed = True
        if self._after_id is not None:
            with contextlib.suppress(tk.TclError):
                self._root.after_cancel(self._after_id)
            self._after_id = None
        if self._dnd_hook is not None:
            hook = self._dnd_hook
            self._dnd_hook = None
            hook.detach()

    def _append_log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{line}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _active_tab_index(self) -> int:
        try:
            index_fn = cast(Callable[[str], int], self._notebook.index)
            return int(index_fn("current"))
        except (tk.TclError, ValueError):
            return 0

    def _reset_counts(self) -> None:
        self.green_var.set("0")
        self.yellow_var.set("0")
        self.red_var.set("0")

    def _remember_browse_dir(self, path_str: str) -> None:
        resolved = _nearest_existing_dir(path_str)
        if resolved is not None:
            self._last_browse_dir = resolved

    def _tab_path_vars(self, tab_idx: int) -> tuple[tk.StringVar, ...]:
        if tab_idx == 1:
            return (
                self.cnb_payroll_var,
                self.cnb_c12_var,
                self.cnb_d02_var,
                self.cnb_batch_var,
                self.cnb_bank_var,
                self.out_var,
            )
        if tab_idx == 2:
            return (self.xml_var, self.export_bank_json_var, self.export_out_var)
        return (self.xml_var, self.excel_var, self.bank_var, self.out_var)

    def _resolve_initial_dir(self, current_var: tk.StringVar | None = None) -> str | None:
        if self._last_browse_dir is not None and self._last_browse_dir.is_dir():
            return os.path.normpath(str(self._last_browse_dir))
        if current_var is not None:
            nearest = _nearest_existing_dir(current_var.get())
            if nearest is not None:
                return os.path.normpath(str(nearest))
        for var in self._tab_path_vars(self._active_tab_index()):
            nearest = _nearest_existing_dir(var.get())
            if nearest is not None:
                return os.path.normpath(str(nearest))
        return None

    def _maybe_suggest_cnb_out(self, anchor_path: str | Path) -> None:
        if not self.out_var.get().strip():
            self.out_var.set(suggest_output_dir(anchor_path, kind="cnb"))

    def _maybe_suggest_export_out(self, anchor_path: str | Path) -> None:
        if not self.export_out_var.get().strip():
            self.export_out_var.set(suggest_output_dir(anchor_path, kind="export"))

    def apply_dropped_paths(self, paths: Sequence[str | Path]) -> None:
        """Classify dropped/CLI paths for the active tab and populate matching input fields."""
        active_tab = self._active_tab_index()
        classified = classify_dropped_paths(
            paths,
            active_tab=active_tab,
            cnb_payroll_filled=bool(self.cnb_payroll_var.get().strip()),
        )
        if active_tab == 1:
            self._apply_cnb_drop(paths, classified)
            return
        if active_tab == 2:
            self._apply_export_drop(classified)
            return

        first_accepted: str | None = None
        if classified.xml_paths:
            xml_norm = _norm_path_str(classified.xml_paths[0])
            self.xml_var.set(xml_norm)
            first_accepted = first_accepted or xml_norm
            self._append_log(f"Đã nhận nguồn XML: {Path(xml_norm).name}")
        if classified.excel_paths:
            excel_norm = _norm_path_str(classified.excel_paths[0])
            self.excel_var.set(excel_norm)
            first_accepted = first_accepted or excel_norm
            self._append_log(f"Đã nhận file Excel/CSV: {Path(excel_norm).name}")
        elif classified.review_report_paths:
            rev_norm = _norm_path_str(classified.review_report_paths[0])
            self.excel_var.set(rev_norm)
            first_accepted = first_accepted or rev_norm
            self._append_log(f"Đã nhận file báo cáo duyệt: {Path(rev_norm).name}")
        if classified.bank_paths:
            bank_norm = _norm_path_str(classified.bank_paths[0])
            self.bank_var.set(bank_norm)
            first_accepted = first_accepted or bank_norm
            self._append_log(f"Đã nhận file sao kê NH: {Path(bank_norm).name}")
        if first_accepted:
            self._remember_browse_dir(first_accepted)
        if classified.ignored_paths:
            self._append_log(f"Bỏ qua {len(classified.ignored_paths)} đường dẫn không hợp lệ.")

    def _apply_cnb_drop(self, raw_paths: Sequence[str | Path], classified: object) -> None:
        from vn_invoice_mcp.ui.controller import ClassifiedPaths

        assert isinstance(classified, ClassifiedPaths)
        assigned_anchor: str | None = None
        if classified.cnb_payroll_paths:
            p_norm = _norm_path_str(classified.cnb_payroll_paths[0])
            self.cnb_payroll_var.set(p_norm)
            assigned_anchor = assigned_anchor or p_norm
            suffix = " (mặc định)" if classified.cnb_payroll_fallback else ""
            self._append_log(f"Đã nhận Bảng lương{suffix}: {Path(p_norm).name}")
        if classified.cnb_c12_paths:
            c12_norm = _norm_path_str(classified.cnb_c12_paths[0])
            self.cnb_c12_var.set(c12_norm)
            assigned_anchor = assigned_anchor or c12_norm
            self._append_log(f"Đã nhận C12-TS: {Path(c12_norm).name}")
        if classified.cnb_d02_paths:
            d02_norm = _norm_path_str(classified.cnb_d02_paths[0])
            self.cnb_d02_var.set(d02_norm)
            assigned_anchor = assigned_anchor or d02_norm
            self._append_log(f"Đã nhận D02-LT: {Path(d02_norm).name}")
        if classified.cnb_batch_paths:
            b_norm = _norm_path_str(classified.cnb_batch_paths[0])
            self.cnb_batch_var.set(b_norm)
            assigned_anchor = assigned_anchor or b_norm
            self._append_log(f"Đã nhận Chi lương lô: {Path(b_norm).name}")
        if classified.cnb_bank_paths:
            bk_norm = _norm_path_str(classified.cnb_bank_paths[0])
            self.cnb_bank_var.set(bk_norm)
            assigned_anchor = assigned_anchor or bk_norm
            self._append_log(f"Đã nhận Sao kê NH (C&B): {Path(bk_norm).name}")

        if assigned_anchor:
            self._remember_browse_dir(assigned_anchor)
            dir_anchor = next(
                (
                    _norm_path_str(raw)
                    for raw in raw_paths
                    if str(raw).strip() and Path(str(raw).strip().strip('"').strip("'")).is_dir()
                ),
                None,
            )
            self._maybe_suggest_cnb_out(dir_anchor or assigned_anchor)

        for un_path in classified.cnb_unclassified_paths:
            self._append_log(
                f"Cảnh báo: không tự phân loại được file '{Path(un_path).name}' "
                "(không ghi đè C12/D02)."
            )
        if classified.ignored_paths:
            self._append_log(f"Bỏ qua {len(classified.ignored_paths)} đường dẫn không hợp lệ.")

    def _apply_export_drop(self, classified: object) -> None:
        from vn_invoice_mcp.ui.controller import ClassifiedPaths

        assert isinstance(classified, ClassifiedPaths)
        first_accepted: str | None = None
        if classified.xml_paths:
            xml_norm = _norm_path_str(classified.xml_paths[0])
            self.xml_var.set(xml_norm)
            first_accepted = first_accepted or xml_norm
            self._append_log(f"Đã nhận nguồn XML xuất kế toán: {Path(xml_norm).name}")
            self._maybe_suggest_export_out(xml_norm)
        if classified.export_bank_json_paths:
            j_norm = _norm_path_str(classified.export_bank_json_paths[0])
            self.export_bank_json_var.set(j_norm)
            first_accepted = first_accepted or j_norm
            self._append_log(f"Đã nhận JSON 3-Way: {Path(j_norm).name}")
        if first_accepted:
            self._remember_browse_dir(first_accepted)
        if classified.ignored_paths:
            self._append_log(f"Bỏ qua {len(classified.ignored_paths)} đường dẫn không hợp lệ.")

    def browse_xml(self) -> None:
        """Select XML directory via injectable dialog provider."""
        chosen = self._dialogs.ask_directory(
            "Chọn thư mục chứa hóa đơn XML",
            initialdir=self._resolve_initial_dir(self.xml_var),
        )
        if chosen:
            normed = _norm_path_str(chosen)
            self.xml_var.set(normed)
            self._remember_browse_dir(normed)
            if self._active_tab_index() == 2:
                self._maybe_suggest_export_out(normed)

    def browse_excel(self) -> None:
        """Select Excel/CSV file via injectable dialog provider."""
        chosen = self._dialogs.ask_open_file(
            "Chọn file bảng kê Excel/CSV hoặc báo cáo duyệt",
            [("Bảng tính", "*.xlsx *.xlsm *.xls *.csv"), ("Tất cả file", "*.*")],
            initialdir=self._resolve_initial_dir(self.excel_var),
        )
        if chosen:
            normed = _norm_path_str(chosen)
            self.excel_var.set(normed)
            self._remember_browse_dir(normed)

    def browse_bank(self) -> None:
        """Select bank statement file via injectable dialog provider."""
        chosen = self._dialogs.ask_open_file(
            "Chọn file sao kê ngân hàng (.xlsx/.csv/HTML-.xls)",
            [("Sao kê ngân hàng", "*.xlsx *.csv *.xls"), ("Tất cả file", "*.*")],
            initialdir=self._resolve_initial_dir(self.bank_var),
        )
        if chosen:
            normed = _norm_path_str(chosen)
            self.bank_var.set(normed)
            self._remember_browse_dir(normed)

    def browse_out_dir(self) -> None:
        """Select output report directory via injectable dialog provider."""
        chosen = self._dialogs.ask_directory(
            "Chọn thư mục xuất báo cáo",
            initialdir=self._resolve_initial_dir(self.out_var),
        )
        if chosen:
            normed = _norm_path_str(chosen)
            self.out_var.set(normed)
            self._remember_browse_dir(normed)

    def _browse_sheet_into(
        self, title: str, var: tk.StringVar, *, suggest_cnb_out: bool = False
    ) -> None:
        chosen = self._dialogs.ask_open_file(
            title,
            [("Bảng tính", "*.xlsx *.xlsm *.xls *.csv"), ("Tất cả file", "*.*")],
            initialdir=self._resolve_initial_dir(var),
        )
        if chosen:
            normed = _norm_path_str(chosen)
            var.set(normed)
            self._remember_browse_dir(normed)
            if suggest_cnb_out:
                self._maybe_suggest_cnb_out(normed)

    def browse_cnb_payroll(self) -> None:
        """Select C&B payroll sheet."""
        self._browse_sheet_into("Chọn file bảng lương", self.cnb_payroll_var, suggest_cnb_out=True)

    def browse_cnb_c12(self) -> None:
        """Select C12-TS summary sheet."""
        self._browse_sheet_into("Chọn file C12-TS", self.cnb_c12_var, suggest_cnb_out=True)

    def browse_cnb_d02(self) -> None:
        """Select D02-LT roster sheet."""
        self._browse_sheet_into("Chọn file D02-LT", self.cnb_d02_var, suggest_cnb_out=True)

    def browse_cnb_batch(self) -> None:
        """Select batch payroll transfer instruction."""
        self._browse_sheet_into("Chọn file chi lương lô", self.cnb_batch_var, suggest_cnb_out=True)

    def browse_cnb_bank(self) -> None:
        """Select bank statement for C&B reconciliation."""
        self._browse_sheet_into(
            "Chọn file sao kê ngân hàng", self.cnb_bank_var, suggest_cnb_out=True
        )

    def browse_export_bank_json(self) -> None:
        """Select optional recon-3way JSON for input VAT schedule export."""
        chosen = self._dialogs.ask_open_file(
            "Chọn file JSON kết quả recon-3way",
            [("JSON", "*.json"), ("Tất cả file", "*.*")],
            initialdir=self._resolve_initial_dir(self.export_bank_json_var),
        )
        if chosen:
            normed = _norm_path_str(chosen)
            self.export_bank_json_var.set(normed)
            self._remember_browse_dir(normed)

    def browse_export_out(self) -> None:
        """Select output directory for accounting exporter."""
        chosen = self._dialogs.ask_directory(
            "Chọn thư mục xuất file Excel kế toán",
            initialdir=self._resolve_initial_dir(self.export_out_var),
        )
        if chosen:
            normed = _norm_path_str(chosen)
            self.export_out_var.set(normed)
            self._remember_browse_dir(normed)

    def clear_tab_invoice(self) -> None:
        """Clear Tab 1 input paths and reset summary counters."""
        self.xml_var.set("")
        self.excel_var.set("")
        self.bank_var.set("")
        self.out_var.set("")
        self._reset_counts()
        self.status_var.set("Đã xóa ô nhập liệu (Hóa đơn & Công nợ).")
        self._append_log("Đã xóa ô nhập liệu (Hóa đơn & Công nợ).")

    def clear_tab_cnb(self) -> None:
        """Clear Tab 2 C&B input paths and reset summary counters."""
        self.cnb_payroll_var.set("")
        self.cnb_c12_var.set("")
        self.cnb_d02_var.set("")
        self.cnb_batch_var.set("")
        self.cnb_bank_var.set("")
        self.out_var.set("")
        self._reset_counts()
        self.status_var.set("Đã xóa ô nhập liệu (C&B / BHXH).")
        self._append_log("Đã xóa ô nhập liệu (C&B / BHXH).")

    def clear_tab_export(self) -> None:
        """Clear Tab 3 accounting exporter input paths and reset summary counters."""
        self.xml_var.set("")
        self.export_bank_json_var.set("")
        self.export_out_var.set("")
        self._reset_counts()
        self.status_var.set("Đã xóa ô nhập liệu (Xuất Kế toán).")
        self._append_log("Đã xóa ô nhập liệu (Xuất Kế toán).")

    def _submit_request(self, request: JobRequest) -> None:
        if not self._controller.submit(request):
            self._dialogs.show_error(
                "Đang bận",
                "Đang có tác vụ khác chạy nền. Vui lòng chờ hoàn tất.",
            )
            return
        self.status_var.set(f"Đang chạy '{request.action.value}'...")

    def run_audit(self) -> None:
        """Submit an audit job for the configured XML source."""
        xml_text = self.xml_var.get().strip()
        if not xml_text:
            self._dialogs.show_error("Thiếu dữ liệu", "Vui lòng chọn thư mục hoặc file XML.")
            return
        out_text = self.out_var.get().strip() or None
        self._submit_request(
            JobRequest(
                action=JobAction.AUDIT,
                xml_paths=(xml_text,),
                out_dir=out_text,
                fail_on="never",
            )
        )

    def run_recon(self) -> None:
        """Submit a reconciliation job for XML + Excel/CSV sources."""
        xml_text = self.xml_var.get().strip()
        excel_text = self.excel_var.get().strip()
        if not xml_text or not excel_text:
            self._dialogs.show_error(
                "Thiếu dữ liệu",
                "Vui lòng chọn cả nguồn XML và file Excel/CSV để đối soát.",
            )
            return
        out_text = self.out_var.get().strip() or None
        self._submit_request(
            JobRequest(
                action=JobAction.RECON,
                xml_paths=(xml_text,),
                excel_path=excel_text,
                profile_name=self.profile_var.get().strip() or "auto",
                out_dir=out_text,
                review_sheet=bool(self.review_sheet_var.get()),
            )
        )

    def run_recon_3way(self) -> None:
        """Submit a 3-way reconciliation job for XML + ledger + bank statement."""
        xml_text = self.xml_var.get().strip()
        excel_text = self.excel_var.get().strip()
        bank_text = self.bank_var.get().strip()
        if not xml_text or not excel_text or not bank_text:
            self._dialogs.show_error(
                "Thiếu dữ liệu",
                "Vui lòng chọn đủ XML, sổ công nợ và sao kê ngân hàng.",
            )
            return
        out_text = self.out_var.get().strip() or None
        self._submit_request(
            JobRequest(
                action=JobAction.RECON_3WAY,
                xml_paths=(xml_text,),
                excel_path=excel_text,
                bank_path=bank_text,
                profile_name=self.profile_var.get().strip() or "auto",
                bank_profile=self.bank_profile_var.get().strip() or "auto",
                flow_mode=self.flow_mode_var.get().strip() or "payable",
                out_dir=out_text,
            )
        )

    def run_apply_review(self) -> None:
        """Submit an apply-review job for an edited `recon_report.xlsx`."""
        report_text = self.excel_var.get().strip()
        out_text = self.out_var.get().strip()
        if not report_text or not out_text:
            self._dialogs.show_error(
                "Thiếu dữ liệu",
                "Vui lòng chọn file recon_report.xlsx và thư mục xuất kết quả.",
            )
            return
        self._submit_request(
            JobRequest(
                action=JobAction.APPLY_REVIEW,
                report_xlsx=report_text,
                out_dir=out_text,
            )
        )

    def run_shadow(self) -> None:
        """Submit a synthetic shadow recon-pair generation job."""
        out_text = self.out_var.get().strip()
        if not out_text:
            self._dialogs.show_error(
                "Thiếu dữ liệu",
                "Vui lòng chọn thư mục xuất dữ liệu giả (Shadow).",
            )
            return
        self._submit_request(
            JobRequest(
                action=JobAction.SHADOW,
                out_dir=out_text,
                shadow_rows=12,
                shadow_seed=42,
            )
        )

    def run_shadow_cnb(self) -> None:
        """Pick a target folder and submit a background synthetic 5-file C&B generation job."""
        chosen = self._dialogs.ask_directory(
            "Chọn thư mục sinh dữ liệu mẫu C&B",
            initialdir=self._resolve_initial_dir(self.out_var),
        )
        if not chosen:
            return
        normed = _norm_path_str(chosen)
        self._remember_browse_dir(normed)
        period_text = self.cnb_period_var.get().strip() or "2026-08"
        region_raw = self.cnb_region_var.get().strip() or "1"
        region_val = int(region_raw) if region_raw in {"1", "2", "3", "4"} else 1
        self._submit_request(
            JobRequest(
                action=JobAction.SHADOW_CNB,
                out_dir=normed,
                period=period_text,
                region=region_val,
                shadow_seed=42,
            )
        )

    def run_recon_cnb(self) -> None:
        """Submit a 2-tier C&B / BHXH reconciliation job."""
        payroll_text = self.cnb_payroll_var.get().strip()
        period_text = self.cnb_period_var.get().strip()
        if not payroll_text or not period_text:
            self._dialogs.show_error(
                "Thiếu dữ liệu",
                "Vui lòng chọn file bảng lương và nhập kỳ lương YYYY-MM.",
            )
            return
        region_raw = self.cnb_region_var.get().strip() or "1"
        region_val = int(region_raw) if region_raw in {"1", "2", "3", "4"} else 1
        self._submit_request(
            JobRequest(
                action=JobAction.RECON_CNB,
                payroll_path=payroll_text,
                period=period_text,
                c12_path=self.cnb_c12_var.get().strip() or None,
                d02_path=self.cnb_d02_var.get().strip() or None,
                batch_payroll_path=self.cnb_batch_var.get().strip() or None,
                bank_path=self.cnb_bank_var.get().strip() or None,
                region=region_val,
                out_dir=self.out_var.get().strip() or None,
            )
        )

    def run_export_accounting(self) -> None:
        """Submit an accounting exporter job (MISA / Fast / VAT schedule)."""
        xml_text = self.xml_var.get().strip()
        if not xml_text:
            self._dialogs.show_error(
                "Thiếu dữ liệu",
                "Vui lòng chọn thư mục hoặc file XML đầu vào.",
            )
            return
        out_text = self.export_out_var.get().strip() or self.out_var.get().strip() or None
        self._submit_request(
            JobRequest(
                action=JobAction.EXPORT_ACCOUNTING,
                xml_paths=(xml_text,),
                export_target=self.export_target_var.get().strip() or "misa",
                granularity=self.export_granularity_var.get().strip() or "line",
                non_cash_threshold_vnd=self.export_threshold_var.get().strip() or "5000000",
                bank_recon_json=self.export_bank_json_var.get().strip() or None,
                out_path=out_text,
            )
        )

    def _apply_result(self, result: JobResult) -> None:
        self.status_var.set(result.message_vi)
        self._append_log(result.message_vi)
        if result.action in {JobAction.EXPORT_ACCOUNTING.value, JobAction.SHADOW_CNB.value}:
            self._reset_counts()
        else:
            if "green_count" in result.summary:
                self.green_var.set(str(result.summary["green_count"]))
            if "yellow_count" in result.summary:
                self.yellow_var.set(str(result.summary["yellow_count"]))
            if "red_count" in result.summary:
                self.red_var.set(str(result.summary["red_count"]))

        if result.ok and result.action == JobAction.SHADOW_CNB.value:
            self._apply_shadow_cnb_result(result)
            return

        if result.output_paths:
            self._last_report_path = _norm_path_str(result.output_paths[0])
            for out_p in result.output_paths:
                if out_p.lower().endswith(".xlsx"):
                    self._append_log(f"Đã lưu báo cáo: {_norm_path_str(out_p)}")
                    break
        if not result.ok:
            self._dialogs.show_error("Lỗi tác vụ", result.message_vi)
            return
        if result.action == JobAction.RECON.value and self._last_report_path:
            self._open_path_safely(self._last_report_path)

    def _apply_shadow_cnb_result(self, result: JobResult) -> None:
        summary = result.summary
        mapping = (
            ("payroll_path", self.cnb_payroll_var),
            ("c12_path", self.cnb_c12_var),
            ("d02_path", self.cnb_d02_var),
            ("batch_payroll_path", self.cnb_batch_var),
            ("bank_statement_path", self.cnb_bank_var),
        )
        for key, var in mapping:
            raw_val = summary.get(key)
            if isinstance(raw_val, str) and raw_val.strip():
                var.set(_norm_path_str(raw_val))
        period_val = summary.get("period")
        if isinstance(period_val, str) and period_val.strip():
            self.cnb_period_var.set(period_val.strip())
        suggested_out = summary.get("suggested_out_dir")
        if isinstance(suggested_out, str) and suggested_out.strip():
            self.out_var.set(_norm_path_str(suggested_out))
        payroll_raw = summary.get("payroll_path")
        if isinstance(payroll_raw, str) and payroll_raw.strip():
            self._remember_browse_dir(payroll_raw)

    def _open_path_safely(self, target: str) -> None:
        try:
            self._file_opener.open_file(target)
        except (JobProtocolError, OSError) as exc:
            self._dialogs.show_error("Không mở được báo cáo", str(exc))

    def open_last_report(self) -> None:
        """Open the most recent generated report via `SafeFileOpener`."""
        if not self._last_report_path:
            self._dialogs.show_info("Chưa có báo cáo", "Chưa có file báo cáo nào để mở.")
            return
        self._open_path_safely(self._last_report_path)


def launch_desktop_app(
    initial_paths: Sequence[str] = (),
    *,
    root: tk.Tk | None = None,
    controller: UiController | None = None,
    file_opener: SafeFileOpener | None = None,
    dialogs: DialogProvider | None = None,
    dnd_hook_factory: DndHookFactory | None = None,
) -> int:
    """Create the Tk root (if omitted), mount `VnInvoiceTkApp`, and run `mainloop()`."""
    tk_root = root if root is not None else tk.Tk()
    VnInvoiceTkApp(
        tk_root,
        initial_paths=initial_paths,
        controller=controller,
        file_opener=file_opener,
        dialogs=dialogs,
        dnd_hook_factory=dnd_hook_factory,
    )
    tk_root.mainloop()
    return EXIT_OK


__all__ = [
    "DialogProvider",
    "DndHookFactory",
    "DndHookProtocol",
    "TkDialogProvider",
    "VnInvoiceTkApp",
    "launch_desktop_app",
]
