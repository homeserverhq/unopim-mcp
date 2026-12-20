import datetime as dt
import os
import re
from typing import Any
from urllib.parse import urlsplit

import httpx


COMMON_FIELDS: dict[str, set[str]] = {
    "locales": {"code", "status"},
    "currencies": {"code", "label", "status"},
    "channels": {"code", "labels", "root_category", "locales", "currencies"},
    "attribute_groups": {"code", "labels"},
    "attributes": {
        "code", "type", "is_required", "is_unique", "value_per_locale",
        "value_per_channel", "labels",
    },
    "attribute_options": {"code", "sort_order", "labels"},
    "families": {"code", "labels"},
    "variant_structures": {"code", "name", "family", "levels"},
    "category_fields": {
        "code", "type", "status", "is_required", "value_per_locale", "labels",
    },
    "category_field_options": {"code", "sort_order", "labels"},
    "association_types": {"code", "status", "labels"},
    "association_type_fields": {
        "code", "type", "status", "is_required", "value_per_locale", "labels",
    },
    "categories": {"code", "parent", "additional_data"},
    "products": {"sku", "status", "parent", "family", "type"},
}


def _filter_fields(data: Any, common_set: set[str]) -> Any:
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k in common_set}
    if isinstance(data, list):
        return [_filter_fields(item, common_set) for item in data]
    return data


def _normalize_datetime(value: str) -> str:
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$", value):
        parsed = dt.datetime.fromisoformat(value)
        parsed = parsed.astimezone(dt.timezone.utc)
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", value):
        raise ValueError(
            f"Invalid datetime: {value}. Timezone offset is required. "
            "Must use format: 2026-06-22T15:00:00-04:00"
        )
    return value


def _denormalize_datetime(value: str) -> str:
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", value):
        parsed = dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$", value):
        return value[:-1] + "+00:00"
    return value


