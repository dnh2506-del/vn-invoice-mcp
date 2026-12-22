# Hướng dẫn Giao diện Desktop Offline & Excel Add-in (`v0.2.0`)

`vn-invoice-mcp` cung cấp 3 cách sử dụng trực quan **100% cục bộ / offline**: không mở cổng mạng (kể cả `127.0.0.1`), không cài dependency ngoài, không lưu đường dẫn máy cá nhân trong mã nguồn.

---

## Đường 1: Desktop & SendTo 1-click (Khuyến nghị, né GPO chặn macro Excel)

Dùng shortcut Windows `.lnk` trỏ tới `pythonw.exe -m vn_invoice_mcp gui` (không nháy cửa sổ CMD đen, giữ nguyên đường dẫn tiếng Việt có dấu; **không** dùng `.cmd`/`.bat` trong `SendTo`):

```powershell
# Cài đặt cả Desktop và SendTo shortcut
vninv desktop install

# Chỉ cài SendTo hoặc chỉ Desktop
vninv desktop install --sendto-only
vninv desktop install --desktop-only

# Kiểm tra trạng thái & gỡ bỏ
vninv desktop status
vninv desktop uninstall
```

Cách dùng:
- Mở trực tiếp icon **VN Invoice MCP** trên Desktop rồi kéo-thả hoặc bấm `Browse...` chọn thư mục XML, file Excel/CSV và thư mục xuất báo cáo.
- Hoặc chọn nhiều file/thư mục trong File Explorer -> chuột phải -> **Send to -> VN Invoice MCP**.

---

## Đường 2: Excel Add-in (`.xlam`) kèm kiểm tra SHA-256 & gỡ MotW

> Repository không chứa file nhị phân `.xlam`. Mã nguồn text sạch nằm tại `addin/VnInvRibbon.bas` (100% ASCII thuần + CRLF + `ChrW(...)` cho chuỗi tiếng Việt) và `addin/customUI14.xml`.

### Bước 1: Xuất mã nguồn & tạo `.xlam` trên máy Windows
```powershell
vninv excel-addin export-source --out-dir .\addin_export
```
1. Mở Excel -> `Alt+F11` (VBE) -> `File -> Import File...` -> chọn `.\addin_export\VnInvRibbon.bas`.
2. Lưu workbook dạng **Excel Add-in (`*.xlam`)**, ví dụ `vninv-base.xlam`.
3. Tiêm Ribbon tab **VN Invoice** (`customUI/customUI14.xml`, giữ nguyên byte `xl/vbaProject.bin`):
   ```powershell
   vninv excel-addin patch-ribbon --input .\vninv-base.xlam --output .\vninv-addin.xlam
   ```

### Bước 2: Cài đặt an toàn (kiểm `xl/vbaProject.bin`, đối chiếu SHA-256 & gỡ `Zone.Identifier`)
```powershell
$hash = (Get-FileHash .\vninv-addin.xlam -Algorithm SHA256).Hash
vninv excel-addin install --from-file .\vninv-addin.xlam --sha256 $hash
```
Mặc định file được chép nguyên tử vào `%APPDATA%\Microsoft\Excel\AddIns\vninv-addin.xlam`. Sau đó vào Excel -> `File -> Options -> Add-ins -> Excel Add-ins -> Go...` và tích bật **vninv-addin**.

Nếu `vninv.exe` không nằm trên `PATH`, đặt biến môi trường người dùng `VNINV_EXE` trỏ tới đường dẫn đầy đủ của `vninv.exe`.

---

## Đường 3: Phương án dự phòng cho máy khóa `.xlam` (Import 1 file `.bas` gắn QAT)

Nếu chính sách doanh nghiệp chặn Add-in `.xlam` hoặc Ribbon tùy biến:
1. Xuất file `VnInvRibbon.bas` bằng `vninv excel-addin export-source --out-dir .\addin_export`.
2. Mở `PERSONAL.XLSB` (hoặc workbook nội bộ) -> `Alt+F11` -> `Import File...` -> chọn `VnInvRibbon.bas`.
3. Vào `File -> Options -> Quick Access Toolbar -> Macros` và gắn 4 macro không tham số:
   - `VnInv_RunReconDialog` (Đối soát XML - Excel)
   - `VnInv_RunAuditDialog` (Kiểm tra hóa đơn XML)
   - `VnInv_RunApplyReviewDialog` (Áp dụng duyệt Vàng)
   - `VnInv_OpenGui` (Mở giao diện Desktop offline)

---

## Giao thức IPC JSON (`--job-file`)

Cả Excel Add-in và công cụ bên ngoài đều gọi cùng 1 giao diện CLI headless (không khởi tạo `tkinter`, hỗ trợ UTF-8 BOM và UTF-16 BOM, giới hạn 64 KB, chỉ chấp nhận 4 hành động `audit`, `recon`, `apply_review`, `shadow`):

```powershell
vninv gui --job-file .\job_request.json --result-file .\job_result.json
```

`vninv` ghi nguyên tử `job_result.json` và **không** tự xóa file kết quả khi thoát (bên gọi đọc xong tự dọn thư mục job tạm).
