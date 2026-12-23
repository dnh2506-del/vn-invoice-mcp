# Thiết lập MCP Server cục bộ (`vninv mcp`)

`vn-invoice-mcp` cung cấp MCP Server chạy **100% cục bộ qua `stdio`**, không mở cổng mạng, không gọi Internet, không ghi cache ra đĩa, và luôn che dữ liệu nhạy cảm mặc định (`--redact strict`).

> Phiên bản **v0.3.1** (`1071 passed, 3 skipped`, `95.66%` branch coverage) — giữ nguyên hợp đồng 11 MCP tools và `field_policy.py` của `v0.3.0`.

---

## 1. Cấu hình JSON sẵn dùng trên Windows 11

> **Khuyến nghị quan trọng:** Luôn truyền `--roots` tường minh tới thư mục dữ liệu riêng (ví dụ `C:\\path\\to\\invoices\\shadow`). Nếu bỏ trống `--roots`, máy chủ mặc định lấy thư mục hiện tại (`cwd`) và sẽ **từ chối fail-closed** nếu `cwd` là gốc ổ đĩa (`C:\\`, `D:\\`), thư mục người dùng (`home`), thư mục hệ thống (`C:\\Windows`, `C:\\Program Files`, ...) hoặc chứa `AppData`, `.ssh`, `.aws`, `.gnupg`, `.config`, `.kube`, `.docker`.

