# vn-invoice-mcp

> Bộ công cụ đọc hóa đơn điện tử Việt Nam (XML/ZIP), kiểm toán toán học chuẩn `Decimal`, đối soát mờ 3 tầng (XML ↔ Excel / Excel ↔ Excel), sinh dữ liệu giả bảo toàn quyền riêng tư (Shadow), chạy qua giao diện Desktop offline (`vninv gui`), Excel Add-in, CLI (`vninv`) và MCP Server cục bộ (`stdio`).

**v0.3.1 · 100% chạy cục bộ · Lõi tính toán xác định (0 token AI) · `Decimal`-only · `1071 passed, 3 skipped` · `95.66%` branch coverage**

<img width="959" height="478" alt="VN Invoice MCP Excel Add-in & Recon Report" src="https://github.com/user-attachments/assets/0d4515c1-34a4-4604-9ec0-569a51e33dbb" />

---

## Tổng quan 6 nhóm năng lực

1. **Parser & Math Auditor (`einvoice/`, `audit/`):** Đọc XML/ZIP an toàn (chống XXE, billion laughs, zip bomb, zip-slip), không phụ thuộc phiên bản (TT 78/2021, TT 32/2025, TT 91/2026, QĐ 1233/QĐ-CT `2.1.0`/`2.1.1`, kiểm tra cấu trúc XMLDSig/XAdES và xác minh mật mã tùy chọn qua `[crypto]`), kiểm tra 20 quy tắc toán học và tuân thủ `A001`–`A020`, đối chiếu số tiền bằng chữ tiếng Việt.
2. **3-Tier Fuzzy Reconciler (`recon/`):** Ánh xạ cột Excel/CSV bằng YAML profile linh hoạt (4 profile mẫu đóng gói sẵn trong package, nạp độc lập `cwd`), chuẩn hóa tiếng Việt (`đ`/`Đ`, dạng pháp lý), đối soát 2 cấp (dòng và nhóm hóa đơn), phân loại **Xanh / Vàng / Đỏ**, giải thích chênh lệch (`explain_diff`), xuất báo cáo Excel công thức sống + `--review-sheet` / `apply-review`.
3. **Bank Statement Engine & 3-Way Matching (`bank/`, `profiles/bank/`):** Đọc sao kê đa định dạng (`.xlsx`, `.csv`, HTML-`.xls`, từ chối rõ ràng BIFF8/OLE2 `.xls` & `.xlsx` có mật khẩu) với 5 profile ngân hàng đóng gói sẵn (`vcb`, `tcb`, `mb`, `acb`, `bidv`, gắn `PENDING_REAL_SAMPLE`), chống HTML bomb/DoS, phân tích diễn giải chuyển khoản tiếng Việt (`memo_parser.py`), đối soát 3 chiều bất biến hoán vị **XML ↔ Sổ công nợ ↔ Sao kê** (1-1, gộp N-1, nhiều đợt 1-N, phát hiện chi trùng, tách riêng **Phí ngân hàng** & **Ngược chiều / Lãi**), xuất đủ 4 định dạng báo cáo (`xlsx`/`csv`/`json`/`md`).
4. **C&B / BHXH 2-Tier Reconciler & Accounting Exporters (`cnb/`, `profiles/cnb/`, `exporters/`):** Đối soát C&B bất biến hoán vị 2 tầng (**Bảng lương ↔ C12-TS / D02-LT ↔ Batch / Sao kê NH**), trần BHXH/BHTN tự động theo kỳ (`2026-01..2026-06`, `2026-07+`, `2027-01+` theo NĐ 293/2025 & NĐ 399/2026; kỳ trước `2026-01` bắt buộc override), 4 profile YAML (`PENDING_REAL_SAMPLE`), xuất mẫu **MISA (AMIS/SME)**, **Fast Accounting** và bảng kê đối chiếu thuế GTGT đầu vào (`vat-schedule`, ngưỡng `5_000_000` VND theo NĐ 181/2025 cộng dồn cùng người bán/ngày chỉ đánh dấu *"Cần kiểm tra"*, không sinh XML HTKK giả).
5. **Privacy Shadow Generator (`shadow/`):** Tách 2 pha (`profile` chỉ lưu thống kê với k-anonymity và Laplace DP tùy chọn -> `generate` dữ liệu giả XML/Excel/SQL/sao kê ngân hàng/`three-way`/`cnb`), kiểm định độ trung thực (`verify fidelity`) và chống rò rỉ dữ liệu thật (`verify leak`, gồm cả canary STK ngân hàng & mã số BHXH/CCCD).
6. **CLI, Offline Desktop GUI, Excel Add-in & Local MCP Server (`cli/`, `ui/`, `addin/`, `mcp_server/`):** Giao diện `vninv` cho kế toán/HCNS (gồm `recon-3way`, `recon-cnb`, `export-accounting`), giao diện Desktop offline 3 tab (`vninv gui`, stdlib Tkinter + kéo-thả Win32 thông minh theo từng tab, nhớ thư mục `Browse...` chung, nút `Sinh mẫu C&B` / `Mở báo cáo` / `Xóa ô` trên cả 3 tab, hỗ trợ `RECON_3WAY`, `RECON_CNB`, `EXPORT_ACCOUNTING`, `SHADOW_CNB`, 0 mở port), shortcut Desktop/SendTo `.lnk` không nháy CMD (`vninv desktop`), Excel Add-in (`addin/VnInvRibbon.bas` ASCII+CRLF + `customUI14.xml` + `vninv excel-addin`), và MCP server cục bộ qua `stdio` (**11 tools**: 6 chỉ đọc + 5 có thể ghi gồm `reconcile_three_way`, `reconcile_cnb_payroll`, `export_accounting_sheet`; 3 resources; 2 prompt templates), sandbox `--roots` fail-closed, mặc định `--redact strict`, `--shadow-only`, `--read-only`, và chống indirect prompt injection.

