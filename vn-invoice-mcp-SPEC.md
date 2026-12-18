# vn-invoice-mcp - TECHNICAL SPECIFICATION v1.1 (Full Scope, Legal-Verified Dec 2026)

> Vietnam E-Invoice Parser · Math Auditor · 3-Tier Fuzzy Reconciler · Privacy Shadow Generator · CLI + Local MCP Server
> Ngôn ngữ chính: Python 3.11+. Chạy 100% local, lõi xác định (deterministic), 0 token AI trong phần tính toán.

---

## 0. HƯỚNG DẪN CHO AI BUILDER (ĐỌC TRƯỚC KHI VIẾT DÒNG CODE NÀO)

Bạn là kỹ sư chính của dự án này. Chủ dự án muốn bản **hoàn chỉnh, chuẩn chỉnh, không bỏ phần nào**. Quy tắc làm việc bắt buộc:

1. **Làm đủ 4 module + toàn bộ mục Testing, Security, Docs.** Không được rút gọn, không để `TODO`, `pass`, `NotImplementedError`, hàm giả (stub) trong code giao nộp.
2. **Không bịa dữ liệu nghiệp vụ.** Tên thẻ XML, quy tắc thuế, thuật toán MST trong file này đánh dấu `[VERIFY]` nghĩa là phải đối chiếu với file XML mẫu thật hoặc văn bản pháp lý trước khi chốt. Nếu chưa có mẫu thật: viết parser theo hướng chịu lỗi (tolerant), ghi rõ giả định trong `docs/DECISIONS.md`, rồi hỏi chủ dự án xin mẫu.
3. **Giữ trạng thái giữa các phiên chat.** Tạo và cập nhật liên tục 3 file: `docs/PROGRESS.md` (milestone nào xong, đang làm gì, lệnh chạy test), `docs/DECISIONS.md` (mỗi quyết định kỹ thuật + lý do), `AGENTS.md` (bản rút gọn của spec này + quy tắc code). Phiên chat mới phải đọc 3 file này đầu tiên.
4. **Test trước, code sau** cho mọi quy tắc nghiệp vụ. Sau mỗi milestone: chạy `ruff`, `mypy --strict`, `pytest`; chỉ sang milestone tiếp khi xanh hết.
5. **Tiền luôn là `decimal.Decimal`.** Cấm `float` ở mọi chỗ đụng tới số tiền, số lượng, đơn giá, thuế suất (xem §5.2).
6. **Không bao giờ gửi dữ liệu thật ra ngoài máy** (không HTTP, không telemetry). Xem §10.
7. Khi gặp điểm mơ hồ: chọn phương án an toàn nhất, ghi vào `DECISIONS.md`, đánh dấu cần chủ dự án xác nhận. Không tự ý đổi phạm vi.
8. Mỗi milestone kết thúc bằng 1 commit rõ ràng (Conventional Commits). Không commit `.env`, `*.db`, `*.csv`, `*.xlsx` thật, `browser_profile/`, thư mục `real_data/`.

---

## 1. MỤC TIÊU, PHI MỤC TIÊU, NGUYÊN TẮC BẤT BIẾN

### 1.1 Mục tiêu
- Đọc hàng loạt hóa đơn điện tử XML (nhiều nhà cung cấp phần mềm), chuẩn hóa về 1 mô hình dữ liệu, kiểm toán toán học từng hóa đơn, không sai 1 đồng.
- Đối soát hóa đơn XML với Excel công nợ/booking, và Excel với Excel, phân loại **Xanh / Vàng / Đỏ** kèm lý do giải thích được.
- Sinh dữ liệu giả "chuẩn thống kê" (shadow) từ dữ liệu thật để demo công khai và cho AI thử query mà 0% lộ dữ liệu thật.
- Hai giao diện: CLI cho người vận hành/kế toán, MCP server cục bộ cho AI, trong đó mọi phép tính do Python làm.

### 1.2 Phi mục tiêu
- Không phát hành/ký/gửi hóa đơn lên cơ quan thuế. Không tra cứu online (không gọi API thuế).
- Không thay thế phần mềm kế toán. Không tư vấn pháp lý/thuế.
- Không dùng LLM trong lõi tính toán. (MCP chỉ để AI *gọi* lõi.)

### 1.3 Nguyên tắc bất biến
| # | Nguyên tắc | Hệ quả |
|---|-----------|--------|
| 1 | Deterministic | Cùng input + cùng config + cùng seed = output giống từng byte (trừ timestamp, tách riêng). |
| 2 | Decimal-only cho tiền | Không `float`. Excel ghi ra qua chuyển đổi có kiểm soát. |
| 3 | Local-first | Không mạng. Test CI có `pytest-socket` chặn socket. |
| 4 | Giải thích được | Mỗi kết quả Xanh/Vàng/Đỏ và mỗi lỗi audit có `code` + `reason` + bằng chứng (đường dẫn thẻ XML / ô Excel). |
| 5 | Fail-soft | 1 file hỏng không làm chết cả lô. Lỗi gom vào báo cáo. |
| 6 | Không âm thầm sửa dữ liệu | Chuẩn hóa chỉ ở lớp so khớp. Giá trị gốc luôn được giữ nguyên trong output. |

---

## 2. BỐI CẢNH NGHIỆP VỤ (ĐỂ HIỂU TẠI SAO CÓ TOOL NÀY)

Người dùng đầu tiên là thực tập sinh đối chiếu công nợ tại công ty du lịch/đại lý vé máy bay. Quy trình thủ công hiện tại hằng tháng:

1. Lấy các **phiếu yêu cầu xuất hóa đơn** của tháng. Phiếu có mã vé/booking code, giá bán, **không có tên hành khách**, chỉ có mã hãng (VN, VJ, VU, QH...).
2. Điền vào **sheet tháng** (cột: số lượng, mã vé, ngày bay, mã đặt chỗ, tên khách, hành trình, giá vé, ghi chú).
3. `Ctrl+F` từng mã đặt chỗ trong **bảng kê công nợ của hãng** để lấy tên khách + ngày bay.
4. Mỗi hóa đơn kết thúc bằng dòng **TỔNG CỘNG** (tổng giá bán của phiếu yêu cầu đó). Cộng các tổng lại.
5. So với **bảng chuẩn** (tổng tiền theo hóa đơn/công ty). Chênh lệch thì quay lại bảng chuẩn tìm **công ty nào thiếu**.
6. Bảng chuẩn đôi khi thiếu dòng (ví dụ năm 2022) hoặc thiếu số lượng.

**Hệ quả thiết kế:**
- Có 4 loại nguồn dữ liệu, **không cố định layout**. Mọi cột phải ánh xạ qua *profile cấu hình* (§7.2), cấm hard-code tên cột/vị trí cột.
- Layout sheet tháng của người dùng đã được cải tiến nhiều lần; tool phải tự dò dòng tiêu đề và chịu được thay đổi.
- Cần đối soát **hai cấp**: cấp dòng (mã vé/booking) và cấp hóa đơn (TỔNG CỘNG vs bảng chuẩn).
- Cần tính năng **"giải thích chênh lệch"**: tự tìm dòng/công ty thiếu thay vì để người dùng dò tay (§7.9).

---

## 3. CĂN CỨ PHÁP LÝ VÀ PHIÊN BẢN CHUẨN XML

Đã đối chiếu nguồn pháp lý tại thời điểm tháng 12/2026. **Phải tái kiểm tra nguồn chính thức trước khi release.**

| Văn bản | Trạng thái (tại 12/2026) | Ý nghĩa kỹ thuật với tool |
|---------|--------------------------|---------------------------|
| NĐ 123/2020/NĐ-CP & TT 78/2021/TT-BTC | TT 78 hết hiệu lực từ 01/06/2025 | Hóa đơn giai đoạn trước 01/06/2025 vẫn tồn tại trong kho lưu trữ/đối soát lịch sử. Parser phải đọc tốt giai đoạn này |
| NĐ 70/2025/NĐ-CP & TT 32/2025/TT-BTC | Hiệu lực 01/06/2025 đến 30/06/2026 (**TT 32 hết hiệu lực từ 01/07/2026**, bị TT 91/2026/TT-BTC thay thế) | Bổ sung mẫu số 7 / ký hiệu `X` (hóa đơn thương mại điện tử), mở rộng ủy nhiệm lập hóa đơn. Parser phải đọc tốt hóa đơn giai đoạn 06/2025 - 06/2026 |
| Luật QLT 108/2025/QH15, NĐ 254/2026/NĐ-CP & TT 91/2026/TT-BTC (ban hành 30/06/2026, hiệu lực 01/07/2026) | **Đang có hiệu lực** (thay thế toàn bộ TT 32/2025/TT-BTC) | Khung pháp lý hiện hành: chuẩn hóa quy tắc xử lý hóa đơn lập sai (đã điều chỉnh thì tiếp tục điều chỉnh; đã thay thế thì tiếp tục thay thế; hóa đơn từ máy tính tiền lập sai phải lập hóa đơn thay thế) |
| TT 86/2024/TT-BTC (hiệu lực 06/02/2025) & TT 90/2026/TT-BTC | **Đang có hiệu lực** (áp dụng từ 01/07/2025) | Cá nhân, hộ gia đình, hộ kinh doanh dùng **số định danh cá nhân 12 số (CCCD)** thay cho MST 10 số. Validator MST (`A010`) bắt buộc hỗ trợ đủ 3 định dạng: 10 số, 13 số (`10-3`), và 12 số định danh cá nhân |
| QĐ 1450/QĐ-TCT (07/10/2021, sửa đổi QĐ 1510) | Đã bị thay thế | Họ thẻ XML nền (`DLHDon`, `TTChung`, `NDHDon`...) |
| QĐ 1306/QĐ-CT (13/06/2025) | Đã bị QĐ 1233/QĐ-CT thay thế | Phiên bản chuẩn XML giai đoạn chuyển tiếp 2025 - 08/2026 |
| **QĐ 1233/QĐ-CT (hiệu lực 27/08/2026)** | **Chuẩn XML hiện hành** | Tiếp nhận song song thông điệp phiên bản **`2.1.0`** (đến hết 31/12/2026) và **`2.1.1`**; tiếp nhận song song chuẩn ký **`XMLDSig`** (đến hết 09/04/2027) và **`XAdES`**; bổ sung mã thuế suất **`KTPVDC`** (Phụ lục V: hàng hóa/dịch vụ không thuộc phạm vi điều chỉnh của Luật thuế GTGT) `[VERIFY: đối chiếu đầy đủ danh mục thẻ mới 2.1.1 trên mẫu XML thật]` |