def _denormalize_response(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: _denormalize_response(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_denormalize_response(item) for item in data]
    if isinstance(data, str):
        return _denormalize_datetime(data)
    return data


class UnoPimClient:
    """Authenticated client for the UnoPim REST API."""

    BATCH_SIZE = 100

    def __init__(self, base_url: str | None = None, public_url: str | None = None):
        self.base_url = (base_url or os.getenv("UNOPIM_BASE_URL", "")).rstrip("/")
        if not self.base_url:
            raise ValueError(
                "UnoPim URL required. Set UNOPIM_BASE_URL or pass base_url."
            )
        self.public_url = (public_url or os.getenv("UNOPIM_PUBLIC_URL", "")).rstrip("/")
        self.host_header = ""
        if self.public_url:
            parsed = urlsplit(self.public_url)
            if not parsed.scheme or not parsed.netloc:
                raise ValueError("UNOPIM_PUBLIC_URL must be an absolute URL with a hostname.")
            self.host_header = parsed.netloc

    def _get_headers(self, api_key: str | None = None) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.host_header:
            headers["Host"] = self.host_header
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _normalize_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            k: _normalize_datetime(v) if isinstance(v, str) else v
            for k, v in payload.items()
        }

    async def request(
        self,
        method: str,
        path: str,
        api_key: str | None = None,
        **kwargs: Any,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = self._get_headers(api_key)
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
            if response.status_code >= 400:
                detail = response.text
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        message = body.get("message") or body.get("error") or ""
                        errors = body.get("errors")
                        detail = message or detail
                        if errors:
                            detail = f"{detail} {errors}".strip()
                except Exception:
                    pass
                raise RuntimeError(f"UnoPim API error {response.status_code}: {detail[:1000]}")
            if response.status_code == 204:
                return {}
            if response.headers.get("content-type", "").startswith("application/json"):
                return _denormalize_response(response.json())
            return {"text": response.text}

    async def get(self, path: str, api_key: str | None = None, **kwargs: Any) -> Any:
        return await self.request("GET", path, api_key, **kwargs)

    async def post(self, path: str, api_key: str | None = None, **kwargs: Any) -> Any:
        return await self.request("POST", path, api_key, **kwargs)

    async def put(self, path: str, api_key: str | None = None, **kwargs: Any) -> Any:
        return await self.request("PUT", path, api_key, **kwargs)

    async def patch(self, path: str, api_key: str | None = None, **kwargs: Any) -> Any:
        return await self.request("PATCH", path, api_key, **kwargs)

    async def delete(self, path: str, api_key: str | None = None, **kwargs: Any) -> Any:
        return await self.request("DELETE", path, api_key, **kwargs)

    async def _get_all(
        self,
        path: str,
        api_key: str | None,
        limit: int = 0,
    ) -> list[Any]:
        if limit < 0:
            raise ValueError("limit must be zero or greater")
        rows: list[Any] = []
        page = 1
        while True:
            params: dict[str, Any] = {"page": page, "limit": self.BATCH_SIZE}
            data = await self.get(path, api_key, params=params)
            if isinstance(data, list):
                rows.extend(data)
                break
            page_rows = data.get("data", []) if isinstance(data, dict) else []
            rows.extend(page_rows)
            if limit and len(rows) >= limit:
                rows = rows[:limit]
                break
            last_page = int(data.get("last_page", page)) if isinstance(data, dict) else page
            if not page_rows or page >= last_page:
                break
            page += 1
        if limit and len(rows) > limit:
            rows = rows[:limit]
        return rows

    async def _list_resource(
        self,
        path: str,
        common_key: str,
        api_key: str | None,
        include_all_fields: bool,
        limit: int,
    ) -> Any:
        data = await self._get_all(path, api_key, limit=limit)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS[common_key])
        return data

    async def _get_resource(
        self,
        path: str,
        common_key: str,
        api_key: str | None,
        include_all_fields: bool,
    ) -> Any:
        data = await self.get(path, api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS[common_key])
        return data

    async def _write(self, method: str, path: str, payload: dict[str, Any], api_key: str | None) -> Any:
        return await getattr(self, method)(path, api_key, json=self._normalize_payload(payload))

    # ------------------------------------------------------------------
    # Settings reads
    # ------------------------------------------------------------------
    async def list_all_locales(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/locales", "locales", api_key, include_all_fields, limit)

    async def get_locale_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/locales/{code}", "locales", api_key, include_all_fields)

    async def list_all_channels(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/channels", "channels", api_key, include_all_fields, limit)

    async def get_channel_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/channels/{code}", "channels", api_key, include_all_fields)

    async def list_all_currencies(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/currencies", "currencies", api_key, include_all_fields, limit)

    async def get_currency_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/currencies/{code}", "currencies", api_key, include_all_fields)

    # ------------------------------------------------------------------
    # Attribute groups
    # ------------------------------------------------------------------
    async def list_all_attribute_groups(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/attribute-groups", "attribute_groups", api_key, include_all_fields, limit)

    async def get_attribute_group_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/attribute-groups/{code}", "attribute_groups", api_key, include_all_fields)

    async def create_attribute_group(self, payload, api_key=None):
        return await self._write("post", "/api/v1/rest/attribute-groups", payload, api_key)

    async def update_attribute_group(self, code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/attribute-groups/{code}", payload, api_key)

    async def patch_attribute_group(self, code, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/attribute-groups/{code}", payload, api_key)

    async def delete_attribute_group_by_code(self, code, api_key=None):
        return await self.delete(f"/api/v1/rest/attribute-groups/{code}", api_key)

    # ------------------------------------------------------------------
    # Attributes and options
    # ------------------------------------------------------------------
    async def list_all_attributes(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/attributes", "attributes", api_key, include_all_fields, limit)

    async def get_attribute_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/attributes/{code}", "attributes", api_key, include_all_fields)

    async def create_attribute(self, payload, api_key=None):
        return await self._write("post", "/api/v1/rest/attributes", payload, api_key)

    async def update_attribute(self, code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/attributes/{code}", payload, api_key)

    async def patch_attribute(self, code, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/attributes/{code}", payload, api_key)

    async def delete_attribute_by_code(self, code, api_key=None):
        return await self.delete(f"/api/v1/rest/attributes/{code}", api_key)

    async def list_attribute_options(self, attribute_code, api_key=None, include_all_fields=False, limit=0):
        data = await self._get_all(f"/api/v1/rest/attributes/{attribute_code}/options", api_key, limit=limit)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["attribute_options"])
        return data

    async def create_attribute_options(self, attribute_code, payload, api_key=None):
        return await self.post(f"/api/v1/rest/attributes/{attribute_code}/options", api_key, json=payload)

    async def update_attribute_options(self, attribute_code, payload, api_key=None):
        return await self.put(f"/api/v1/rest/attributes/{attribute_code}/options", api_key, json=payload)

    async def delete_attribute_option_by_code(self, attribute_code, option_code, api_key=None):
        return await self.delete(f"/api/v1/rest/attributes/{attribute_code}/options/{option_code}", api_key)

    # ------------------------------------------------------------------
    # Families
    # ------------------------------------------------------------------
    async def list_all_families(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/families", "families", api_key, include_all_fields, limit)

    async def get_family_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/families/{code}", "families", api_key, include_all_fields)

    async def create_family(self, payload, api_key=None):
        return await self._write("post", "/api/v1/rest/families", payload, api_key)

    async def update_family(self, code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/families/{code}", payload, api_key)

    async def patch_family(self, code, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/families/{code}", payload, api_key)

    async def delete_family_by_code(self, code, api_key=None):
        return await self.delete(f"/api/v1/rest/families/{code}", api_key)

    # ------------------------------------------------------------------
    # Variant structures
    # ------------------------------------------------------------------
    async def list_variant_structures(self, family_code, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource(f"/api/v1/rest/families/{family_code}/variant-structures", "variant_structures", api_key, include_all_fields, limit)

    async def get_variant_structure_by_code(self, family_code, structure_code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/families/{family_code}/variant-structures/{structure_code}", "variant_structures", api_key, include_all_fields)

    async def create_variant_structure(self, family_code, payload, api_key=None):
        return await self._write("post", f"/api/v1/rest/families/{family_code}/variant-structures", payload, api_key)

    async def update_variant_structure(self, family_code, structure_code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/families/{family_code}/variant-structures/{structure_code}", payload, api_key)

    async def patch_variant_structure(self, family_code, structure_code, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/families/{family_code}/variant-structures/{structure_code}", payload, api_key)

    async def delete_variant_structure_by_code(self, family_code, structure_code, api_key=None):
        return await self.delete(f"/api/v1/rest/families/{family_code}/variant-structures/{structure_code}", api_key)

    # ------------------------------------------------------------------
    # Category fields and options
    # ------------------------------------------------------------------
    async def list_all_category_fields(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/category-fields", "category_fields", api_key, include_all_fields, limit)

    async def get_category_field_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/category-fields/{code}", "category_fields", api_key, include_all_fields)

    async def create_category_field(self, payload, api_key=None):
        return await self._write("post", "/api/v1/rest/category-fields", payload, api_key)

    async def update_category_field(self, code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/category-fields/{code}", payload, api_key)

    async def patch_category_field(self, code, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/category-fields/{code}", payload, api_key)

    async def delete_category_field_by_code(self, code, api_key=None):
        return await self.delete(f"/api/v1/rest/category-fields/{code}", api_key)

    async def list_category_field_options(self, field_code, api_key=None, include_all_fields=False, limit=0):
        data = await self._get_all(f"/api/v1/rest/category-fields/{field_code}/options", api_key, limit=limit)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["category_field_options"])
        return data

    async def create_category_field_options(self, field_code, payload, api_key=None):
        return await self.post(f"/api/v1/rest/category-fields/{field_code}/options", api_key, json=payload)

    async def update_category_field_options(self, field_code, payload, api_key=None):
        return await self.put(f"/api/v1/rest/category-fields/{field_code}/options", api_key, json=payload)

    async def delete_category_field_option_by_code(self, field_code, option_code, api_key=None):
        return await self.delete(f"/api/v1/rest/category-fields/{field_code}/options/{option_code}", api_key)

    # ------------------------------------------------------------------
    # Association types and fields
    # ------------------------------------------------------------------
    async def list_all_association_types(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/association-types", "association_types", api_key, include_all_fields, limit)

    async def get_association_type_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/association-types/{code}", "association_types", api_key, include_all_fields)

    async def create_association_type(self, payload, api_key=None):
        return await self._write("post", "/api/v1/rest/association-types", payload, api_key)

    async def update_association_type(self, code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/association-types/{code}", payload, api_key)

    async def patch_association_type(self, code, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/association-types/{code}", payload, api_key)

    async def delete_association_type_by_code(self, code, api_key=None):
        return await self.delete(f"/api/v1/rest/association-types/{code}", api_key)

    async def list_association_type_fields(self, type_code, api_key=None, include_all_fields=False, limit=0):
        data = await self._get_all(f"/api/v1/rest/association-types/{type_code}/fields", api_key, limit=limit)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["association_type_fields"])
        return data

    async def create_association_type_field(self, type_code, payload, api_key=None):
        return await self._write("post", f"/api/v1/rest/association-types/{type_code}/fields", payload, api_key)

    async def update_association_type_field(self, type_code, field_code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/association-types/{type_code}/fields/{field_code}", payload, api_key)

    async def delete_association_type_field_by_code(self, type_code, field_code, api_key=None):
        return await self.delete(f"/api/v1/rest/association-types/{type_code}/fields/{field_code}", api_key)

    # ------------------------------------------------------------------
    # Categories
    # ------------------------------------------------------------------
    async def list_all_categories(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/categories", "categories", api_key, include_all_fields, limit)

    async def get_category_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/categories/{code}", "categories", api_key, include_all_fields)

    async def create_category(self, payload, api_key=None):
        return await self._write("post", "/api/v1/rest/categories", payload, api_key)

    async def update_category(self, code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/categories/{code}", payload, api_key)

    async def patch_category(self, code, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/categories/{code}", payload, api_key)

    async def delete_category_by_code(self, code, api_key=None):
        return await self.delete(f"/api/v1/rest/categories/{code}", api_key)

    # ------------------------------------------------------------------
    # Simple products
    # ------------------------------------------------------------------
    async def list_all_products(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/products", "products", api_key, include_all_fields, limit)

    async def get_product_by_sku(self, sku, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/products/{sku}", "products", api_key, include_all_fields)

    async def create_product(self, payload, api_key=None):
        return await self._write("post", "/api/v1/rest/products", payload, api_key)

    async def update_product(self, sku, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/products/{sku}", payload, api_key)

    async def delete_product_by_sku(self, sku, api_key=None):
        return await self.delete(f"/api/v1/rest/products/{sku}", api_key)

    async def patch_product(self, sku, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/products/{sku}", payload, api_key)

    # ------------------------------------------------------------------
    # Configurable products
    # ------------------------------------------------------------------
    async def list_all_configurable_products(self, api_key=None, include_all_fields=False, limit=0):
        return await self._list_resource("/api/v1/rest/configurable-products", "products", api_key, include_all_fields, limit)

    async def get_configurable_product_by_code(self, code, api_key=None, include_all_fields=False):
        return await self._get_resource(f"/api/v1/rest/configurable-products/{code}", "products", api_key, include_all_fields)

    async def create_configurable_product(self, payload, api_key=None):
        return await self._write("post", "/api/v1/rest/configurable-products", payload, api_key)

    async def update_configurable_product(self, code, payload, api_key=None):
        return await self._write("put", f"/api/v1/rest/configurable-products/{code}", payload, api_key)

    async def delete_configurable_product_by_code(self, code, api_key=None):
        return await self.delete(f"/api/v1/rest/configurable-products/{code}", api_key)

    async def patch_configurable_product(self, code, payload, api_key=None):
        return await self._write("patch", f"/api/v1/rest/configurable-products/{code}", payload, api_key)
