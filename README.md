# UnoPim MCP Multitenant Proxy Server

This repository contains a Model Context Protocol (MCP) server that acts
as a secure, multi-tenant proxy between an AI Assistant and the
UnoPim backend API. It exposes **72 MCP tools** covering **10 resource domains** with full CRUD, catalog schema management, variant structures, and product operations.

## ✨ Features

- **🔑 Identity Passthrough** — Extracts the `Authorization: Bearer <token>`
  header from incoming HTTP requests and forwards it to the UnoPim
  API without server-side authentication.
- **👥 Multi-Tenancy** — Uses Python `contextvars` to maintain thread-safe
  user identity isolation, ensuring all AI-driven actions are scoped to
  the authenticated user's permissions.
- **📊 Full UnoPim Coverage** — 72 tools mapped to UnoPim
  API endpoints across 10 resource domains.
- **⚡ TOON Optimization** — Bulk list responses are automatically compressed
  using TOON (Token-Optimized Object Notation) to reduce token consumption
  and maximize context window efficiency.
- **🚀 Efficient Gets** — GET responses return only commonly used fields by
  default. Full objects are available via an `include_all_fields` flag.
- **🧪 Comprehensive Testing** — 105 automated tests covering all tool domains,
  run via the test runner pipeline.
- **🏷️ Tool Annotations** — All tools expose standard MCP ToolAnnotations hints
  (readOnlyHint, destructiveHint, idempotentHint, openWorldHint). The tags field carries
  grouping metadata (basic/primary/advanced + unopim).

## 🔧 Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `UNOPIM_BASE_URL` | Yes | Docker-internal URL of the UnoPim API (e.g. `http://unopim-app:80`) |
| `MCP_SERVER_PORT` | Yes | Port number the MCP server listens on |
| `ALLOW_ALL_AGGREGATE` | No | When `true`, aggregate listing tools honor the `include_all_fields` parameter. When `false` (default), the parameter is silently forced to `False` for aggregate list operations. |
| `IS_STATEFUL` | No | When `true`, uses stateful Streamable HTTP with session tracking. When `false` (default), uses stateless mode. |
| `UNOPIM_PUBLIC_URL` | Yes | External-facing URL of your UnoPim instance (e.g. `https://unopim.example.com`). Its hostname is sent as the upstream `Host` header because UnoPim's Laravel TrustHosts middleware rejects the internal hostname. |

## 📦 Installation & Local Development

1. Ensure you have Python 3.12+ installed.
2. Install dependencies:
   ```bash
   pip install fastmcp httpx pydantic uvicorn toon-mcp-server
   ```
3. Run the server:
   ```bash
   export UNOPIM_BASE_URL=http://unopim-app:80
   export UNOPIM_PUBLIC_URL=https://unopim.example.com
   export MCP_SERVER_PORT=80
   python -m src.main
   ```

## 🐳 Docker Deployment

Build and run the server using Docker:

```bash
docker build -t unopim-mcp:latest .
docker run -d --name unopim-mcp \
    -e UNOPIM_BASE_URL="http://unopim-app:80" \
    -e UNOPIM_PUBLIC_URL="https://unopim.example.com" \
    -e MCP_SERVER_PORT=80 \
    unopim-mcp:latest
```

The MCP server serves at `http://unopim-mcp:80/mcp` (Streamable HTTP).

## ⚠️ Important Notes

- **📋 `include_all_fields`** — The `include_all_fields` parameter (available on all `get_*` and `list_*` tools) controls whether all available fields are included in responses. Defaults to `False` for performance; set to `True` only when additional fields are needed.
- **🔒 `ALLOW_ALL_AGGREGATE`** — Controls whether aggregate listing tools respect the `include_all_fields` parameter. When set to `false` (default), all aggregate list operations silently return only default fields regardless of the caller's request.
- **⚡ TOON Compression** — All bulk list responses are automatically compressed using TOON (Token-Optimized Object Notation) to reduce token consumption by 30-60%.
- **📝 Required Fields & Defaults** — Each `create_*` tool requires specific key fields (e.g. `code` and `labels` for many resources). All other fields default to empty strings or reasonable values.

## 🛠️ API Tool Mapping