> Tên tool/spec dùng chữ "TT78" theo cách gọi quen thuộc, nhưng **parser phải version-agnostic**: đọc được hóa đơn theo chuẩn cũ lẫn mới, ghi nhận phiên bản dữ liệu (`PBan`) vào kết quả, và không giả định tập thẻ cố định.

**Việc bắt buộc của builder (Milestone M0):** xin chủ dự án ít nhất 3 file XML thật cho *mỗi* nhà cung cấp gặp trong thực tế (MISA, VNPT, Viettel, BKAV, hoặc loại khác họ có), gồm cả hóa đơn có mã CQT và không mã, cả hóa đơn thay thế/điều chỉnh nếu có. Làm sạch tên người/MST bằng tay rồi đặt vào `tests/fixtures/real_sanitized/`. Không có mẫu thật thì mọi giả định về thẻ chỉ là giả định.

---

## 4. KIẾN TRÚC VÀ CÔNG NGHỆ

### 4.1 Stack
| Mục | Chọn | Ghi chú |
|-----|------|---------|
| Python | 3.11+ | `tomllib` có sẵn, hỗ trợ tốt Windows 11 |
| Quản lý env | `uv` | Cài được bằng `pipx` cho người dùng cuối |
| XML | `lxml` | Cấu hình bảo mật ở §10.1 |
| Model dữ liệu | `pydantic>=2` | Validate + serialize JSON |
| CLI | `typer` + `rich` | Tiếng Việt hiển thị đúng trên Windows Terminal |
| Excel đọc | `openpyxl` (xlsx/xlsm), `python-calamine` (đọc nhanh + `.xls`) | |
| Excel ghi | `openpyxl` | Cần định dạng màu, freeze pane, filter |
| CSV | `csv` + dò encoding | `utf-8-sig`, `utf-8`, `utf-16`, `cp1258` |
| So khớp mờ | `rapidfuzz` | |
| Cấu hình | YAML (`pyyaml`, chỉ `safe_load`) | Profile ánh xạ cột |
| MCP | SDK Python chính thức của MCP (`mcp`, FastMCP), transport `stdio` | |
| Shadow SQL | `duckdb` (extra `[sql]`), `pyarrow` (extra `[parquet]`) | Đọc `.db/.sqlite/.parquet/.csv/.sql` |
| Chữ ký số (tùy chọn) | `signxml` (extra `[crypto]`) | Chỉ xác minh mật mã khi bật cờ |
| Test | `pytest`, `pytest-cov`, `hypothesis`, `pytest-socket`, `syrupy` (golden) | |
| Chất lượng | `ruff`, `mypy --strict`, `pre-commit` | Cấu hình `[[tool.mypy.overrides]]` với `ignore_missing_imports = true` riêng cho thư viện ngoài chưa có stub (`openpyxl.*`, `lxml.*`, `signxml.*`, `python_calamine.*`) để `mypy --strict` sạch 100% trên toàn bộ `src/` |

### 4.2 Cấu trúc repo
```
vn-invoice-mcp/
├─ pyproject.toml              # extras: sql, parquet, crypto, dev
├─ README.md  README.en.md  LICENSE  CHANGELOG.md  CONTRIBUTING.md  SECURITY.md
├─ AGENTS.md                   # bản rút gọn spec cho AI builder
├─ docs/
│  ├─ PROGRESS.md  DECISIONS.md  ARCHITECTURE.md  FIELD_MAP.md
│  ├─ ERROR_CODES.md  PROFILE_GUIDE.md  PRIVACY_MODEL.md  DEMO_SCRIPT.md
├─ src/vn_invoice_mcp/
│  ├─ core/        # money.py, text.py (chuẩn hóa tiếng Việt), numwords_vi.py, dates.py, ids.py, errors.py
│  ├─ models/      # invoice.py, finding.py, recon.py, profile.py
│  ├─ einvoice/    # loader.py (thư mục/zip), xml_safe.py, parser.py, fieldmap.py, signature.py, vendors.py
│  ├─ audit/       # rules.py, engine.py, series.py, report.py
│  ├─ recon/       # sources.py, profiles.py, extract.py, normalize.py, blocking.py, scoring.py,
│  │               # assign.py, explain_diff.py, engine.py, report_xlsx.py
│  ├─ shadow/      # profiler.py, privacy.py, gen_text.py, gen_numeric.py, gen_invoice.py,
│  │               # gen_excel.py, gen_sql.py, verify.py, manifest.py
│  ├─ cli/         # main.py + 1 file mỗi nhóm lệnh
│  └─ mcp_server/  # server.py, tools.py, redact.py, sandbox.py
├─ profiles/       # example_*.yaml (profile Excel mẫu)
├─ tests/          # unit/, property/, golden/, fixtures/, e2e/, perf/
├─ examples/       # shadow_demo/ (500 dòng công khai được)
└─ .github/workflows/ci.yml   # matrix: windows-latest + ubuntu-latest, Python 3.11/3.12/3.13
```

### 4.3 Luồng dữ liệu
```
XML dir/zip ─► [einvoice.loader] ─► [parser] ─► Invoice[] ─► [audit] ─► Finding[]
Excel/CSV  ─► [recon.sources + profile] ─► Row[] ─┐
                                                   ├─► [recon.engine] ─► Match[] ─► XLSX report
Invoice[]  ─────────────────────────────────────── ┘
Real data ─► [shadow.profiler] ─► profile.json (chỉ thống kê) ─► [shadow.gen_*] ─► dữ liệu giả
CLI  ──┐
MCP  ──┴─► gọi cùng một service layer (không nhân đôi logic)
```

---

## 5. MÔ HÌNH DỮ LIỆU VÀ QUY TẮC TIỀN TỆ

### 5.1 Model (pydantic v2, `frozen=True`)
```python
class Party:        # người bán / người mua
    name: str | None; tax_code: str | None; address: str | None
    phone: str | None; email: str | None; bank_account: str | None; bank_name: str | None
    raw: dict[str, str]            # mọi trường gốc không map được

class LineItem:
    line_no: int | None
    nature: LineNature             # NORMAL | PROMO | DISCOUNT | NOTE | UNKNOWN  (thẻ TChat) [VERIFY]
    code: str | None; description: str | None; unit: str | None
    quantity: Decimal | None; unit_price: Decimal | None
    discount_rate: Decimal | None; discount_amount: Decimal | None
    amount: Decimal | None         # thành tiền chưa thuế (ThTien)
    tax_rate_raw: str | None       # "10%", "8%", "KCT", "KKKNT", "KTPVDC", "KHAC:x%" ... giữ nguyên chuỗi gốc
    tax_rate: Decimal | None       # đã parse; None nếu KCT/KKKNT/KTPVDC
    tax_category: TaxCategory      # RATE | KCT | KKKNT | KTPVDC | OTHER | UNKNOWN
    source_path: str               # XPath tới thẻ, để dẫn chứng

class TaxBreakdown:                # từng mức thuế ở phần tổng hợp
    rate_raw: str; rate: Decimal | None; taxable_amount: Decimal | None; tax_amount: Decimal | None

class SignatureInfo:
    present_seller: bool; present_buyer: bool; present_authority: bool
    signature_format: str          # "XMLDSIG" | "XADES" | "MIXED" | "NONE" | "UNKNOWN"
    structurally_valid: bool | None; crypto_verified: bool | None   # None = không kiểm tra
    signer_subject: str | None; signing_time: datetime | None; reference_uri_ok: bool | None

class Invoice:
    file: str; vendor_flavor: str | None; schema_version: str | None   # PBan
    template_code: str | None      # KHMSHDon
    series: str | None             # KHHDon
    number: str | None             # SHDon (giữ chuỗi, không ép int, vì có số 0 đứng đầu)
    issue_date: date | None; currency: str | None; fx_rate: Decimal | None
    payment_method: str | None
    tax_authority_code: str | None # MCCQT (mã của cơ quan thuế) nếu có
    seller: Party; buyer: Party
    lines: tuple[LineItem, ...]
    tax_breakdown: tuple[TaxBreakdown, ...]
    total_before_tax: Decimal | None      # TgTCThue
    total_tax: Decimal | None             # TgTThue
    total_discount: Decimal | None        # TTCKTMai / tổng chiết khấu [VERIFY]
    total_payable: Decimal | None         # TgTTTBSo
    total_payable_words: str | None       # TgTTTBChu
    related_invoice: RelatedInvoice | None  # hóa đơn thay thế/điều chỉnh liên quan [VERIFY thẻ]
    signature: SignatureInfo
    extra: dict[str, str]                 # TTKhac (cặp tên/giá trị) giữ nguyên
    parse_issues: tuple[Finding, ...]
    content_hash: str                     # sha256 của nội dung nghiệp vụ đã chuẩn hóa (không tính chữ ký)

    @property
    def identity_key(self) -> tuple: ...  # (seller.tax_code, template_code, series, number)
```