---

## Cài đặt

Yêu cầu Python `>=3.11` (ma trận CI: `3.11`, `3.12`, `3.13` trên Windows và Linux).

```powershell
# Cài bản chuẩn
python -m pip install vn-invoice-mcp

# Tùy chọn mở rộng (lazy import, không bắt buộc)
python -m pip install "vn-invoice-mcp[crypto]"   # Xác minh mật mã chữ ký số (signxml + cryptography)
python -m pip install "vn-invoice-mcp[sql]"      # Đọc nguồn .duckdb cho shadow profiling
python -m pip install "vn-invoice-mcp[parquet]"  # Đọc nguồn .parquet cho shadow profiling

# Môi trường phát triển cục bộ (Windows PowerShell)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\vninv.exe --version
```

Kiểm tra chất lượng cục bộ:

```powershell
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy --strict src
.\.venv\Scripts\python.exe -m pytest --disable-socket
```

---

## Quickstart CLI & MCP

```powershell
# Kiểm tra môi trường offline và khởi tạo cấu hình mẫu + .gitignore an toàn
vninv doctor
vninv init C:\path\to\workspace

# Đọc & trích xuất hóa đơn XML/ZIP (xuất xlsx,json,md,csv)
vninv parse C:\path\to\invoices --out C:\path\to\out_parse --format xlsx,json,md,csv

# Kiểm toán toán học & tuân thủ A001-A020
vninv audit C:\path\to\invoices --config C:\path\to\workspace\tolerance.yaml --out C:\path\to\out_audit --fail-on error

# Khảo sát bố cục Excel/CSV và sinh profile YAML mẫu
vninv profile inspect C:\path\to\bang_chuan.xlsx --write-profile C:\path\to\profile.yaml

# Đối soát 3 màu (Xanh/Vàng/Đỏ) kèm sheet duyệt tay & recon_state.json
vninv recon --a C:\path\to\invoices --b C:\path\to\bang_chuan.xlsx --out C:\path\to\out_recon --review-sheet
vninv recon apply-review C:\path\to\out_recon\recon_report.xlsx --out C:\path\to\out_final

# Đối soát 3 chiều (XML <-> Sổ công nợ <-> Sao kê ngân hàng)
vninv recon-3way --xml-dir C:\path\to\invoices --ledger C:\path\to\bang_chuan.xlsx --bank C:\path\to\sao_ke_vcb.xlsx --bank-profile auto --flow-mode payable --early-pay-days 3 --payment-lag-days 45 --fee-tol 11000 --out-dir C:\path\to\out_3way --formats xlsx,json,md,csv

# Đối soát C&B / BHXH 2 tầng (Bảng lương <-> C12-TS / D02-LT <-> Batch / Sao kê NH)
vninv recon-cnb --payroll C:\path\to\payroll.xlsx --c12 C:\path\to\c12_ts.xlsx --d02 C:\path\to\d02_lt.xlsx --bank C:\path\to\payroll_bank.csv --batch-payroll C:\path\to\batch_payroll.xlsx --period 2026-08 --region 1 --out-dir C:\path\to\out_cnb --formats xlsx,csv,json,md

# Kết xuất hóa đơn sang mẫu MISA / Fast / Bảng kê GTGT đầu vào
vninv export-accounting --xml-dir C:\path\to\invoices --target misa --granularity line --out C:\path\to\misa_import.xlsx
vninv export-accounting --xml-dir C:\path\to\invoices --target fast --granularity invoice --out C:\path\to\fast_import.xlsx
vninv export-accounting --xml-dir C:\path\to\invoices --target vat-schedule --non-cash-threshold-vnd 5000000 --bank-recon-json C:\path\to\three_way_report.json --out C:\path\to\vat_schedule.xlsx

# Sinh & kiểm định dữ liệu shadow bảo toàn quyền riêng tư
vninv shadow profile C:\path\to\real_data --out C:\path\to\profile.json --k 5 --dp-epsilon 1.0
vninv shadow generate recon-pair --profile C:\path\to\profile.json --rows 60 --seed 42 --out C:\path\to\shadow_out
vninv shadow generate bank --bank vcb --bank-format xlsx --rows 12 --seed 42 --out C:\path\to\shadow_bank
vninv shadow generate three-way --bank vcb --bank-format xlsx --rows 12 --seed 42 --out C:\path\to\shadow_3way
vninv shadow generate cnb --period 2026-08 --seed 42 --out C:\path\to\shadow_cnb
vninv shadow verify fidelity C:\path\to\profile.json C:\path\to\shadow_out
vninv shadow verify leak C:\path\to\shadow_out --real C:\path\to\real_data --profile C:\path\to\profile.json

# Giao diện Desktop offline (Tkinter, 0 mở port), shortcut .lnk & Excel Add-in
vninv gui
vninv desktop install
vninv excel-addin export-source --out-dir C:\path\to\addin_export

# Chạy MCP Server cục bộ qua stdio (khuyến nghị truyền --roots tường minh)
vninv mcp --roots C:\path\to\shadow_out --shadow-only --redact strict --read-only
```

