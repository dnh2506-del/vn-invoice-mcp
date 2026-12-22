"""Real subprocess `stdio` E2E tests for `vninv mcp` (zero sockets, strict UTF-8)."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from mcp.types import LATEST_PROTOCOL_VERSION

REPO_ROOT = Path(__file__).resolve().parents[2]
SYNTH_XML_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "xml"
SYNTH_EXCEL_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "excel"
EXPECTED_TOOLS: frozenset[str] = frozenset(
    {
        "parse_einvoice_dir",
        "audit_invoice_math",
        "reconcile_excel_xml",
        "reconcile_three_way",
        "reconcile_cnb_payroll",
        "export_accounting_sheet",
        "generate_shadow_data",
        "explain_difference",
        "profile_excel",
        "list_findings",
        "get_run_summary",
    }
)
WRITABLE_TOOLS: frozenset[str] = frozenset(
    {
        "reconcile_excel_xml",
        "reconcile_three_way",
        "reconcile_cnb_payroll",
        "export_accounting_sheet",
        "generate_shadow_data",
    }
)
EXPECTED_PROMPTS: frozenset[str] = frozenset(
    {
        "audit công nợ tháng",
        "đối soát hóa đơn với bảng chuẩn",
    }
)


def _copy_sample_workspace(base: Path) -> tuple[Path, Path]:
    xml_dir = base / "xml"
    xml_dir.mkdir(parents=True, exist_ok=True)
    xml_files = sorted(SYNTH_XML_DIR.glob("*.xml"))[:2]
    assert len(xml_files) == 2
    for src in xml_files:
        shutil.copy2(src, xml_dir / src.name)
    table_xlsx = base / "02_standard_table_clean.xlsx"
    shutil.copy2(SYNTH_EXCEL_DIR / "02_standard_table_clean.xlsx", table_xlsx)
    return xml_dir, table_xlsx


class _StdioMcpClient:
    """Binary-mode subprocess MCP client enforcing strict UTF-8 JSON-RPC and draining stderr."""

    def __init__(self, args: list[str], *, env: dict[str, str]) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "vn_invoice_mcp", *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            env=env,
        )
        self._stdout_queue: queue.Queue[bytes | None] = queue.Queue()
        self._stderr_chunks: list[bytes] = []
        self._next_id = 1
        self._stdout_raw_lines: list[bytes] = []

        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        assert self._proc.stdout is not None
        try:
            for raw_line in iter(self._proc.stdout.readline, b""):
                self._stdout_queue.put(raw_line)
        finally:
            self._stdout_queue.put(None)

    def _drain_stderr(self) -> None:
        assert self._proc.stderr is not None
        while chunk := self._proc.stderr.read(4096):
            self._stderr_chunks.append(chunk)

    def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        assert self._proc.stdin is not None
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        wire = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        self._proc.stdin.write(wire)
        self._proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self._proc.stdin is not None
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        wire = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        self._proc.stdin.write(wire)
        self._proc.stdin.flush()

        while True:
            try:
                raw_line = self._stdout_queue.get(timeout=20)
            except queue.Empty as exc:
                raise AssertionError(f"Timed out waiting for response to {method}") from exc
            if raw_line is None:
                stderr_preview = b"".join(self._stderr_chunks).decode("utf-8", errors="replace")
                raise AssertionError(
                    f"Server stdout closed early while waiting for {method}. "
                    f"stderr={stderr_preview!r}"
                )
            stripped = raw_line.strip()
            if not stripped:
                continue
            self._stdout_raw_lines.append(stripped)
            text = stripped.decode("utf-8", errors="strict")
            assert "\x1b" not in text, f"ANSI escape leaked on stdout: {text!r}"
            payload = json.loads(text)
            assert isinstance(payload, dict)
            if payload.get("id") == req_id:
                return payload

    def close(self) -> tuple[int, str, str]:
        if self._proc.stdin is not None and not self._proc.stdin.closed:
            self._proc.stdin.close()
        returncode = self._proc.wait(timeout=15)
        self._stdout_thread.join(timeout=5)
        self._stderr_thread.join(timeout=5)
        stdout_text = b"\n".join(self._stdout_raw_lines).decode("utf-8", errors="strict")
        stderr_text = b"".join(self._stderr_chunks).decode("utf-8", errors="strict")
        return returncode, stdout_text, stderr_text


def _tool_payload(response: dict[str, Any]) -> dict[str, Any]:
    result = response["result"]
    content_text = result["content"][0]["text"]
    parsed = json.loads(content_text)
    assert isinstance(parsed, dict)
    return parsed


@pytest.mark.e2e
def test_mcp_stdio_full_protocol_cp1252_windows_utf8(tmp_path: Path) -> None:
    """Full subprocess stdio E2E under PYTHONUTF8=0 + cp1252 with strict UTF-8 stdout checks."""
    root = tmp_path / "workspace"
    xml_dir, table_xlsx = _copy_sample_workspace(root)

    env = dict(os.environ)
    env["PYTHONUTF8"] = "0"
    env["PYTHONIOENCODING"] = "cp1252"

    client = _StdioMcpClient(
        ["mcp", "--roots", str(root), "--redact", "strict"],
        env=env,
    )
    try:
        init_res = client.request(
            "initialize",
            {
                "protocolVersion": LATEST_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pytest-e2e", "version": "1.0.0"},
            },
        )
        assert "result" in init_res
        assert init_res["result"]["serverInfo"]["name"] == "vn-invoice-mcp"
        client.send_notification("notifications/initialized")

        # 8 tools + explicit 4 camelCase boolean annotations.
        tools_res = client.request("tools/list")
        tools = tools_res["result"]["tools"]
        by_name = {t["name"]: t for t in tools}
        assert set(by_name) == EXPECTED_TOOLS
        for name, spec in by_name.items():
            ann = spec["annotations"]
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                assert key in ann and isinstance(ann[key], bool)
            expected_ro = name not in WRITABLE_TOOLS
            assert ann["readOnlyHint"] is expected_ro
            assert ann["destructiveHint"] is False
            assert ann["idempotentHint"] is True
            assert ann["openWorldHint"] is False

        # 3 resources (2 static + 1 template).
        res_list = client.request("resources/list")
        static_uris = {item["uri"] for item in res_list["result"]["resources"]}
        assert {"vninv://schema/invoice", "vninv://errors"}.issubset(static_uris)
        tmpl_list = client.request("resources/templates/list")
        tmpl_uris = {item["uriTemplate"] for item in tmpl_list["result"]["resourceTemplates"]}
        assert "vninv://runs/{id}/summary" in tmpl_uris

        schema_res = client.request("resources/read", {"uri": "vninv://schema/invoice"})
        schema_json = json.loads(schema_res["result"]["contents"][0]["text"])
        assert "properties" in schema_json

        errors_res = client.request("resources/read", {"uri": "vninv://errors"})
        errors_json = json.loads(errors_res["result"]["contents"][0]["text"])
        errors_blob = json.dumps(errors_json, ensure_ascii=False)
        assert "A001" in errors_blob
        assert "S001" in errors_blob
        assert "E_BAD_ARGUMENT" in errors_blob

        # 2 Vietnamese prompt templates.
        prompts_list = client.request("prompts/list")
        prompt_names = {p["name"] for p in prompts_list["result"]["prompts"]}
        assert prompt_names == EXPECTED_PROMPTS

        p_audit = client.request(
            "prompts/get",
            {
                "name": "audit công nợ tháng",
                "arguments": {"month": "2026-05", "path": str(xml_dir)},
            },
        )
        assert "2026-05" in p_audit["result"]["messages"][0]["content"]["text"]

        p_recon = client.request(
            "prompts/get",
            {
                "name": "đối soát hóa đơn với bảng chuẩn",
                "arguments": {
                    "xml_path": str(xml_dir),
                    "standard_table_path": str(table_xlsx),
                },
            },
        )
        assert "đối soát" in p_recon["result"]["messages"][0]["content"]["text"].lower()

        # Tool chain: parse_einvoice_dir -> get_run_summary -> resource summary -> audit XOR.
        parse_res = client.request(
            "tools/call",
            {"name": "parse_einvoice_dir", "arguments": {"path": str(xml_dir)}},
        )
        assert parse_res["result"]["isError"] is False
        parse_payload = _tool_payload(parse_res)
        run_id = parse_payload["data"]["run_id"]
        assert isinstance(run_id, str) and len(run_id) == 22

        summary_res = client.request(
            "tools/call",
            {"name": "get_run_summary", "arguments": {"run_id": run_id}},
        )
        assert summary_res["result"]["isError"] is False
        assert _tool_payload(summary_res)["data"]["run_id"] == run_id

        run_uri_res = client.request(
            "resources/read",
            {"uri": f"vninv://runs/{run_id}/summary"},
        )
        run_uri_json = json.loads(run_uri_res["result"]["contents"][0]["text"])
        assert run_uri_json["data"]["run_id"] == run_id

        # Valid XOR: run_id only (no path).
        audit_ok = client.request(
            "tools/call",
            {"name": "audit_invoice_math", "arguments": {"run_id": run_id}},
        )
        assert audit_ok["result"]["isError"] is False

        # Invalid XOR: both path and run_id.
        audit_both = client.request(
            "tools/call",
            {
                "name": "audit_invoice_math",
                "arguments": {"path": str(xml_dir), "run_id": run_id},
            },
        )
        assert audit_both["result"]["isError"] is True
        both_payload = _tool_payload(audit_both)
        assert both_payload["error"] is True
        assert both_payload["code"] == "E_BAD_ARGUMENT"

        # Invalid XOR: neither path nor run_id.
        audit_none = client.request(
            "tools/call",
            {"name": "audit_invoice_math", "arguments": {}},
        )
        assert audit_none["result"]["isError"] is True
        none_payload = _tool_payload(audit_none)
        assert none_payload["error"] is True
        assert none_payload["code"] == "E_BAD_ARGUMENT"

        # ValidationError with canary must NOT reflect canary on stdout or stderr.
        canary = "CANARY_E2E_VAL_9911"
        bad_type_res = client.request(
            "tools/call",
            {
                "name": "parse_einvoice_dir",
                "arguments": {"path": str(xml_dir), "page": canary},
            },
        )
        assert bad_type_res["result"]["isError"] is True
        bad_type_payload = _tool_payload(bad_type_res)
        assert bad_type_payload["error"] is True
        assert bad_type_payload["code"] == "E_BAD_ARGUMENT"
    finally:
        returncode, stdout_text, stderr_text = client.close()

    assert returncode == 0
    assert canary not in stdout_text
    assert canary not in stderr_text
    assert "\x1b[" not in stdout_text
    assert "\x1b[" not in stderr_text

    # Audit log JSON lines on stderr carry exact schema and int duration_ms.
    audit_entries: list[dict[str, Any]] = []
    for line in stderr_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        entry = json.loads(stripped)
        if isinstance(entry, dict) and "tool_name" in entry:
            audit_entries.append(entry)
    assert len(audit_entries) >= 6
    expected_keys = {"tool_name", "duration_ms", "response_bytes", "truncated", "error_code"}
    for entry in audit_entries:
        assert set(entry) == expected_keys
        assert isinstance(entry["duration_ms"], int)
        assert isinstance(entry["response_bytes"], int)
        assert isinstance(entry["truncated"], bool)


@pytest.mark.e2e
def test_mcp_stdio_read_only_blocks_generate_shadow_data(tmp_path: Path) -> None:
    """Under `--read-only`, `generate_shadow_data` returns `E_READ_ONLY` and writes nothing."""
    root = tmp_path / "ro_workspace"
    xml_dir, _ = _copy_sample_workspace(root)
    shadow_out = root / "should_not_exist"

    client = _StdioMcpClient(
        ["mcp", "--roots", str(root), "--read-only"],
        env=dict(os.environ),
    )
    try:
        init_res = client.request(
            "initialize",
            {
                "protocolVersion": LATEST_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pytest-e2e-ro", "version": "1.0.0"},
            },
        )
        assert "result" in init_res
        client.send_notification("notifications/initialized")

        gen_res = client.request(
            "tools/call",
            {
                "name": "generate_shadow_data",
                "arguments": {
                    "source": str(xml_dir),
                    "kind": "invoices",
                    "rows": 3,
                    "seed": 42,
                    "out": str(shadow_out),
                },
            },
        )
        assert gen_res["result"]["isError"] is True
        gen_payload = _tool_payload(gen_res)
        assert gen_payload["error"] is True
        assert gen_payload["code"] == "E_READ_ONLY"
    finally:
        returncode, stdout_text, stderr_text = client.close()

    assert returncode == 0
    assert not shadow_out.exists()
    assert "\x1b[" not in stdout_text
    assert "\x1b[" not in stderr_text


@pytest.mark.e2e
def test_mcp_stdio_invalid_root_exits_2_cleanly() -> None:
    """Fail-closed CLI startup via subprocess returns exit code 2 with 0 bytes on stdout."""
    proc = subprocess.run(
        [sys.executable, "-m", "vn_invoice_mcp", "mcp", "--roots", "C:\\"],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 2
    assert proc.stdout == b""
    assert proc.stderr.strip() != b""
    assert b"\x1b[" not in proc.stderr