### 5.2 Quy tắc tiền tệ (cứng)
- Parse số từ chuỗi bằng hàm duy nhất `core.money.parse_decimal(text, *, locale_hint)`:
  - Chấp nhận `1234567`, `1234567.50`, `1,234,567`, `1.234.567,50`, khoảng trắng, NBSP, dấu trừ Unicode `−`, ngoặc kế toán `(1.000)` = âm.
  - Dò kiểu dấu phân cách bằng quy tắc: nếu có cả `.` và `,` thì ký tự xuất hiện sau cùng là dấu thập phân; nếu chỉ có một loại và nhóm 3 chữ số sau nó lặp lại thì là dấu nghìn; trường hợp mơ hồ (ví dụ `1.500`) → dựa `locale_hint` (mặc định: dữ liệu XML dùng `.` thập phân; dữ liệu Excel hiển thị kiểu Việt dùng `,` thập phân), và phát `Finding` mức WARN `P005_AMBIGUOUS_NUMBER`.
  - Không bao giờ qua `float`. Test bằng `hypothesis` round-trip.
- Chạy toàn bộ trong `decimal.localcontext()` với `prec=40`, `rounding=ROUND_HALF_UP`.
- Làm tròn tiền VND về 0 chữ số bằng `quantize(Decimal(1), ROUND_HALF_UP)`. Ngoại tệ: số chữ số theo cấu hình (mặc định 2).
- Đưa sang Excel: số nguyên VND ghi `int`; có phần thập phân ghi `float` **chỉ ở bước ghi cuối cùng**, kèm test kiểm tra tổng sau khi mở lại file khớp tổng Decimal.

### 5.3 Dung sai làm tròn (cấu hình được, ghi trong báo cáo)
```yaml
tolerance:
  line_amount_vnd: 1          # |SLuong*DGia - ThTien| <= 1 VND coi là làm tròn (INFO), vượt là ERROR
  sum_rounding_per_line_vnd: 1  # dung sai cộng dồn = số dòng * giá trị này
  tax_per_rate_vnd: 1
  strict_mode: false          # true => mọi dung sai = 0
```
Chênh lệch nằm trong dung sai được ghi thành `INFO_ROUNDING` (vẫn xuất hiện trong báo cáo, không bị ẩn), không phải im lặng bỏ qua.

---

## 6. MODULE 1 — TT78/E-INVOICE XML PARSER & MATH AUDITOR

### 6.1 Loader
- Đầu vào: file `.xml`, thư mục (đệ quy, cờ `--no-recursive`), file `.zip` (kể cả zip lồng 1 cấp), danh sách glob.
- Bỏ qua `.html/.pdf` đi kèm (đếm và báo "đã bỏ qua N file không phải XML").
- Chống zip bomb và path traversal: giới hạn tỷ lệ nén, tổng dung lượng giải nén (mặc định 1 GB), số file (mặc định 100.000), chuẩn hóa đường dẫn thành viên zip, từ chối `..` và đường dẫn tuyệt đối. Giải nén vào bộ nhớ/stream, không ghi ra đĩa tùy tiện.
- Mã hóa: dò BOM, khai báo `encoding` trong prolog; thất bại → thử `utf-8`, `utf-8-sig`, `utf-16`, `cp1258`; ghi `P007` nếu phải đoán.
- Xử lý song song tùy chọn (`--workers N`, mặc định 1, dùng `concurrent.futures.ProcessPoolExecutor`). Thứ tự output vẫn ổn định (sắp theo đường dẫn).

### 6.2 Parser chịu lỗi (tolerant, version-agnostic)
- Gỡ namespace khi tra cứu (so khớp theo `local-name()`).
- Tìm gốc hóa đơn bằng nhiều đường: `HDon/DLHDon`, `DLHDon` gốc, và bọc trong lớp thông điệp (`TDiep/DLieu/HDon`...) `[VERIFY]`. Trường hợp không tìm ra → `P003`.
- Mỗi trường định nghĩa trong `fieldmap.py` dưới dạng **danh sách đường dẫn ứng viên theo thứ tự ưu tiên** (không phải 1 đường duy nhất), kèm kiểu dữ liệu và bắt buộc/tùy chọn. Ví dụ:
```python
FIELD_MAP = {
  "number":        Field(paths=["TTChung/SHDon"], kind="str", required=True),
  "series":        Field(paths=["TTChung/KHHDon"], kind="str", required=True),
  "template_code": Field(paths=["TTChung/KHMSHDon"], kind="str", required=True),
  "issue_date":    Field(paths=["TTChung/NLap"], kind="date", required=True),
  "currency":      Field(paths=["TTChung/DVTTe"], kind="str"),
  "fx_rate":       Field(paths=["TTChung/TGia"], kind="decimal"),
  "schema_version":Field(paths=["TTChung/PBan"], kind="str"),
  "seller.name":   Field(paths=["NDHDon/NBan/Ten"]),
  "seller.tax_code":Field(paths=["NDHDon/NBan/MST"]),
  "buyer.name":    Field(paths=["NDHDon/NMua/Ten"]),
  "buyer.tax_code":Field(paths=["NDHDon/NMua/MST"]),
  "lines":         Field(paths=["NDHDon/DSHHDVu/HHDVu"], kind="list"),
  "total_before_tax": Field(paths=["NDHDon/TToan/TgTCThue"], kind="decimal"),
  "total_tax":     Field(paths=["NDHDon/TToan/TgTThue"], kind="decimal"),
  "total_payable": Field(paths=["NDHDon/TToan/TgTTTBSo"], kind="decimal"),
  "total_payable_words": Field(paths=["NDHDon/TToan/TgTTTBChu"]),
  ...
}
```
  Toàn bộ danh sách trên và thẻ dòng hàng (`STT, TChat, MHHDVu, THHDVu, DVTinh, SLuong, DGia, TLCKhau, STCKhau, ThTien, TSuat`), tổng hợp thuế (`THTTLTSuat/LTSuat/{TSuat, ThTien, TThue}`), `TTKhac`, chữ ký (`DSCKS`) đều ghi ở `docs/FIELD_MAP.md` và `[VERIFY]` với mẫu thật.
- **Thẻ lạ không được làm hỏng parse:** đưa vào `extra`/`raw`, đếm trong thống kê "unknown_tags".
- **Nhận diện biến thể nhà cung cấp** (`vendors.py`): heuristic từ cấu trúc/`TTKhac`/chữ ký/tên đơn vị cung cấp trong dữ liệu. Dùng để (a) gắn nhãn thống kê, (b) bật workaround nhỏ nếu mẫu thật cho thấy cần. Không được để heuristic này là điều kiện bắt buộc để parse được.
- Trạng thái đặc biệt phải nhận diện: hóa đơn thay thế/điều chỉnh/hủy (thẻ liên quan hóa đơn gốc) `[VERIFY]`, hóa đơn không có mã/có mã CQT, hóa đơn có `TChat` khuyến mại/chiết khấu/ghi chú.
- `content_hash`: sha256 trên tập trường nghiệp vụ đã chuẩn hóa (sắp xếp khóa, bỏ chữ ký, bỏ khoảng trắng thừa). Dùng cho phát hiện trùng nội dung.

### 6.3 Kiểm tra chữ ký số
Hai mức, mặc định chỉ mức 1:
1. **Cấu trúc (mặc định):** hỗ trợ cả **XMLDSig** và **XAdES** (giai đoạn chuyển tiếp theo QĐ 1233/QĐ-CT đến 09/04/2027): kiểm tra `DSCKS`, có `Signature` cho người bán (và CQT nếu hóa đơn có mã), có `SignedInfo`, `SignatureValue`, `KeyInfo/X509Certificate`, `Reference@URI` trỏ đúng `Id` của `DLHDon`, nhận diện `QualifyingProperties/SignedProperties` (nếu là XAdES) để phân loại `signature_format`, đọc `Subject` chứng thư và `SigningTime` nếu có.
2. **Mật mã (cờ `--verify-signature`, cần extra `[crypto]`):** xác minh chữ ký XMLDSig/XAdES bằng chứng thư nhúng. Ghi rõ trong báo cáo: *không kiểm tra chuỗi tin cậy, thu hồi (CRL/OCSP) hay thời điểm hiệu lực chứng thư*. Không được tuyên bố "chữ ký hợp lệ pháp lý".

### 6.4 Auditor — danh mục quy tắc
Mỗi quy tắc = 1 hàm thuần, có `code`, `severity` (ERROR/WARN/INFO), `message_vi`, `message_en`, `evidence` (đường dẫn thẻ + giá trị tìm thấy + giá trị kỳ vọng), `fix_hint`.