The server implements 72 MCP tools organized into the following categories:

### 📡 Reference Data (6 tools)
- `list_all_locales` — List all locales
- `get_locale_by_code` — Get a single locale by code
- `list_all_channels` — List all channels
- `get_channel_by_code` — Get a single channel by code
- `list_all_currencies` — List all currencies
- `get_currency_by_code` — Get a single currency by code

### 🗂️ Attribute Groups (6 tools)
- `list_all_attribute_groups` — List all attribute groups
- `get_attribute_group_by_code` — Get a single attribute group by code
- `create_attribute_group` — Create a new attribute group
- `update_attribute_group` — Update an attribute group
- `patch_attribute_group` — Partially update an attribute group
- `delete_attribute_group_by_code` — Delete an attribute group by code

### 🏷️ Attributes and Options (10 tools)
- `list_all_attributes` — List all attributes
- `get_attribute_by_code` — Get a single attribute by code
- `create_attribute` — Create a new attribute
- `update_attribute` — Update an attribute
- `patch_attribute` — Partially update an attribute
- `delete_attribute_by_code` — Delete an attribute by code
- `list_attribute_options` — List options for an attribute
- `create_attribute_options` — Create one or more attribute options
- `update_attribute_options` — Update one or more attribute options
- `delete_attribute_option_by_code` — Delete an attribute option by code

### 👨‍👩‍👧‍👦 Attribute Families (6 tools)
- `list_all_families` — List all attribute families
- `get_family_by_code` — Get a single attribute family by code
- `create_family` — Create a new attribute family
- `update_family` — Update an attribute family
- `patch_family` — Partially update an attribute family
- `delete_family_by_code` — Delete an attribute family by code

### 🧬 Variant Structures (6 tools)
- `list_variant_structures` — List variant structures for an attribute family
- `get_variant_structure_by_code` — Get a single variant structure by code
- `create_variant_structure` — Create a new variant structure
- `update_variant_structure` — Update a variant structure
- `patch_variant_structure` — Partially update a variant structure
- `delete_variant_structure_by_code` — Delete a variant structure by code

### 🗃️ Category Fields and Options (10 tools)
- `list_all_category_fields` — List all category fields
- `get_category_field_by_code` — Get a single category field by code
- `create_category_field` — Create a new category field
- `update_category_field` — Update a category field
- `patch_category_field` — Partially update a category field
- `delete_category_field_by_code` — Delete a category field by code
- `list_category_field_options` — List options for a category field
- `create_category_field_options` — Create one or more category field options
- `update_category_field_options` — Update one or more category field options
- `delete_category_field_option_by_code` — Delete a category field option by code

### 🔗 Association Types and Fields (10 tools)
- `list_all_association_types` — List all association types
- `get_association_type_by_code` — Get a single association type by code
- `create_association_type` — Create a new association type
- `update_association_type` — Update an association type
- `patch_association_type` — Partially update an association type
- `delete_association_type_by_code` — Delete an association type by code
- `list_association_type_fields` — List custom fields on an association type
- `create_association_type_field` — Create a new association type field
- `update_association_type_field` — Update an association type field
- `delete_association_type_field_by_code` — Delete an association type field by code

### 🌳 Categories (6 tools)
- `list_all_categories` — List all categories
- `get_category_by_code` — Get a single category by code
- `create_category` — Create a new category
- `update_category` — Update a category
- `patch_category` — Partially update a category
- `delete_category_by_code` — Delete a category by code

### 📦 Simple Products (6 tools)
- `list_all_products` — List all simple products
- `get_product_by_sku` — Get a single simple product by SKU
- `create_product` — Create a new simple product
- `update_product` — Update a simple product
- `patch_product` — Partially update a simple product
- `delete_product_by_sku` — Delete a simple product by SKU

### 🧩 Configurable Products (6 tools)
- `list_all_configurable_products` — List all configurable and variant-group products
- `get_configurable_product_by_code` — Get a single configurable product by SKU
- `create_configurable_product` — Create a new configurable or variant-group product
- `update_configurable_product` — Update a configurable product
- `patch_configurable_product` — Partially update a configurable product
- `delete_configurable_product_by_code` — Delete a configurable product by code
