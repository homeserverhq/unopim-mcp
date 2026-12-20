"""End-to-end test harness for the UnoPim MCP Server.

Every test runs unconditionally. Tests use only MCP tools through Streamable
HTTP and print a Markdown report to stdout.
"""

import asyncio
import json
import os
import sys
import time
import uuid
from typing import Any

import httpx
from toon_mcp import toon_to_json

MCP_SERVER_PORT = os.environ.get("MCP_SERVER_PORT", "9295")
API_KEY = os.environ.get("API_KEY", "")
MCP_URL = os.environ.get("MCP_URL", f"http://localhost:{MCP_SERVER_PORT}/mcp")
MCP_HEADERS = {"Authorization": f"Bearer {API_KEY}"}

rid = uuid.uuid4().hex[:8]
prefix = f"t{rid}_"
results: list[dict[str, Any]] = []
store: dict[str, Any] = {}


class MCPSession:
    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.base_headers = {
            **headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.session_headers = dict(self.base_headers)
        self.client = httpx.AsyncClient(timeout=120.0)
        self._request_id = 0

    async def __aenter__(self):
        await self._initialize()
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def _parse_sse(body: str) -> list[dict]:
        messages: list[dict] = []
        data_buf: list[str] = []
        for line in body.splitlines():
            if line.startswith("data: "):
                data_buf.append(line[6:])
            elif line.startswith("data:"):
                data_buf.append(line[5:])
            elif line == "" and data_buf:
                try:
                    messages.append(json.loads("".join(data_buf)))
                except json.JSONDecodeError:
                    pass
                data_buf = []
        if data_buf:
            try:
                messages.append(json.loads("".join(data_buf)))
            except json.JSONDecodeError:
                pass
        return messages

    async def _send_notification(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(self.url, headers=self.session_headers, json=payload)
        if response.status_code not in (200, 202):
            response.raise_for_status()

    async def _send(self, method: str, params: dict | None = None) -> dict:
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(self.url, headers=self.session_headers, json=payload)
        if response.status_code == 202:
            return {}
        response.raise_for_status()
        sid = response.headers.get("mcp-session-id")
        if sid:
            self.session_headers = {**self.base_headers, "mcp-session-id": sid}
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            messages = self._parse_sse(response.text)
            data = messages[0] if messages else {}
        else:
            data = response.json()
        if isinstance(data, list):
            data = data[0]
        if isinstance(data, dict) and "error" in data:
            raise Exception(f"JSON-RPC error: {data['error']}")
        return data.get("result", {})

    async def _initialize(self) -> dict:
        result = await self._send("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "unopim-test-runner", "version": "1.0"},
        })
        await self._send_notification("notifications/initialized")
        return result

    async def list_tools(self) -> list[dict]:
        result = await self._send("tools/list")
        return result.get("tools", result)

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        params = {"name": name}
        if arguments:
            params["arguments"] = arguments
        return await self._send("tools/call", params)


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def is_error(result: dict[str, Any]) -> str | None:
    if "error" in result:
        err = result["error"]
        return err.get("message", str(err))
    if result.get("isError"):
        for c in result.get("content", []):
            if c.get("type") == "text":
                txt = c["text"]
                if txt.startswith("Error calling tool"):
                    return txt.split(":", 1)[1].strip() if ":" in txt else txt
                return txt
    return None


def extract_content(result: dict[str, Any]) -> Any:
    if result.get("isError"):
        return {}
    for c in result.get("content", []):
        if c.get("type") == "text":
            try:
                return json.loads(c["text"])
            except json.JSONDecodeError:
                return c["text"]
    return result.get("_meta", {})


def list_items(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return data if isinstance(data, list) else []
    raw = data.get("items")
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        parsed = toon_to_json(raw)
        if isinstance(parsed, list):
            return parsed
    return []


def as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


async def run_test(session: MCPSession, label: str, tool: str, params: dict | None = None,
                   expect_error: str | None = None, contains: str | None = None) -> bool:
    await asyncio.sleep(0.65)
    params = params or {}
    result = await session.call_tool(tool, params)
    err = is_error(result)
    if expect_error:
        if err and expect_error.lower() in err.lower():
            results.append({"label": label, "tool": tool, "status": "PASSED", "data": {"error": err}})
            log(f"  PASS {label}")
            return True
        results.append({"label": label, "tool": tool, "status": "FAILED",
                        "reason": f"Expected error containing {expect_error!r}, got {err!r}"})
        log(f"  FAIL {label} (expected error)")
        return False
    if err:
        results.append({"label": label, "tool": tool, "status": "FAILED", "reason": err})
        log(f"  FAIL {label}: {err}")
        return False
    data = extract_content(result)
    if contains is not None and contains not in as_text(data):
        results.append({"label": label, "tool": tool, "status": "FAILED",
                        "reason": f"Response did not contain {contains!r}"})
        log(f"  FAIL {label} (missing expected value)")
        return False
    results.append({"label": label, "tool": tool, "status": "PASSED", "data": data})
    log(f"  PASS {label}")
    return True


async def run_list(session: MCPSession, label: str, tool: str, params: dict | None = None,
                   min_count: int | None = None, exact_count: int | None = None) -> list[dict[str, Any]]:
    await asyncio.sleep(0.65)
    params = params or {}
    result = await session.call_tool(tool, params)
    err = is_error(result)
    if err:
        results.append({"label": label, "tool": tool, "status": "FAILED", "reason": err})
        log(f"  FAIL {label}: {err}")
        return []
    data = extract_content(result)
    items = list_items(data)
    if min_count is not None and len(items) < min_count:
        results.append({"label": label, "tool": tool, "status": "FAILED",
                        "reason": f"Expected at least {min_count} items, got {len(items)}"})
        log(f"  FAIL {label} (count {len(items)})")
        return items
    if exact_count is not None and len(items) != exact_count:
        results.append({"label": label, "tool": tool, "status": "FAILED",
                        "reason": f"Expected exactly {exact_count} items, got {len(items)}"})
        log(f"  FAIL {label} (count {len(items)})")
        return items
    results.append({"label": label, "tool": tool, "status": "PASSED", "data": {"count": len(items)}})
    log(f"  PASS {label} ({len(items)} items)")
    return items


def labels(value: str, locale: str = "en_US") -> list[dict[str, str]]:
    return [{"locale": locale, "value": value}]


async def main():
    print("# Test Report — UnoPim MCP Server")
    print(f"\n**Date**: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}")
    print(f"**Server**: {MCP_URL}")
    print(f"**Run ID**: {rid}\n")

    async with MCPSession(MCP_URL, MCP_HEADERS) as session:
        log("\n=== Phase 0: Session Init & Tool Discovery ===")
        tools = await session.list_tools()
        names = sorted(t["name"] for t in tools)
        results.append({"label": "discovery", "tool": "tools/list", "status": "PASSED", "data": {"count": len(names)}})
        log(f"Discovered {len(names)} tools")

        log("\n=== Phase 1: Reference Reads ===")
        await run_list(session, "R1 list_all_locales all", "list_all_locales", min_count=200)
        await run_list(session, "R2 list_all_locales limit", "list_all_locales", {"limit": 3}, exact_count=3)
        await run_list(session, "R2b list_all_locales cross-page limit", "list_all_locales", {"limit": 150}, exact_count=150)
        await run_test(session, "R3 get_locale_by_code", "get_locale_by_code", {"code": "en_US"})
        await run_list(session, "R4 list_all_channels", "list_all_channels", min_count=1)
        await run_test(session, "R5 get_channel_by_code", "get_channel_by_code", {"code": "default"})
        await run_list(session, "R6 list_all_currencies", "list_all_currencies", min_count=1)
        await run_test(session, "R7 get_currency_by_code", "get_currency_by_code", {"code": "USD"})
        await run_list(session, "R8 list_all_attribute_groups", "list_all_attribute_groups", min_count=1)
        await run_test(session, "R9 get_attribute_group_by_code", "get_attribute_group_by_code", {"code": "general"})
        await run_list(session, "R10 list_all_attributes", "list_all_attributes", min_count=1)
        await run_test(session, "R11 get_attribute_by_code", "get_attribute_by_code", {"code": "sku"})
        await run_list(session, "R12 list_attribute_options", "list_attribute_options", {"attribute_code": "color"}, min_count=1)
        await run_list(session, "R13 list_all_families", "list_all_families", min_count=1)
        await run_test(session, "R14 get_family_by_code", "get_family_by_code", {"code": "default"})
        await run_list(session, "R15 list_variant_structures", "list_variant_structures", {"family_code": "default"})
        await run_list(session, "R16 list_all_category_fields", "list_all_category_fields", min_count=1)
        await run_test(session, "R17 get_category_field_by_code", "get_category_field_by_code", {"code": "name"})
        await run_list(session, "R18 list_category_field_options", "list_category_field_options", {"field_code": "name"})
        await run_list(session, "R19 list_all_association_types", "list_all_association_types", min_count=1)
        await run_test(session, "R20 get_association_type_by_code", "get_association_type_by_code", {"code": "related_products"})
        await run_list(session, "R21 list_association_type_fields", "list_association_type_fields", {"type_code": "related_products"})
        await run_list(session, "R22 list_all_categories", "list_all_categories", min_count=1)
        await run_test(session, "R23 get_category_by_code", "get_category_by_code", {"code": "root"})
        await run_list(session, "R24 list_all_products", "list_all_products")
        await run_list(session, "R25 list_all_configurable_products", "list_all_configurable_products")

        log("\n=== Phase 2: Attribute Group CRUD ===")
        gcode = prefix + "grp"
        await run_test(session, "G1 create_attribute_group", "create_attribute_group", {"code": gcode, "labels": labels("Test Group")})
        await run_test(session, "G2 get_attribute_group_by_code", "get_attribute_group_by_code", {"code": gcode}, contains=gcode)
        await run_test(session, "G3 update_attribute_group", "update_attribute_group", {"code": gcode, "labels": labels("Updated Group")})
        await run_test(session, "G4 patch_attribute_group", "patch_attribute_group", {"code": gcode, "labels": labels("Patched Group")})
        await run_test(session, "G5 delete_attribute_group_by_code", "delete_attribute_group_by_code", {"code": gcode})
        await run_test(session, "G6 verify group deleted", "get_attribute_group_by_code", {"code": gcode}, expect_error="could not be found")

        log("\n=== Phase 3: Attribute and Option CRUD ===")
        acode = prefix + "attr"
        ocode = prefix + "opt"
        await run_test(session, "A1 create_attribute", "create_attribute", {"code": acode, "type": "select", "labels": labels("Test Attribute")})
        await run_test(session, "A2 get_attribute_by_code", "get_attribute_by_code", {"code": acode}, contains=acode)
        await run_test(session, "A3 update_attribute", "update_attribute", {"code": acode, "labels": labels("Updated Attribute"), "position": 2})
        await run_test(session, "A4 patch_attribute", "patch_attribute", {"code": acode, "labels": labels("Patched Attribute"), "position": 3})
        await run_test(session, "A5 create_attribute_options", "create_attribute_options", {"attribute_code": acode, "options": [{"code": ocode, "labels": labels("Option One"), "sort_order": 1}]})
        await run_list(session, "A6 list_attribute_options", "list_attribute_options", {"attribute_code": acode}, min_count=1)
        await run_test(session, "A7 update_attribute_options", "update_attribute_options", {"attribute_code": acode, "options": [{"code": ocode, "labels": labels("Option Updated"), "sort_order": 2}]})
        await run_test(session, "A8 delete_attribute_option_by_code", "delete_attribute_option_by_code", {"attribute_code": acode, "option_code": ocode})
        await run_test(session, "A9 delete_attribute_by_code", "delete_attribute_by_code", {"code": acode})
        await run_test(session, "A10 verify attribute deleted", "get_attribute_by_code", {"code": acode}, expect_error="could not be found")

        log("\n=== Phase 4: Family and Variant Structure CRUD ===")
        fcode = prefix + "fam"
        scode = prefix + "vst"
        await run_test(session, "F1 create_family", "create_family", {"code": fcode, "labels": labels("Test Family")})
        await run_test(session, "F2 get_family_by_code", "get_family_by_code", {"code": fcode}, contains=fcode)
        await run_test(session, "F3 update_family", "update_family", {"code": fcode, "labels": labels("Updated Family")})
        await run_test(session, "F4 patch_family", "patch_family", {"code": fcode, "labels": labels("Patched Family")})
        await run_test(session, "V1 create_variant_structure", "create_variant_structure", {"family_code": "default", "code": scode, "name": "Test Structure", "levels": 1, "level_1_axes": ["color"]})
        await run_test(session, "V2 get_variant_structure_by_code", "get_variant_structure_by_code", {"family_code": "default", "structure_code": scode}, contains=scode)
        await run_test(session, "V3 update_variant_structure", "update_variant_structure", {"family_code": "default", "structure_code": scode, "name": "Updated Structure", "levels": 1, "level_1_axes": ["color"]})
        await run_test(session, "V4 patch_variant_structure", "patch_variant_structure", {"family_code": "default", "structure_code": scode, "name": "Patched Structure", "levels": 1, "level_1_axes": ["color"]})
        await run_list(session, "V5 list_variant_structures", "list_variant_structures", {"family_code": "default"}, min_count=1)
        await run_test(session, "V6 delete_variant_structure_by_code", "delete_variant_structure_by_code", {"family_code": "default", "structure_code": scode})
        await run_test(session, "V7 verify variant structure deleted", "get_variant_structure_by_code", {"family_code": "default", "structure_code": scode}, expect_error="could not be found")
        await run_test(session, "F5 delete_family_by_code", "delete_family_by_code", {"code": fcode})
        await run_test(session, "F6 verify family deleted", "get_family_by_code", {"code": fcode}, expect_error="could not be found")

        log("\n=== Phase 5: Category Field and Option CRUD ===")
        cfcode = prefix + "cf"
        cfocode = prefix + "cfo"
        await run_test(session, "CF1 create_category_field", "create_category_field", {"code": cfcode, "type": "select", "labels": labels("Test Category Field")})
        await run_test(session, "CF2 get_category_field_by_code", "get_category_field_by_code", {"code": cfcode}, contains=cfcode)
        await run_test(session, "CF3 update_category_field", "update_category_field", {"code": cfcode, "labels": labels("Updated Category Field"), "section": "right"})
        await run_test(session, "CF4 patch_category_field", "patch_category_field", {"code": cfcode, "labels": labels("Patched Category Field"), "section": "left"})
        await run_test(session, "CF5 create_category_field_options", "create_category_field_options", {"field_code": cfcode, "options": [{"code": cfocode, "labels": labels("Small"), "sort_order": 1}]})
        await run_list(session, "CF6 list_category_field_options", "list_category_field_options", {"field_code": cfcode}, min_count=1)
        await run_test(session, "CF7 update_category_field_options", "update_category_field_options", {"field_code": cfcode, "options": [{"code": cfocode, "labels": labels("Medium"), "sort_order": 2}]})
        await run_test(session, "CF8 delete_category_field_option_by_code", "delete_category_field_option_by_code", {"field_code": cfcode, "option_code": cfocode})
        await run_test(session, "CF9 delete_category_field_by_code", "delete_category_field_by_code", {"code": cfcode})
        await run_test(session, "CF10 verify category field deleted", "get_category_field_by_code", {"code": cfcode}, expect_error="could not be found")

        log("\n=== Phase 6: Association Type and Field CRUD ===")
        atcode = prefix + "assoc"
        afcode = prefix + "qty"
        await run_test(session, "AT1 create_association_type", "create_association_type", {"code": atcode, "labels": labels("Test Association")})
        await run_test(session, "AT2 get_association_type_by_code", "get_association_type_by_code", {"code": atcode}, contains=atcode)
        await run_test(session, "AT3 update_association_type", "update_association_type", {"code": atcode, "labels": labels("Updated Association")})
        await run_test(session, "AT4 patch_association_type", "patch_association_type", {"code": atcode, "labels": labels("Patched Association")})
        await run_test(session, "AF1 create_association_type_field", "create_association_type_field", {"type_code": atcode, "code": afcode, "type": "text", "labels": labels("Quantity")})
        await run_list(session, "AF2 list_association_type_fields", "list_association_type_fields", {"type_code": atcode}, min_count=1)
        await run_test(session, "AF3 update_association_type_field", "update_association_type_field", {"type_code": atcode, "field_code": afcode, "labels": labels("Updated Quantity")})
        await run_test(session, "AF4 delete_association_type_field_by_code", "delete_association_type_field_by_code", {"type_code": atcode, "field_code": afcode})
        await run_test(session, "AT5 delete_association_type_by_code", "delete_association_type_by_code", {"code": atcode})
        await run_test(session, "AT6 verify association type deleted", "get_association_type_by_code", {"code": atcode}, expect_error="could not be found")

        log("\n=== Phase 7: Category CRUD ===")
        ccode = prefix + "cat"
        await run_test(session, "C1 create_category", "create_category", {"code": ccode, "names": labels("Test Category"), "parent": "root"})
        await run_test(session, "C2 get_category_by_code", "get_category_by_code", {"code": ccode}, contains=ccode)
        await run_test(session, "C3 update_category", "update_category", {"code": ccode, "names": labels("Updated Category"), "parent": "root"})
        await run_test(session, "C4 patch_category", "patch_category", {"code": ccode, "names": labels("Patched Category"), "parent": "root"})
        await run_test(session, "C5 delete_category_by_code", "delete_category_by_code", {"code": ccode})
        await run_test(session, "C6 verify category deleted", "get_category_by_code", {"code": ccode}, expect_error="could not be found")

        log("\n=== Phase 8: Product CRUD ===")
        sku = prefix + "prod"
        await run_test(session, "P1 create_product", "create_product", {"sku": sku, "family": "default", "values": [{"attribute_code": "name", "value": "Test Product", "channel": "default", "locale": "en_US"}]})
        await run_test(session, "P2 get_product_by_sku", "get_product_by_sku", {"sku": sku}, contains=sku)
        await run_test(session, "P3 update_product", "update_product", {"sku": sku, "family": "default", "status": True, "values": [{"attribute_code": "name", "value": "Updated Product", "channel": "default", "locale": "en_US"}]})
        await run_test(session, "P4 patch_product", "patch_product", {"sku": sku, "status": False})
        await run_list(session, "P5 list_all_products", "list_all_products", min_count=1)
        await run_test(session, "P6 delete_product_by_sku", "delete_product_by_sku", {"sku": sku})
        await run_test(session, "P7 verify product deleted", "get_product_by_sku", {"sku": sku}, expect_error="could not be found")

        log("\n=== Phase 9: Configurable Product CRUD ===")
        csku = prefix + "cfg"
        await run_test(session, "CP1 create_configurable_product", "create_configurable_product", {"sku": csku, "type": "configurable", "family": "default", "super_attributes": ["color"], "values": [{"attribute_code": "name", "value": "Test Configurable", "channel": "default", "locale": "en_US"}]})
        await run_test(session, "CP2 get_configurable_product_by_code", "get_configurable_product_by_code", {"code": csku}, contains=csku)
        await run_test(session, "CP3 update_configurable_product", "update_configurable_product", {"code": csku, "family": "default", "status": True, "values": [{"attribute_code": "name", "value": "Updated Configurable", "channel": "default", "locale": "en_US"}]})
        await run_test(session, "CP4 patch_configurable_product", "patch_configurable_product", {"code": csku, "status": False})
        await run_list(session, "CP5 list_all_configurable_products", "list_all_configurable_products", min_count=1)
        await run_test(session, "CP6 delete_configurable_product_by_code", "delete_configurable_product_by_code", {"code": csku})
        await run_test(session, "CP7 verify configurable deleted", "get_configurable_product_by_code", {"code": csku}, expect_error="could not be found")

        log("\n=== Phase 10: Leak Detection ===")
        leak_checks = [
            ("attribute groups", "list_all_attribute_groups", {}, "code", "delete_attribute_group_by_code"),
            ("attributes", "list_all_attributes", {}, "code", "delete_attribute_by_code"),
            ("families", "list_all_families", {}, "code", "delete_family_by_code"),
            ("category fields", "list_all_category_fields", {}, "code", "delete_category_field_by_code"),
            ("association types", "list_all_association_types", {}, "code", "delete_association_type_by_code"),
            ("categories", "list_all_categories", {}, "code", "delete_category_by_code"),
            ("products", "list_all_products", {}, "sku", "delete_product_by_sku"),
            ("configurable products", "list_all_configurable_products", {}, "code", "delete_configurable_product_by_code"),
        ]
        leaks = 0
        for kind, list_tool, list_params, key, delete_tool in leak_checks:
            items = await run_list(session, f"L scan {kind}", list_tool, list_params)
            for item in items:
                val = str(item.get(key, ""))
                if val.startswith(prefix):
                    leaks += 1
                    param = {"sku" if key == "sku" else "code": val}
                    await run_test(session, f"L cleanup {kind} {val}", delete_tool, param)
        if leaks == 0:
            results.append({"label": "LEAK no_leaks", "tool": "leak_detection", "status": "PASSED", "data": {"leaks": 0}})
            log("  PASS LEAK: no test artifacts found")
        else:
            results.append({"label": "LEAK artifacts_found", "tool": "leak_detection", "status": "FAILED", "reason": f"{leaks} leaked resources found"})
            log(f"  FAIL LEAK: {leaks} artifacts found")

        passed = sum(1 for r in results if r["status"] == "PASSED")
        failed = sum(1 for r in results if r["status"] == "FAILED")
        print(f"\n**Discovered**: {len(names)} tools")
        print("\n## Summary\n")
        print("| Status | Count |")
        print("|--------|-------|")
        print(f"| PASSED | {passed} |")
        print(f"| FAILED | {failed} |")
        if passed:
            print(f"\n## PASSED ({passed})\n")
            for r in results:
                if r["status"] == "PASSED":
                    print(f"- `{r['tool']}` — {r['label']}")
        if failed:
            print(f"\n## FAILED ({failed})\n")
            for r in results:
                if r["status"] == "FAILED":
                    print(f"### {r['label']}")
                    print(f"- **Tool**: `{r['tool']}`")
                    print(f"- **Error**: {r['reason']}\n")
        total = len(results)
        print("---")
        print(f"**Total tests:** {total} | **PASSED:** {passed} | **FAILED:** {failed}")
        print("\n**ALL TESTS PASS**" if failed == 0 else "\n**TESTS FAILING** — see above for details")


if __name__ == "__main__":
    asyncio.run(main())