| Code | Mức | Nội dung kiểm tra |
|------|-----|-------------------|
| A001 | ERROR | Từng dòng NORMAL: `SLuong × DGia` (trừ chiết khấu dòng nếu có) so với `ThTien` trong dung sai |
| A002 | ERROR | Tổng `ThTien` các dòng (tính đúng dấu theo `nature`: chiết khấu trừ, khuyến mại/ghi chú không tính) so với `TgTCThue` |
| A003 | ERROR | Mỗi mức thuế: tổng `ThTien` theo mức so với `LTSuat/ThTien`; `ThTien × thuế suất` so với `TThue` (dung sai §5.3) |
| A004 | ERROR | Tổng `TThue` các mức so với `TgTThue` |
| A005 | ERROR | `TgTCThue + TgTThue − chiết khấu thương mại tổng (nếu có)` so với `TgTTTBSo` |
| A006 | ERROR | `TgTTTBChu` (chữ) so với `TgTTTBSo` (số) bằng bộ đọc số tiếng Việt (§6.5). Chấp nhận biến thể `nghìn/ngàn`, `lẻ/linh`, `đồng chẵn` |
| A007 | ERROR | Trùng khóa `identity_key` giữa các file (cùng người bán, mẫu số, ký hiệu, số sau chuẩn hóa bỏ số 0 đứng đầu `lstrip('0') or '0'`; vẫn giữ chuỗi `SHDon` gốc ở output) |
| A008 | WARN→ERROR | Thiếu chữ ký người bán (ERROR); thiếu chữ ký CQT trên hóa đơn có mã (WARN) |
| A009 | ERROR | Chữ ký sai cấu trúc / `Reference` không trỏ đúng `Id` |
| A010 | WARN | MST / mã định danh sai định dạng. Hỗ trợ đủ 3 chuẩn hợp lệ: (1) **MST doanh nghiệp 10 số**: kiểm tra chữ số kiểm tra `d10 = 10 - (sum(d[i]*w[i]) % 11)` với trọng số `[31, 29, 23, 19, 17, 13, 7, 5, 3]` (dãy có `sum % 11 == 10` không hợp lệ); (2) **MST chi nhánh 13 số (`10 số-3 số`)**: 10 số đầu đạt checksum trên và 3 số đuôi trong `001..999` (cấm `000`); (3) **Số định danh cá nhân 12 số (CCCD)** dùng thay MST cá nhân/hộ kinh doanh từ 01/07/2025 (TT 86/2024 & TT 90/2026): kiểm tra đủ 12 chữ số và 3 số đầu thuộc mã tỉnh `001..096`, không áp công thức mod-11 của MST doanh nghiệp |
| A011 | WARN | Ngày lập bất thường: ở tương lai, trước ngày thành lập hợp lý, khác năm trong ký hiệu `KHHDon` (2 số năm) |
| A012 | WARN | Tổng âm/bằng 0 mà không phải hóa đơn điều chỉnh/hủy |
| A013 | ERROR | Ngoại tệ (`DVTTe ≠ VND`) mà thiếu/≤0 `TGia`; hoặc VND mà có `TGia` ≠ 1 |
| A014 | ERROR | Thuế suất ngoài tập cho phép (`0%`, `5%`, `8%`, `10%`, `KCT`, `KKKNT`, `KTPVDC` theo Phụ lục V QĐ 1233/QĐ-CT, và `KHAC:x%`); dòng `KCT`/`KKKNT`/`KTPVDC` mà tiền thuế ≠ 0 |
| A015 | INFO | Khoảng trống dãy số hóa đơn trong cùng (người bán, mẫu, ký hiệu) *trong tập đã nạp*, so sánh trên giá trị số nguyên sau `lstrip('0') or '0'` (chỉ gợi ý, không phải lỗi) |
| A016 | WARN | Dòng NOTE có số tiền ≠ 0; dòng PROMO có `ThTien` ≠ 0 |
| A017 | WARN | `SHDon` không đúng định dạng (số, độ dài theo quy định `[VERIFY]`); `KHHDon` không khớp mẫu 6 ký tự (chữ C/K, 2 số năm, chữ loại, 2 chữ) `[VERIFY]` |
| A018 | WARN | Cùng `content_hash` nhưng khác số hóa đơn (nghi nhân bản nội dung) |
| A019 | WARN | Hóa đơn thay thế/điều chỉnh trỏ tới hóa đơn gốc không có trong tập đã nạp; hóa đơn gốc đã bị thay thế nhưng vẫn được tính tiền; hoặc chuỗi xử lý sai sót nhiều lần vi phạm nguyên tắc nhất quán của TT 91/2026/TT-BTC (trộn lẫn điều chỉnh và thay thế trên cùng 1 hóa đơn gốc, xem §7.8) |
| A020 | INFO | Chênh lệch trong dung sai làm tròn (`INFO_ROUNDING`) |

Quy tắc kiểm toán luôn chạy **toàn bộ** quy tắc trên mỗi hóa đơn (không dừng ở lỗi đầu tiên) để báo cáo đầy đủ.

### 6.5 Bộ đọc số tiếng Việt (`numwords_vi.py`)
- Hàm `to_words(n: int) -> str` và `normalize_words(text) -> str` (hạ chữ thường, bỏ dấu câu, thống nhất biến thể).
- Phải đúng các ca: `1` = "một"; `21` = "hai mươi mốt"; `25` = "hai mươi lăm"; `105` = "một trăm lẻ năm"/"một trăm linh năm"; `1.000.000` = "một triệu"; `1.000.000.000` = "một tỷ"; `4`/`24` = "bốn"/"hai mươi tư" (cả hai dạng "tư/bốn" ở hàng chục: "hai mươi bốn" hoặc "hai mươi tư" đều chấp nhận); `0` = "không đồng".
- So sánh bằng cách chuẩn hóa cả hai phía rồi so chuỗi, **không** so từng ký tự thô. Test với ≥ 200 cặp (số, chữ) kể cả số lớn tới hàng trăm tỷ.

### 6.6 Báo cáo audit
- `audit_report.xlsx`: sheet *Tổng quan* (số file, số hóa đơn, số lỗi theo mức, theo nhà cung cấp), *Hóa đơn* (1 dòng/hóa đơn, các tổng, cờ lỗi), *Chi tiết lỗi* (1 dòng/finding), *Dòng hàng* (tùy chọn), *File không đọc được*.
- Xuất thêm `audit.json` (đầy đủ, máy đọc) và `audit.md` (tóm tắt).
- Mọi chuỗi ghi ra Excel qua hàm `safe_cell()` chống công thức độc (§10.4).

---

## 7. MODULE 2 — 3-TIER FUZZY RECONCILIATION ENGINE

### 7.1 Nguồn dữ liệu
Một lần chạy đối soát nhận 2 tập (A và B). Mỗi tập có thể là: thư mục XML hóa đơn, file Excel/CSV. Hỗ trợ thêm vai trò đặc thù cho quy trình du lịch (§2):
`invoice_request` (phiếu yêu cầu xuất HĐ), `airline_statement` (bảng kê công nợ hãng), `monthly_sheet` (sheet tháng), `standard_table` (bảng chuẩn).

### 7.2 Profile ánh xạ cột (YAML)
Không hard-code cột. Mỗi nguồn có profile:
```yaml
name: monthly_sheet_v3
role: monthly_sheet
sheet: auto                    # hoặc tên/chỉ số; auto = quét mọi sheet, chọn sheet khớp nhất
header_detect:
  scan_rows: 30
  min_match: 3                 # số cột tiêu đề tối thiểu khớp từ đồng nghĩa
columns:
  booking_code: {synonyms: ["mã đặt chỗ", "ma dat cho", "pnr", "booking code"], required: true}
  ticket_no:    {synonyms: ["mã vé", "số vé", "ticket"], required: false}
  customer:     {synonyms: ["tên khách", "ten khach", "khách hàng", "hành khách"]}
  flight_date:  {synonyms: ["ngày bay", "ngay bay"], type: date}
  itinerary:    {synonyms: ["hành trình", "itinerary"]}
  amount:       {synonyms: ["giá vé", "thành tiền", "giá bán"], type: money, required: true}
  quantity:     {synonyms: ["số lượng", "sl"], type: int}
  note:         {synonyms: ["ghi chú"]}
row_rules:
  total_row_markers: ["tổng cộng", "tong cong", "total"]   # dòng tổng: không phải dữ liệu, đóng nhóm hóa đơn
  skip_blank_rows: true
  group_by: invoice_block        # mỗi block kết thúc bởi dòng TỔNG CỘNG = 1 hóa đơn/phiếu
date_formats: ["%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y"]
number_locale: vi              # 1.234.567,89
```
- Lệnh `vninv profile inspect file.xlsx` in ra các sheet, dòng tiêu đề đoán được, cột ánh xạ đoán được, và **sinh sẵn file profile gợi ý** để người dùng sửa tay. Dùng khi layout đổi.
- Dò tiêu đề: so khớp từ đồng nghĩa sau chuẩn hóa (§7.3) bằng khớp chính xác trước, rồi `rapidfuzz` ≥ 90. Dòng tiêu đề = dòng có nhiều cột khớp nhất.
- **Ô gộp (merged cells):** điền giá trị ô trái-trên xuống toàn vùng gộp theo quy tắc cấu hình (mặc định: chỉ cho cột nhóm).
- **Công thức:** đọc với `data_only=True`. Nếu ô có công thức nhưng cache rỗng (file chưa từng được Excel tính lại) → `Finding` `S001_UNCALCULATED_FORMULA` ở mức ERROR và nêu rõ file/ô; không được lặng lẽ coi là 0.
- Ngày kiểu số seri Excel, ngày chuỗi, ngày bị Excel hiểu sai (đảo ngày/tháng) → áp dụng `date_formats` có thứ tự; ngày mơ hồ (ví dụ `03/04/2025`) lấy theo cấu hình `day_first: true` và phát WARN nếu có dòng không phân biệt được trong cùng cột.
- Hỗ trợ `.xlsx`, `.xlsm`, `.xls`, `.csv` (dò encoding và dấu phân cách `,` `;` tab).