### Claude Desktop (`%APPDATA%\Claude\claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "vn-invoice-mcp": {
      "command": "C:\\path\\to\\vn-invoice-mcp\\.venv\\Scripts\\python.exe",
      "args": [
        "-m",
        "vn_invoice_mcp",
        "mcp",
        "--roots",
        "C:\\path\\to\\invoices\\shadow",
        "--shadow-only",
        "--redact",
        "strict",
        "--read-only"
      ],
      "env": {
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

### Cursor (`.cursor/mcp.json` hoặc Cursor Settings -> MCP)

```json
{
  "mcpServers": {
    "vn-invoice-mcp": {
      "command": "C:\\path\\to\\vn-invoice-mcp\\.venv\\Scripts\\vninv.exe",
      "args": [
        "mcp",
        "--roots",
        "C:\\path\\to\\invoices\\shadow",
        "--shadow-only",
        "--redact",
        "strict"
      ]
    }
  }
}
```

### Antigravity (MCP Configuration JSON)

```json
{
  "mcpServers": {
    "vn-invoice-mcp": {
      "command": "C:\\path\\to\\vn-invoice-mcp\\.venv\\Scripts\\python.exe",
      "args": [
        "-m",
        "vn_invoice_mcp",
        "mcp",
        "--roots",
        "C:\\path\\to\\invoices\\work",
        "--redact",
        "strict",
        "--read-only"
      ]
    }
  }
}
```

> Có thể lặp lại `--roots` nhiều lần (ví dụ `"--roots", "C:\\path\\to\\data-a", "--roots", "C:\\path\\to\\data-b"`).

---

## 2. Giải thích các cờ bảo mật & vận hành

| Cờ CLI | Mặc định | Ý nghĩa |
|--------|----------|---------|
| `--roots <DIR>` | `cwd` (fail-closed) | Giới hạn đọc/ghi trong danh sách thư mục hợp lệ. Chặn `..`, symlink/junction thoát root, đường dẫn UNC/device, NTFS ADS, tên thiết bị Windows (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`). Chỉ cho đọc `.xml`, `.xlsx`, `.xlsm`, `.xls`, `.csv`, `.zip` (và `.yaml`/`.yml` riêng cho `profile_a`/`profile_b`). |
| `--shadow-only` | `false` | Khóa cứng chỉ cho đọc nguồn có `shadow.manifest.json` hợp lệ (`is_synthetic: true`, SHA-256 khớp, kèm xác thực 5 điều kiện nếu có `leak_report.json` và chặn mọi MST/CCCD không đầu `99` trong thẻ/cột định danh). Tự động vô hiệu hóa `generate_shadow_data`. |
| `--redact strict\|partial\|off` | `strict` | `strict`: chỉ trả số tiền tổng hợp, che MST giữa (`2 đầu + 2 cuối`), rút gọn tên, `PERSONID`/`CONTACT`/`ADDRESS`/`FREETEXT` bị bỏ (`DROP`), tên sheet thành `sheet#N`, tiêu đề cột ngoài profile YAML thành `col#N`. `partial`: mở số tiền từng dòng, che một phần tên/sheet/label, giữ 3 số cuối CCCD. `off`: **chỉ** cho phép khi toàn bộ nguồn trong lời gọi đều đạt `shadow.manifest.json` hợp lệ **hoặc** người dùng đặt cờ `--i-understand-data-leaves-machine`. |
| `--read-only` | `false` | Chặn mọi thao tác ghi đĩa (`generate_shadow_data` và các tool `reconcile_*` / `export_accounting_sheet` khi truyền `out_dir`/`out`). Chạy không truyền `out_dir`/`out` vẫn hoạt động bình thường trong bộ nhớ. |
| `--i-understand-data-leaves-machine` | `false` | Xác nhận tường minh khi dùng `--redact off` trên dữ liệu thật (dữ liệu trả về MCP client có thể đi lên mô hình AI đám mây). |
| `--max-response-bytes <INT>` | `200000` | Trần byte UTF-8 tối đa trên toàn bộ wire response (`content` + `structuredContent`). Vượt trần sẽ tự phân trang/rút gọn JSON hợp lệ kèm `truncated: true`. |
| `--tool-timeout <INT>` | `60` | Giới hạn thời gian hợp tác (giây) cho mỗi lời gọi tool; vượt hạn trả `E_TIMEOUT` và không commit vào `run_store`. |

### Kiến trúc an toàn nổi bật
- **Offline tuyệt đối:** 0 gọi mạng, 0 shell execution, 0 telemetry.
- **RAM-only `run_id`:** Trạng thái các lần chạy lưu hoàn toàn trong RAM (`OrderedDict` LRU giới hạn 16 run / 5.000 item), không ghi cache hay `recon_state.json` ra đĩa, và tự xóa sạch (`run_store.clear()`) khi tiến trình kết thúc.
- **Bảo vệ `stdout` ở mức file descriptor & chống ANSI:** `vninv mcp` tắt Rich/ANSI, định tuyến toàn bộ `logging` và `warnings` sang `stderr`, tận dụng `_claim_fd(1, ...)` của `mcp 2.3.0` và ép UTF-8 sạch trên Windows (`cp1252`).
- **Chống prompt injection:** Mọi dữ liệu lấy từ file đi qua pipeline 1 chiều (`sanitize` `Cc`/`Cf` + NFKC -> `field_policy` + redact + `shorten_report_paths` -> `truncate_and_tag` với `untrusted_data: true` -> kiểm trần byte wire). Field chưa đăng ký policy mặc định bị `DROP`.
- **Audit log sạch:** `stderr` chỉ ghi JSON 1 dòng gồm `tool_name`, `duration_ms`, `response_bytes`, `truncated`, `error_code` (0 dữ liệu nghiệp vụ, 0 đường dẫn đầy đủ, 0 message exception gốc).

---

## 3. Danh mục Tools, Resources và Prompt Templates

### 11 Tools (6 chỉ đọc + 5 có thể ghi)
| Tool | `readOnlyHint` | `destructiveHint` | Ghi chú chính |
|------|----------------|-------------------|---------------|
| `parse_einvoice_dir` | `true` | `false` | Đọc XML/ZIP (`parse_invoice_bytes`), hỗ trợ phân trang và lọc `fields` (sau redact). |
| `audit_invoice_math` | `true` | `false` | Bắt buộc XOR: truyền `path` **hoặc** `run_id` (từ `parse_einvoice_dir`, yêu cầu `items_complete=true`). |
| `reconcile_excel_xml` | `false` | `false` | Không truyền `out` -> 0 ghi đĩa (chạy được dưới `--read-only`); có `out` -> ghi nguyên tử không ghi đè. |
| `reconcile_three_way` | `false` | `false` | Đối soát 3 chiều (XML ↔ Sổ công nợ ↔ Sao kê NH); kiểm `--shadow-only` trên cả 3 đầu vào; không truyền `out_dir` -> 0 ghi đĩa. |
| `reconcile_cnb_payroll` | `false` | `false` | Đối soát C&B 2 tầng (Lương ↔ C12-TS/D02-LT ↔ Batch/Sao kê NH); kiểm `--shadow-only` trên mọi đầu vào; **DROP** toàn bộ PII nhân sự & text tự do ở cả `strict` và `partial`. |
| `export_accounting_sheet` | `false` | `false` | Xuất mẫu MISA/Fast hoặc bảng kê GTGT đầu vào (`vat-schedule`); `bank_recon_json` bị từ chối fail-closed nếu thiếu manifest dưới `--shadow-only`; sai schema trả `EXP007_INVALID_BANK_RECON_JSON`. |
| `generate_shadow_data` | `false` | `false` | Hỗ trợ `invoices\|excel\|sql\|recon_pair\|bank\|three_way` (`1 <= rows <= 50000`); bị chặn dưới `--read-only` hoặc `--shadow-only`. |
| `explain_difference` | `true` | `false` | Giải thích chênh lệch tổng VND hiệu lực theo `run_id` (yêu cầu `items_complete=true`). |
| `profile_excel` | `true` | `false` | Trả cấu trúc sheet/cột gợi ý (không bao giờ trả giá trị ô). |
| `list_findings` | `true` | `false` | Liệt kê finding theo `run_id`, lọc `severity`/`code`, phân trang. |
| `get_run_summary` | `true` | `false` | Tóm tắt thống kê một lần chạy (kèm cờ `items_complete`, hỗ trợ cả `cnb` & `export_accounting`). |

> Cả 11 tool đều đặt tường minh `idempotentHint: true` và `openWorldHint: false`.

### 3 Resources
- `vninv://runs/{id}/summary` — tóm tắt run theo `run_id` (định dạng `^[A-Za-z0-9_-]{22}$`, không liệt kê run).
- `vninv://schema/invoice` — JSON Schema của model `Invoice`.
- `vninv://errors` — danh mục mã lỗi `A001`–`A020`, `S001`, và toàn bộ mã lỗi MCP.

### 2 Prompt Templates
- `audit công nợ tháng` — hướng dẫn AI kiểm toán hóa đơn theo kỳ `YYYY-MM`.
- `đối soát hóa đơn với bảng chuẩn` — hướng dẫn AI đối soát 3 màu giữa XML và bảng chuẩn (không đọc nội dung file vào prompt).

---

## 4. Kiểm tra nhanh 2 bước trên máy local

```powershell
# Bước 1: Kiểm tra trợ giúp lệnh và xác nhận không có lỗi cấu hình
.\.venv\Scripts\vninv.exe mcp --help

# Bước 2: Chạy kiểm thử E2E stdio thật (offline, không cần mở mạng)
.\.venv\Scripts\python.exe -m pytest --disable-socket tests/e2e/test_mcp_stdio_e2e.py -v
```
