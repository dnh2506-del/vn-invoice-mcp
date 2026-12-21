# vn-invoice-mcp

> Bộ công cụ đọc hóa đơn điện tử Việt Nam (XML), kiểm toán toán học chuẩn `Decimal`, đối soát mờ 3 tầng (XML ↔ Excel / Excel ↔ Excel), sinh dữ liệu giả bảo toàn quyền riêng tư (Shadow), chạy qua CLI (`vninv`) và MCP Server cục bộ.

**100% chạy cục bộ · Lõi tính toán xác định (0 token AI) · Bảo vệ bằng `Decimal`**

---

## Tính năng theo lộ trình (v1.1 Spec)
1. **Parser & Math Auditor (`einvoice/`, `audit/`):** Đọc XML nhiều nhà cung cấp (version-agnostic: TT 78/2021, TT 32/2025, TT 91/2026, QĐ 1233/QĐ-CT `2.1.0`/`2.1.1`, XMLDSig/XAdES), kiểm tra 20 quy tắc toán học và tuân thủ `A001`–`A020`, đọc số tiền bằng chữ tiếng Việt.
2. **3-Tier Fuzzy Reconciler (`recon/`):** Ánh xạ cột Excel/CSV qua YAML profile linh hoạt, chuẩn hóa tiếng Việt (bao gồm `đ`/`Đ` và dạng pháp lý), đối soát 2 cấp (dòng & nhóm hóa đơn), phân loại **Xanh / Vàng / Đỏ**, giải thích chênh lệch (`explain_diff`), xuất báo cáo Excel công thức sống + `--review-sheet`.
3. **Privacy Shadow Generator (`shadow/`):** Tách 2 bước (`profile` chỉ giữ thống kê -> `generate` dữ liệu giả cho XML/Excel/SQL), kiểm tra độ trung thực thống kê (`verify fidelity`) và chống rò rỉ dữ liệu thật (`verify leak`).
4. **CLI & Local MCP Server (`cli/`, `mcp_server/`):** Giao diện `vninv` cho kế toán/vận hành và MCP server qua `stdio` có sandbox đường dẫn, che dữ liệu (`strict` mặc định), chế độ `--shadow-only` và chống prompt injection.

---

## Cài đặt môi trường phát triển (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\vninv.exe --version
```

Chạy kiểm tra chất lượng:

```powershell
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe --strict src
.\.venv\Scripts\pytest.exe
```

## Sử dụng CLI `vninv` (M8–M9)

Các lệnh hiện có:

```powershell
# Kiểm tra phiên bản và môi trường offline
.\.venv\Scripts\vninv.exe --version
.\.venv\Scripts\vninv.exe doctor

# Khởi tạo tolerance.yaml, recon_config.yaml, .gitignore an toàn và pre-commit.sample
.\.venv\Scripts\vninv.exe init .

# Đọc & trích xuất hóa đơn XML/ZIP (xuất xlsx,json,md,csv; bỏ trống --out chỉ xem tóm tắt)
.\.venv\Scripts\vninv.exe parse .\xml_hoa_don --out .\ket_qua_parse --format xlsx,json,md,csv

# Kiểm toán toán học & tuân thủ A001-A020
.\.venv\Scripts\vninv.exe audit .\xml_hoa_don --config .\tolerance.yaml --out .\ket_qua_audit --fail-on error

# Kiểm tra bố cục bảng tính Excel/CSV và sinh profile YAML mẫu
.\.venv\Scripts\vninv.exe profile inspect .\bang_chuan.xlsx --write-profile .\profile.yaml

# Đối soát 3 màu (Xanh/Vàng/Đỏ) + tạo sheet duyệt tay kèm recon_state.json
.\.venv\Scripts\vninv.exe recon --a .\xml_hoa_don --b .\bang_chuan.xlsx --out .\ket_qua --review-sheet

# Áp dụng quyết định duyệt tay từ sheet Vàng sau khi sửa dropdown và Save
.\.venv\Scripts\vninv.exe recon apply-review .\ket_qua\recon_report.xlsx --out .\ket_qua_sau_duyet

# Sinh và kiểm định dữ liệu shadow bảo toàn quyền riêng tư (2 pha tách biệt)
.\.venv\Scripts\vninv.exe shadow profile .\du_lieu_that --out .\profile.json --k 5 --dp-epsilon 1.0
.\.venv\Scripts\vninv.exe shadow generate recon-pair --profile .\profile.json --rows 60 --seed 42 --out .\shadow_out
.\.venv\Scripts\vninv.exe shadow verify fidelity .\profile.json .\shadow_out
.\.venv\Scripts\vninv.exe shadow verify leak .\shadow_out --real .\du_lieu_that --profile .\profile.json
# Chạy MCP Server cục bộ qua stdio (khuyến nghị truyền --roots tường minh)
.\.venv\Scripts\vninv.exe mcp --roots .\shadow_out --shadow-only --redact strict --read-only
```

Hướng dẫn cấu hình JSON MCP cho Claude Desktop, Cursor và Antigravity trên Windows 11 xem tại [docs/MCP_SETUP.md](docs/MCP_SETUP.md).

Cờ chung: `--lang vi|en` (mặc định `vi`, chỉ đổi thông điệp console và trường `message` của JSON; tiêu đề file báo cáo giữ tiếng Việt), `--json` (stdout chỉ in JSON hợp lệ), `--overwrite` (ghi đè đúng tên file kết quả; nếu bỏ qua khi đã có file thì tự tạo thư mục con timestamp `YYYYMMDD_HHMMSS`), `--verbose-unsafe` (in cảnh báo đỏ ra `stderr` khi hiển thị đường dẫn đầy đủ).

Mã thoát: `0` thành công; `1` phát hiện finding/rò rỉ/lỗi vượt ngưỡng; `2` sai tham số; `3` lỗi đầu vào / `PermissionError` (gợi ý đóng Excel trên Windows) / `state_token` lệch; `4` lỗi nội bộ; `130` hủy bằng `Ctrl+C`.

## Trạng thái dự án
Xem tiến độ chi tiết tại [docs/PROGRESS.md](docs/PROGRESS.md) và các quyết định kỹ thuật tại [docs/DECISIONS.md](docs/DECISIONS.md).