### 7.3 Chuẩn hóa văn bản tiếng Việt (`core/text.py`)
Hàm đơn vị, thuần, có test riêng:
1. `unicodedata.normalize("NFC")` trước, loại ký tự vô hình (zero-width, BOM, NBSP→space, soft hyphen).
2. `fold_diacritics(s)`: NFD, bỏ ký tự kết hợp (`Mn`), **rồi map riêng `đ→d`, `Đ→D`** (NFD *không* tách được `đ`; đây là lỗi kinh điển).
3. Hạ chữ thường, gộp khoảng trắng, bỏ dấu câu không mang nghĩa.
4. **Chuẩn hóa dạng pháp lý công ty** (bảng cấu hình, có thể mở rộng): `cty, c.ty, công ty → cong ty`; `tnhh, trách nhiệm hữu hạn, tnhh mtv`; `cp, cổ phần, jsc`; `dntn, doanh nghiệp tư nhân`; `co., ltd, company limited`; `corp`... Trả về `(core_name, legal_form)` để so sánh tên lõi **tách** khỏi dạng pháp lý. Cùng tên lõi khác dạng pháp lý (TNHH ≠ CP) → hạ điểm và gắn cờ `NAME_LEGAL_FORM_DIFF`, không coi là khớp hoàn hảo.
5. Chuẩn hóa mã: `norm_code(s)` = hoa, bỏ khoảng trắng/dấu gạch/dấu chấm; hoán đổi ký tự dễ nhầm **chỉ ở bước so khớp mờ** (`O/0`, `I/1`), không bao giờ ở khớp cứng.
6. Chuẩn hóa MST: bỏ ký tự không phải số trừ dấu `-` của mã chi nhánh; `tax_code_root` = 10 số đầu để so sánh cấp công ty.

### 7.4 Trích xuất khóa từ văn bản tự do
`recon/extract.py`: bộ trích xuất cấu hình được, mỗi cái trả về giá trị + độ tin cậy:
- Mã đặt chỗ (PNR): 6 ký tự chữ-số, **chỉ nhận khi có ngữ cảnh** (nhãn "PNR/mã đặt chỗ/booking" hoặc nằm trong cột đã ánh xạ). Cấm bắt mọi chuỗi 6 ký tự (sẽ nhiễu).
- Số vé: 13 chữ số (có thể dạng `738-1234567890`); chuẩn hóa bỏ dấu `-`.
- Hành trình: cặp mã sân bay 3 chữ `HAN-SGN`, `HAN/SGN`, `HANSGN` → chuẩn `HAN-SGN`.
- Mã hãng: `VN, VJ, VU, QH, BL...` từ tiền tố số vé/PNR/hóa đơn khi có ngữ cảnh.
- Mô tả dòng hóa đơn XML (`THHDVu`) dùng các bộ trích xuất trên để lấy PNR/số vé/hành trình.

### 7.5 Mô hình dòng đối soát
```python
class Row:                # một dòng chuẩn hóa, từ XML hoặc Excel
    source_id: str; source_role: str; ref: str      # file#sheet!A12 hoặc file.xml:/path
    keys: dict[str, str]        # booking_code, ticket_no, invoice_no, tax_code...
    name: str | None; name_core: str | None; legal_form: str | None
    date: date | None; amount: Decimal | None; currency: str
    group_id: str | None        # hóa đơn/phiếu chứa dòng này (cho đối soát cấp hóa đơn)
    raw: dict
```

### 7.6 Thuật toán so khớp 3 tầng (đặc tả chính xác)

**Bước 1 — Blocking** (tránh O(n·m)): chỉ so cặp thỏa ít nhất 1 trong: trùng khóa cứng đã chuẩn hóa; cùng `tax_code_root`; cùng tháng và cùng "xô số tiền" (làm tròn theo bậc cấu hình); `name_core` có chung token hiếm (chỉ mục đảo). Mục tiêu: 5.000 × 5.000 dòng không bao giờ sinh đủ 25 triệu cặp.

**Bước 2 — Điểm thành phần** (mỗi cái ∈ [0,1]):
- `key_score`: 1 nếu có khóa cứng trùng (booking/ticket/invoice_no/MST); 0.9 nếu trùng sau hoán đổi O/0 I/1 (chỉ cho chế độ mờ); 0 nếu không.
- `name_score`: `max(token_set_ratio, WRatio)/100` trên `name_core` (đã bỏ dấu); trừ 0.1 nếu `legal_form` khác nhau.
- `amount_score`: 1 nếu `|Δ| ≤ tol_green`; suy giảm tuyến tính về 0 tại `|Δ| = tol_yellow` (cấu hình; mặc định tol_green = 0 VND, tol_yellow = 1% giá trị hoặc 10.000 VND, lấy giá trị lớn hơn... *chỉ đọc cấu hình, không hard-code*).
- `date_score`: 1 nếu cùng ngày; giảm tuyến tính về 0 tại `date_tol_days` (mặc định 3).

**Bước 3 — Điểm tổng (0–100):**
- Có khóa cứng: `100 × (0.50·key + 0.30·amount + 0.10·date + 0.10·name)`
- Không có khóa cứng: `100 × (0.40·name + 0.35·amount + 0.20·date + 0.05·key_fuzzy)`
- Trọng số nằm trong cấu hình, test đảm bảo tổng = 1.

**Bước 4 — Cổng phân loại (gates) — quyết định màu, điểm chỉ để xếp hạng:**
- **XANH (≥ 95):** phải thỏa *tất cả*: (khóa cứng trùng **hoặc** `name_score ≥ 0.97` kèm MST trùng) **và** `|Δ tiền| ≤ tol_green` **và** `|Δ ngày| ≤ date_tol_green` (mặc định 0) **và** chỉ có đúng 1 ứng viên tốt nhất (không mơ hồ). Tự động điền được.
- **VÀNG (70–94):** khớp mờ tên, hoặc lệch tiền nhỏ trong `tol_yellow`, hoặc lệch ngày trong `date_tol_days`, hoặc nhiều ứng viên cạnh tranh (chênh điểm < 5). Gom riêng cho người duyệt tay; mỗi dòng kèm *lý do* (`R-YELLOW-*`) và 1–3 ứng viên thay thế.
- **ĐỎ:** thiếu phía còn lại; hoặc lệch tiền vượt `tol_yellow`; hoặc trùng lặp; hoặc đối tượng đã bị hóa đơn thay thế/hủy; hoặc điểm < 70.
- **Bất biến:** lệch tiền vượt `tol_green` **không bao giờ** được XANH, bất kể điểm tên/khóa cao đến đâu.

**Bước 5 — Gán 1-1 toàn cục (`assign.py`):** sắp mọi cặp ứng viên theo (tầng, điểm giảm dần, tie-break ổn định theo `ref`), gán tham lam, mỗi dòng chỉ thuộc 1 cặp. Với cụm cạnh tranh nhỏ (≤ 12 dòng) dùng thuật toán gán tối ưu (Hungarian tự cài hoặc `scipy.optimize.linear_sum_assignment` nếu có) để tránh gán tham lam sai. Kết quả phải **không phụ thuộc thứ tự dòng đầu vào** (test hoán vị ngẫu nhiên).

**Bước 6 — Đối soát cấp hóa đơn (nhóm):** tổng `amount` theo `group_id` ở A so với dòng/nhóm tương ứng ở B (ví dụ TỔNG CỘNG phiếu so với bảng chuẩn). Phân loại cùng quy tắc XANH/VÀNG/ĐỎ ở cấp nhóm. Cho phép quan hệ nhiều-1 (nhiều dòng chi tiết ↔ 1 dòng tổng) và 1-nhiều (1 hóa đơn ↔ nhiều phiếu).

### 7.7 Mã lý do (hiện trong báo cáo)
`R-GREEN-KEY`, `R-GREEN-NAME-TAX`, `R-YELLOW-NAME-FUZZY`, `R-YELLOW-AMOUNT-SMALL`, `R-YELLOW-DATE-SHIFT`, `R-YELLOW-MULTI-CANDIDATE`, `R-YELLOW-LEGAL-FORM`, `R-RED-MISSING-IN-A`, `R-RED-MISSING-IN-B`, `R-RED-AMOUNT-MISMATCH`, `R-RED-DUPLICATE`, `R-RED-REPLACED-OR-CANCELLED`, `R-RED-LOW-SCORE`.

### 7.8 Hóa đơn thay thế/điều chỉnh/hủy
Nếu có quan hệ hóa đơn gốc: hóa đơn gốc bị thay thế -> loại khỏi tổng tiền hợp lệ và đánh `R-RED-REPLACED-OR-CANCELLED`; hóa đơn điều chỉnh (tăng/giảm) cộng/trừ vào hóa đơn gốc ở cấp nhóm. Theo Điều 10 TT 91/2026/TT-BTC, nếu 1 hóa đơn gốc bị xử lý sai sót nhiều lần thì phải nhất quán hình thức (đã điều chỉnh thì tiếp tục điều chỉnh; đã thay thế thì tiếp tục thay thế); phát hiện chuỗi trộn lẫn -> gắn cảnh báo `A019`. Không để một khoản bị tính 2 lần. Đây là nguồn lệch tổng phổ biến nên phải có test riêng.

### 7.9 Giải thích chênh lệch ("tìm công ty thiếu")
`explain_diff.py` trả lời trực tiếp bài toán của người dùng: *tổng của tôi = X, bảng chuẩn = Y, vì sao lệch?*
1. Sau đối soát, liệt kê: dòng ở B (bảng chuẩn) **không có** ở A → "thiếu ở sheet của bạn" (kèm công ty, số tiền); dòng ở A không có ở B; cặp lệch tiền (kèm Δ).
2. Kiểm tra tổng các Δ + dòng thiếu có bằng đúng chênh lệch tổng không (bằng nghĩa "đã giải thích hết"); nếu không còn dư → báo "chưa giải thích được phần còn lại X".
3. Dự phòng: khi vẫn còn dư, tìm tập con các dòng chưa khớp có tổng bằng phần dư bằng thuật toán meet-in-the-middle (giới hạn n ≤ 40, có timeout, trả tối đa K gợi ý, gắn nhãn *gợi ý, không phải kết luận*).