- Hướng dẫn Desktop/SendTo `.lnk`, cài Excel Add-in `.xlam` (SHA-256 + gỡ MotW) và import QAT 1 file `.bas`: [docs/EXCEL_ADDIN.md](docs/EXCEL_ADDIN.md)
- Hướng dẫn cấu hình JSON MCP cho Claude Desktop, Cursor và Antigravity: [docs/MCP_SETUP.md](docs/MCP_SETUP.md)
- Mô hình quyền riêng tư, giới hạn DP/SHA-256 và quy trình phát hành dữ liệu giả: [docs/PRIVACY_MODEL.md](docs/PRIVACY_MODEL.md)
- Chính sách bảo mật: [SECURITY.md](SECURITY.md)

Cờ chung: `--lang vi|en` (mặc định `vi`), `--json` (stdout chỉ in JSON hợp lệ), `--overwrite` (ghi đè đúng tên file kết quả thay vì tạo thư mục con timestamp), `--verbose-unsafe` (in cảnh báo khi hiển thị đường dẫn đầy đủ).

Mã thoát: `0` thành công; `1` có finding/rò rỉ vượt ngưỡng; `2` sai tham số; `3` lỗi đầu vào / `PermissionError` (gợi ý đóng Excel) / lệch `state_token`; `4` lỗi nội bộ; `130` hủy bằng `Ctrl+C`.

---

## Dữ liệu mẫu & giới hạn đã biết

- Toàn bộ MST và CCCD trong fixture/demo của repository đều là **dữ liệu synthetic**: MST doanh nghiệp dùng đầu `99...` (hợp checksum mod-11) và CCCD cá nhân synthetic dùng đầu `990...`. Repository **không** chứa hóa đơn thật.
- Các mục gắn nhãn `[VERIFY]` (mẫu nhà cung cấp hóa đơn, 5 profile ngân hàng `profiles/bank/*.yaml`, 4 profile C&B `profiles/cnb/*.yaml`, mẫu import MISA/Fast) hiện đang ở trạng thái `PENDING_REAL_SAMPLE`. Người dùng cần xác nhận lại các mức trần BHXH/BHTN và quy định khấu trừ thuế hiện hành theo văn bản pháp lý mới nhất khi sử dụng trên số liệu thật.
- Các gói tùy chọn `[crypto]`, `[sql]`, `[parquet]` không bắt buộc khi chạy `vninv doctor`; nếu thiếu sẽ chỉ báo trạng thái `INFO`.

---

## Roadmap (Hậu `v0.3.1`)

Các hạng mục sau **không** thuộc phạm vi `v0.3.1` (M0–M12B + UX/Excel polish):
- `sql-shadow-mcp`
- `ZeroQuota-Judge`

---

## Trạng thái dự án

Xem tiến độ chi tiết tại [docs/PROGRESS.md](docs/PROGRESS.md), lịch sử quyết định kỹ thuật tại [docs/DECISIONS.md](docs/DECISIONS.md), và lịch sử phát hành tại [CHANGELOG.md](CHANGELOG.md).