### 7.10 Báo cáo Excel đối soát (`report_xlsx.py`)
Sheet và nội dung:
1. **Tổng hợp**: số dòng và tổng tiền mỗi màu, tỷ lệ khớp, chênh lệch tổng A–B, kết quả `explain_diff`, cấu hình/dung sai đã dùng, phiên bản tool, hash đầu vào. Số tổng dùng **công thức sống** (`SUBTOTAL`/`SUMIFS`) trỏ vào các sheet chi tiết để người duyệt tự kiểm tra; test đảm bảo công thức tính lại bằng đúng giá trị Python.
2. **Xanh**, 3. **Vàng**, 4. **Đỏ**: mỗi dòng có cột A-ref, B-ref, tên hai phía, tiền hai phía, Δ tiền, Δ ngày, điểm, mã lý do, ứng viên thay thế (với Vàng). Màu nền: Xanh `#C6EFCE` chữ `#006100`; Vàng `#FFEB9C` chữ `#9C5700`; Đỏ `#FFC7CE` chữ `#9C0006`. Ô số tiền định dạng `#,##0`; đóng băng hàng tiêu đề; bật bộ lọc; độ rộng cột hợp lý; hyperlink tới ô nguồn khi có thể.
5. **Audit hóa đơn** (nếu có XML): lỗi từ Module 1 liên quan tới các hóa đơn tham gia.
6. **Nhật ký**: file vào/ra, dòng bị bỏ qua và lý do, cảnh báo parse.
- Chế độ `--review-sheet`: thêm cột "Quyết định" có dropdown (Chấp nhận/Từ chối/Sửa tay) ở sheet Vàng, và lệnh `vninv recon apply-review` đọc lại để chốt kết quả cuối.

---

## 8. MODULE 3 — PRIVACY SHADOW GENERATOR

### 8.1 Mục tiêu và cam kết
Sinh bộ dữ liệu **giả nhưng đúng thống kê và đúng ca biên** từ dữ liệu thật, để:
(a) đẩy 500 dòng demo lên GitHub công khai; (b) cho AI chạy query/viết code đối soát trên bản shadow rồi mới chạy script đó trên dữ liệu thật ở offline.

**Cam kết bảo mật (phải có test chứng minh):** profile.json và mọi output shadow **không chứa** giá trị gốc của các cột nhạy cảm (tên, MST, địa chỉ, số tài khoản, email, điện thoại, mã đặt chỗ, số vé, mô tả dòng hàng, ghi chú tự do).

### 8.2 Hai giai đoạn tách biệt
1. `shadow profile` (đọc dữ liệu thật → `profile.json`): chỉ xuất **thống kê tổng hợp**.
2. `shadow generate` (đọc `profile.json` → dữ liệu giả): **không còn truy cập dữ liệu thật**. Hai bước chạy bằng hai lệnh riêng để có thể kiểm toán `profile.json` bằng mắt trước khi dùng.

### 8.3 Những gì profile được phép lưu
| Thuộc tính | Cách lưu | Bảo vệ |
|-----------|----------|--------|
| Schema, kiểu, khóa chính/ngoại, ràng buộc | nguyên văn tên cột/bảng (tên cột là cấu trúc, có thể bị người dùng yêu cầu ẩn bằng `--alias-columns`) | |
| Tỷ lệ null, tỷ lệ trùng dòng, tỷ lệ số âm | số | |
| Phân phối độ dài chuỗi | histogram | |
| Lớp ký tự | tỷ lệ chữ hoa/thường/số/dấu tiếng Việt/ký tự lạ, tỷ lệ NFC vs NFD, có zero-width, có mojibake | |
| "Hình thái" mã (regex dạng lớp ký tự) | suy ra mẫu như `AAA-999999`, `99999999` (A=chữ,9=số), không lưu mã thật | |
| Phân phối số tiền | phân vị (quantile sketch) + tỷ lệ số tròn nghìn | cộng nhiễu Laplace tùy chọn `--dp-epsilon` |
| Phân phối ngày | khoảng và histogram theo tháng/thứ, độ lệch múi giờ | dịch toàn bộ theo 1 offset ngẫu nhiên giữ nguyên chênh lệch tương đối |
| Cột phân loại ít giá trị | tần suất | **k-ẩn danh:** giá trị xuất hiện < k (mặc định 5) bị gộp vào `__OTHER__` |
| Quan hệ khóa ngoại | phân phối số con/cha, tỷ lệ mồ côi | |
| Toán học hóa đơn | tỷ lệ hóa đơn đúng/sai theo từng mã lỗi A001–A020 (từ Module 1), phân phối số dòng, mức thuế | |
Cột bị gắn nhãn nhạy cảm (tự phát hiện theo tên + hình thái, hoặc người dùng khai báo) **chỉ** được lưu thống kê hình thái/độ dài, **không** lưu giá trị, kể cả giá trị phổ biến.

### 8.4 Sinh dữ liệu
- Mọi bộ sinh nhận `--seed`; cùng seed + profile = cùng output.
- **Tên công ty/người giả:** sinh từ bảng âm tiết tiếng Việt, giữ tỷ lệ dạng pháp lý (TNHH/CP/DNTN), tỷ lệ viết tắt (`Cty`), tỷ lệ không dấu, tỷ lệ viết hoa toàn bộ. Có **danh sách chặn**: tên giả không được trùng hoặc quá gần (`rapidfuzz` ≥ 85) bất kỳ tên thật nào đã thấy trong lúc profile (danh sách này chỉ giữ trong bộ nhớ trong lúc chạy `generate --against-real`, không lưu ra đĩa; nếu không có dữ liệu thật thì bỏ bước chặn và dựa vào kiểm tra mẫu ở §8.6).
- **MST giả:** đúng định dạng 10 số, 13 số (`10-3`) hoặc 12 số định danh cá nhân theo tỷ lệ ở profile; với MST 10/13 số luôn sinh đúng chữ số kiểm tra mod-11 (trọng số `[31,29,23,19,17,13,7,5,3]`) kèm tiền tố dành riêng cho dữ liệu giả (ví dụ `99...` cấu hình được) và kiểm tra không trùng MST thật.
- **Số tiền:** theo phân vị, đảm bảo **tính nhất quán nội bộ**: hóa đơn giả có `SLuong × DGia = ThTien`, thuế đúng, tổng đúng, chữ khớp số, *trừ* đúng tỷ lệ các hóa đơn được cố ý chèn lỗi theo mã lỗi ở profile (để dữ liệu giả cũng chứa các ca A001–A020 với tần suất giống thật).
- **Ca biên giữ lại:** dòng trùng, số âm, số tiền 0, ngày lệch múi giờ (23:xx ↔ 00:xx), ký tự Unicode lỗi (NFD, zero-width, mojibake theo đúng tỷ lệ), tên rất dài, trường rỗng, hóa đơn thay thế/điều chỉnh với quan hệ nhất quán.
- **Toàn vẹn quan hệ:** khóa ngoại sinh sau khóa cha; phân phối số con giống thật.
- **Đầu ra theo loại:**
  - `shadow generate invoices`: thư mục XML (đủ các biến thể vendor đã thấy ở profile, đúng tỷ lệ) + Excel công nợ/booking tương ứng, các file Excel **đối soát được với XML giả** (để demo Module 2 chạy end-to-end).
  - `shadow generate excel`: file Excel theo profile cột đã dùng.
  - `shadow generate sql`: DB `shadow.db` (SQLite hoặc DuckDB) + `schema.sql`; hỗ trợ nguồn `.db/.sqlite/.duckdb/.parquet/.csv/.sql`.
- **Dấu hiệu "đây là dữ liệu giả" bắt buộc** trong mọi output: bình luận XML đầu file, thuộc tính tùy chỉnh trong `.xlsx`, bảng `__shadow_manifest__` trong DB, và `shadow.manifest.json` (chứa seed, hash cấu hình profile, `is_synthetic: true`, số dòng). MCP chế độ `--shadow-only` dựa vào manifest này.

### 8.5 Đảm bảo chất lượng thống kê (`shadow verify fidelity`)
So sánh profile gốc với dữ liệu giả: kiểm định KS cho phân phối số/ngày, chênh lệch tỷ lệ null/trùng/âm < ngưỡng cấu hình, phân phối độ dài, tỷ lệ mỗi mã lỗi audit. In bảng đạt/không đạt. Không đạt thì lệnh thoát mã khác 0.

### 8.6 Kiểm tra rò rỉ (`shadow verify leak`) — bắt buộc chạy được và nằm trong CI
Đầu vào: dữ liệu thật (cục bộ) + dữ liệu giả. Kiểm tra:
1. Không có giá trị thô nào của cột nhạy cảm xuất hiện trong dữ liệu giả (so khớp chính xác sau chuẩn hóa).
2. Không có chuỗi con chung ≥ 8 ký tự giữa giá trị nhạy cảm thật và giả (n-gram).
3. Không có MST thật nào trong dữ liệu giả.
4. `profile.json` chứa không quá ngưỡng giá trị rời rạc, và không có chuỗi nào trùng giá trị thật ngoài tên cấu trúc.
5. Tổ hợp bộ ba (cột phân loại, tháng, khoảng số tiền) không tạo nhóm có kích thước < k (re-identification).
Kết quả: báo cáo đạt/không đạt; **không đạt thì lệnh thoát mã ≠ 0 và từ chối ghi `examples/`**.
Có thêm test tự động dùng dữ liệu thật *tổng hợp giả lập* chứa "giá trị mồi" (canary) để chứng minh bộ kiểm tra bắt được rò rỉ.

---

## 9. MODULE 4 — CLI VÀ MCP SERVER

### 9.1 CLI (`vninv`)
```
vninv parse   <path...> [--out DIR] [--format xlsx,json,md] [--workers N] [--verify-signature] [--strict]
vninv audit   <path...> [--out DIR] [--config tolerance.yaml] [--fail-on error|warn|never]
vninv recon   --a <src> --b <src> [--profile-a P.yaml] [--profile-b P.yaml] [--out DIR] [--config C.yaml] [--review-sheet]
vninv recon apply-review <report.xlsx> --out DIR
vninv profile inspect <excel> [--write-profile out.yaml]
vninv shadow  profile  <real_source> --out profile.json [--k 5] [--dp-epsilon E] [--alias-columns]
vninv shadow  generate invoices|excel|sql --profile profile.json --rows N --seed S --out DIR
vninv shadow  verify fidelity|leak ...
vninv mcp     [--roots DIR...] [--shadow-only] [--redact strict|partial|off] [--read-only]
vninv doctor                      # kiểm tra môi trường, phiên bản thư viện, encoding console
vninv init                        # tạo cấu hình mẫu, .gitignore an toàn
vninv --version
```
- Lệnh "một phát ăn ngay" cho người dùng quy trình §2: `vninv recon --a ./xml_hoa_don --b ./bang_chuan.xlsx --out ./ket_qua`.
- Thoát mã: `0` thành công; `1` có finding vượt ngưỡng `--fail-on`; `2` sai cách dùng; `3` lỗi đầu vào (không đọc được); `4` lỗi nội bộ.
- Tiến trình bằng `rich` (thanh tiến độ, bảng tóm tắt tiếng Việt). Cờ `--lang vi|en`, `--json` (chỉ in JSON, cho script).
- Windows: ép UTF-8 console an toàn; thông báo thân thiện khi file đang mở trong Excel (`PermissionError`); hỗ trợ đường dẫn dài.
- Không chạy ngầm ghi đè: nếu thư mục `--out` có sẵn kết quả, tạo thư mục con theo thời gian trừ khi có `--overwrite`.

### 9.2 MCP server (stdio)
Công cụ (tool) — tên giữ đúng như dưới, schema JSON chặt, mô tả tiếng Anh rõ ràng cho model:
| Tool | Đầu vào chính | Đầu ra |
|------|---------------|--------|
| `parse_einvoice_dir` | `path`, `recursive`, `limit`, `fields?` | tóm tắt + danh sách hóa đơn (đã redact theo chế độ), thống kê vendor/lỗi parse |
| `audit_invoice_math` | `path` hoặc `invoice_ids`, `config?` | danh sách finding + thống kê theo mã lỗi |
| `reconcile_excel_xml` | `a`, `b`, `profile_a?`, `profile_b?`, `config?` | tóm tắt xanh/vàng/đỏ, tổng tiền, top N dòng mỗi màu, đường dẫn báo cáo xlsx |
| `generate_shadow_data` | `source`, `kind`, `rows`, `seed`, `out` | đường dẫn dữ liệu giả + báo cáo verify |
| `explain_difference` | `run_id` | kết quả §7.9 |
| `profile_excel` | `path` | các sheet, dòng tiêu đề, ánh xạ cột gợi ý |
| `list_findings` | `run_id`, `severity?`, `code?`, `page` | phân trang |
| `get_run_summary` | `run_id` | tóm tắt 1 lần chạy |
Tài nguyên (resource): `vninv://runs/{id}/summary`, `vninv://schema/invoice`, `vninv://errors` (danh mục mã lỗi). Prompt mẫu: "audit công nợ tháng", "đối soát hóa đơn với bảng chuẩn".

**Ràng buộc an toàn của MCP (khác biệt chính của dự án):**
1. **Sandbox đường dẫn:** chỉ đọc/ghi trong `--roots` (mặc định thư mục hiện tại); chuẩn hóa và từ chối symlink thoát root, `..`, đường dẫn UNC không được liệt kê.
2. **Redact theo chế độ** vì kết quả trả về sẽ được gửi tới mô hình AI (có thể trên đám mây):
   - `strict` (mặc định khi dữ liệu không phải shadow): trả về chỉ số tổng hợp + định danh đã che (MST che giữa, tên rút gọn, ref dạng `row#`), không trả mô tả dòng hàng, không trả địa chỉ/email/điện thoại/tài khoản.
   - `partial`: thêm tên đã che một phần, số tiền đầy đủ.
   - `off`: chỉ cho phép khi **toàn bộ** nguồn có manifest `is_synthetic: true` hoặc người dùng đặt cờ `--i-understand-data-leaves-machine`.
3. `--shadow-only`: máy chủ từ chối mọi đường dẫn không có manifest shadow hợp lệ. Dùng cho kịch bản "AI chỉ chạm shadow.db".
4. `--read-only`: không ghi file; tool nào cần ghi báo lỗi rõ.
5. Giới hạn kích thước phản hồi (mặc định 200 KB, cắt bớt có cờ `truncated: true` và con trỏ phân trang), giới hạn thời gian/tool, giới hạn số dòng.
6. **Chống prompt injection qua dữ liệu:** mọi chuỗi lấy từ file (tên, mô tả, ghi chú) được trả về trong trường dữ liệu có gắn nhãn là *dữ liệu không đáng tin* và không bao giờ nằm trong trường mô tả/hướng dẫn của tool. Test có fixture chứa chuỗi kiểu "ignore previous instructions".
7. Không có tool thực thi lệnh hệ thống, không truy cập mạng, không đọc ngoài roots.
8. Nhật ký MCP không chứa dữ liệu nghiệp vụ (chỉ tên tool, thời lượng, kích thước, mã lỗi).
- Cung cấp `docs/MCP_SETUP.md` với cấu hình mẫu cho Claude Desktop/Antigravity/Cursor (JSON), chạy được trên Windows.

---

## 10. BẢO MẬT VÀ QUYỀN RIÊNG TƯ

1. **XML an toàn (`xml_safe.py`):** từ chối mọi `DOCTYPE`/entity (quét trước bằng regex byte-level), `lxml` parser với `resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False`, giới hạn độ sâu và kích thước (mặc định 50 MB/file). Chặn XXE, billion laughs, quadratic blowup. Có fixture tấn công trong test.
2. **Zip an toàn:** như §6.1.
3. **Không mạng:** không import `requests/urllib` ở runtime; CI chạy test với `pytest-socket --disable-socket`.
4. **Chống công thức độc trong Excel:** mọi chuỗi bắt đầu bằng `= + - @ \t \r` được tiền tố `'` hoặc ghi dạng chuỗi tường minh trong `safe_cell()`. Test có fixture `=HYPERLINK(...)`, `=cmd|...`.
5. **Nhật ký không rò rỉ:** mặc định không log giá trị nghiệp vụ; cờ `--verbose-unsafe` mới log, in cảnh báo đỏ.
6. **Không telemetry, không tự cập nhật.**
7. **Chuỗi cung ứng:** ghim phiên bản phụ thuộc (lockfile), `pip-audit` trong CI, không phụ thuộc gói ít người dùng.
8. **`.gitignore` an toàn** do `vninv init` tạo: `.env`, `*.db`, `*.sqlite`, `*.duckdb`, `*.csv`, `*.xlsx`, `*.xls`, `*.xml` ngoài `tests/fixtures/synthetic` và `examples/`, `real_data/`, `browser_profile/`, `profile.json` chưa verify. Thêm hook `pre-commit` quét file staged tìm MST/chuỗi giống dữ liệu thật và chặn commit.
9. `SECURITY.md`: cách báo lỗ hổng, phạm vi, mô hình đe dọa tóm tắt.
10. Tài liệu `docs/PRIVACY_MODEL.md` nêu rõ giả định, giới hạn của shadow (không phải đảm bảo vi sai chặt trừ khi bật DP) và quy trình khuyến nghị trước khi công khai dữ liệu giả.

---

## 11. CHIẾN LƯỢC KIỂM THỬ

| Loại | Nội dung | Tiêu chí |
|------|----------|----------|
| Unit | `money`, `text`, `numwords_vi`, `dates`, từng quy tắc A001–A020, từng bộ trích xuất, từng công thức điểm | Coverage ≥ 90% cho `core/`, `audit/`, `recon/` |
| Property (`hypothesis`) | Round-trip parse tiền; `fold_diacritics` idempotent; kết quả đối soát **bất biến theo hoán vị dòng**; tổng Decimal = tổng Excel mở lại; `to_words` ↔ `parse_words` | Không phản ví dụ sau ≥ 500 ví dụ/thuộc tính |
| Mutation-injection | Với mỗi hóa đơn sạch, chèn đúng 1 lỗi theo mã Axxx; khẳng định audit báo **đúng mã đó và không báo mã khác** | 100% mã lỗi có test |
| Golden (`syrupy`) | JSON audit + bảng tóm tắt đối soát cho bộ fixture cố định | Thay đổi golden phải có lý do trong PR |
| Fixture XML | Mỗi biến thể vendor, có mã/không mã CQT, thay thế/điều chỉnh, nhiều thuế suất, KCT/KKKNT, ngoại tệ, chiết khấu/khuyến mại, thẻ lạ, namespace, BOM, encoding lạ, file hỏng | Bộ `real_sanitized/` (từ §3) + `synthetic/` |
| Bảo mật | XXE, billion laughs, zip bomb, zip-slip, công thức độc Excel, prompt-injection trong dữ liệu | Tất cả bị chặn |
| Shadow | Fidelity (KS), leak (canary), manifest bắt buộc, tái lập theo seed | §8.5, §8.6 |
| E2E | Pipeline thật: XML giả + Excel giả → `recon` → báo cáo → `apply-review`; MCP end-to-end bằng client MCP thử nghiệm qua stdio | Chạy trên Windows + Linux |
| Hiệu năng | 5.000 hóa đơn parse+audit; đối soát 5.000×5.000 dòng | Mục tiêu tham chiếu trên laptop phổ thông: parse+audit ≤ 60s, recon ≤ 120s, RAM ≤ 1 GB `[đo và ghi số thật vào docs]` |
| Tính xác định | Chạy 2 lần cùng input → output (trừ timestamp) giống từng byte | Tự động trong CI |
CI (`.github/workflows/ci.yml`): ma trận `windows-latest` + `ubuntu-latest` × Python 3.11/3.12/3.13; chạy `ruff`, `mypy --strict`, `pytest --cov`, `pip-audit`, build wheel, smoke test CLI và MCP.

---

## 12. TÀI LIỆU VÀ DEMO (BẮT BUỘC GIAO NỘP)

- `README.md` (tiếng Việt) và `README.en.md`: vấn đề giải quyết, ảnh/GIF kết quả, cài đặt trong 3 dòng, ví dụ lệnh, giới hạn đã biết.
- `docs/`: ARCHITECTURE, FIELD_MAP, ERROR_CODES (mỗi mã có ví dụ XML gây lỗi + cách sửa), PROFILE_GUIDE (cách viết/sửa profile cột), PRIVACY_MODEL, MCP_SETUP, DEMO_SCRIPT (kịch bản quay clip 60 giây: 1) chạy `shadow generate` ra 500 dòng, 2) `recon` ra báo cáo 3 màu, 3) hỏi AI qua MCP trên shadow, 4) chạy lại đúng script trên dữ liệu thật offline), DECISIONS, PROGRESS.
- `examples/shadow_demo/`: bộ 500 dòng XML + Excel giả **đã qua `shadow verify leak`**, kèm kết quả mẫu.
- Release: `pyproject.toml` đóng gói được (`pipx install` chạy được), `CHANGELOG.md` theo Keep a Changelog, phiên bản SemVer, nhãn Python versions.

---

## 13. MILESTONES (TẤT CẢ BẮT BUỘC, LÀM TUẦN TỰ, MỖI CÁI CÓ TIÊU CHÍ XONG)

| # | Nội dung | Tiêu chí xong |
|---|----------|---------------|
| M0 | Khung repo, CI, lint/type, `AGENTS.md/PROGRESS.md/DECISIONS.md`; **thu thập mẫu XML thật** (§3) và **mẫu Excel thật** (4 loại nguồn §2) | CI xanh; fixtures có trong repo; danh sách giả định đã ghi |
| M1 | `core/`: money, text (kể cả `đ`), numwords_vi, dates, ids; model dữ liệu | Unit+property xanh, coverage ≥ 90% |
| M2 | Loader + XML an toàn + Parser + fieldmap + chữ ký cấu trúc | Parse 100% fixture; fixture tấn công bị chặn; unknown tags không làm hỏng |
| M3 | Auditor A001–A020 + báo cáo audit (xlsx/json/md) | Mutation-injection 100% mã; golden xong |
| M4 | Nguồn Excel/CSV + profile + `profile inspect` + dò tiêu đề + xử lý ô gộp/công thức chưa tính | Đọc đúng mọi fixture Excel thật; cảnh báo S001 hoạt động |
| M5 | Engine đối soát: trích khóa, blocking, scoring, gates, gán toàn cục, nhóm, thay thế/điều chỉnh | Bất biến hoán vị; không XANH khi lệch tiền; hiệu năng đạt |
| M6 | `explain_diff` + báo cáo Excel 3 màu + `--review-sheet`/`apply-review` | Công thức sống khớp Python; mở được bằng Excel và LibreOffice |
| M7 | Shadow: profiler, privacy, generator (invoices/excel/sql), fidelity, leak | Canary bị bắt; fidelity đạt; tái lập seed |
| M8 | CLI hoàn chỉnh + `doctor` + `init` + UX Windows | Mọi lệnh có `--help` tiếng Việt, test CLI e2e xanh |
| M9 | MCP server + sandbox + redact + shadow-only + chống injection | E2E qua stdio; test an toàn xanh |
| M10 | Tài liệu, demo `examples/`, clip script, đóng gói, release v1.0.0 | Checklist §14 đạt 100% |

---

## 14. CHECKLIST NGHIỆM THU CUỐI (DEFINITION OF DONE)

- [ ] Không còn `TODO`/stub/`NotImplementedError`; `grep` sạch.
- [ ] `ruff`, `mypy --strict`, `pytest` xanh trên Windows và Linux; coverage đạt.
- [ ] Không có `float` trong đường đi của tiền (có test AST quét `core/`, `audit/`, `recon/`).
- [ ] Mọi mã lỗi A001–A020, P001–P010, S001, R-* có trong `ERROR_CODES.md` kèm ví dụ.
- [ ] Chạy trên hóa đơn thật đã làm sạch của ≥ 2 vendor khác nhau thành công, hoặc ghi rõ vendor nào chưa có mẫu.
- [ ] Đối soát không bao giờ cho XANH khi lệch tiền vượt dung sai (test).
- [ ] Kết quả đối soát không phụ thuộc thứ tự dòng (test).
- [ ] `shadow verify leak` bắt được canary; `examples/` đã qua verify.
- [ ] MCP: sandbox, redact `strict` mặc định, shadow-only, chống injection đều có test.
- [ ] Không có kết nối mạng ở runtime (test socket bị tắt).
- [ ] README + docs đầy đủ; demo chạy được từ máy sạch bằng ≤ 5 lệnh.
- [ ] Hai lần chạy cùng input cho output giống nhau.
- [ ] Danh sách `[VERIFY]` còn lại được liệt kê trong `DECISIONS.md` với trạng thái (đã xác minh / chờ chủ dự án).

---

## 15. CÂU HỎI MỞ — AI BUILDER PHẢI HỎI CHỦ DỰ ÁN Ở M0

1. Mẫu XML thật theo từng nhà cung cấp (đã bỏ tên người/MST thật)?
2. Ảnh/file bố cục **mới nhất** của sheet tháng (bản cải tiến có dòng TỔNG CỘNG từng hóa đơn), bảng chuẩn, bảng kê công nợ hãng, phiếu yêu cầu xuất hóa đơn (bản đã làm sạch)?
3. Dung sai mong muốn: tiền lệch bao nhiêu VND thì coi là làm tròn, lệch ngày bao nhiêu ngày thì còn coi là khớp?
4. Dữ liệu năm cũ (ví dụ 2022) có bảng chuẩn thiếu dòng/thiếu số lượng: muốn tool báo thiếu hay cố suy ra?
5. Công ty có cho phép dữ liệu (kể cả đã che) rời máy khi dùng MCP với AI trên đám mây không? (quyết định chế độ redact mặc định)
6. Có cần xuất thêm định dạng nào ngoài xlsx/json/md (ví dụ CSV cho phần mềm kế toán)?

---

## PHỤ LỤC A — TIN NHẮN KHỞI ĐỘNG DÁN CHO AI BUILDER

> Đọc toàn bộ file `vn-invoice-mcp-SPEC.md` (v1.1). Bạn làm toàn bộ dự án theo đúng milestones M0->M10, tuyệt đối KHÔNG bỏ phần nào, KHÔNG để stub/TODO. Thực hiện tuần tự từng milestone một (chỉ sang milestone tiếp theo khi toàn bộ `ruff`, `mypy --strict`, `pytest` đều xanh và đã cập nhật `docs/PROGRESS.md` + `docs/DECISIONS.md` + commit rõ ràng). Bắt đầu bằng M0: tạo khung repo, `AGENTS.md`, `docs/PROGRESS.md`, `docs/DECISIONS.md`, rồi hỏi tôi 6 câu hỏi ở mục 15 và xin file mẫu. Sau mỗi milestone chạy đủ lint/type/test, cập nhật `PROGRESS.md` (milestone nào xong, lệnh chạy test, việc kế tiếp), commit rõ ràng. Nếu phiên chat này bị gián đoạn, phiên sau chỉ cần đọc `AGENTS.md` và `docs/PROGRESS.md` để làm tiếp. Mọi chỗ đánh dấu `[VERIFY]` phải đối chiếu với file thật hoặc văn bản chính thức, không đoán.

## PHỤ LỤC B — QUY ƯỚC CODE

- `from __future__ import annotations`; type hint đầy đủ; `mypy --strict` sạch.
- Hàm thuần cho mọi logic nghiệp vụ; I/O chỉ ở `loader`, `sources`, `report_*`, `cli`, `mcp_server`.
- Lỗi nghiệp vụ là dữ liệu (`Finding`), không phải exception; exception chỉ cho lỗi lập trình/môi trường.
- Mọi thông báo người dùng có bản `vi` và `en` trong một bảng thông điệp duy nhất.
- Không `print` rải rác; dùng lớp output của CLI. Không biến toàn cục có trạng thái.
- Commit theo Conventional Commits; PR nhỏ theo milestone.
