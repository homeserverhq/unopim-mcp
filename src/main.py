import os
import sys
from contextvars import ContextVar
from typing import Any

from fastmcp import FastMCP, Context
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from toon_mcp import json_to_toon

from .client import UnoPimClient

_current_user_token: ContextVar[str | None] = ContextVar(
    "current_user_token", default=None
)


class AuthMiddleware:
    """ASGI middleware to extract Authorization header and set context variable."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            auth_header = headers.get(b"authorization", b"").decode()
            if auth_header.startswith("Bearer "):
                _current_user_token.set(auth_header[7:])
        await self.app(scope, receive, send)


mcp = FastMCP("unopim-mcp-server")

_client: UnoPimClient | None = None

ALLOW_ALL_AGGREGATE = os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")
IS_STATEFUL = os.getenv("IS_STATEFUL", "false").lower() in ("true", "1", "yes")


def get_client() -> UnoPimClient:
    global _client
    if _client is None:
        _client = UnoPimClient()
    return _client


def get_user_token() -> str | None:
    return _current_user_token.get()


def _ann(title: str, read: bool = False, destructive: bool = False, idempotent: bool = True) -> ToolAnnotations:
    return ToolAnnotations(
        title=title,
        readOnlyHint=read,
        destructiveHint=destructive,
        idempotentHint=idempotent,
        openWorldHint=False,
    )


# =============================================================================
# Client-facing item models
# =============================================================================
# These models are used only where a tool needs a list of structured items.
# Their field documentation is repeated in the enclosing tool docstrings because
# nested model docstrings are not exposed to MCP clients.


class LabelInput(BaseModel):
    locale: str = Field(description="UnoPim locale code, for example en_US.")
    value: str = Field(description="Label or name text for that locale.")


class KeyValueInput(BaseModel):
    key: str = Field(description="Field code.")
    value: str = Field(description="Field value.")


class CategoryFieldValueInput(BaseModel):
    field_code: str = Field(description="Category field code.")
    value: str = Field(description="Value for the category field.")
    locale: str = Field(default="", description="Locale code, or empty for a common value.")


class AttributeOptionInput(BaseModel):
    code: str = Field(description="Option code, unique within the attribute.")
    labels: list[LabelInput] = Field(default=[], description="Localized option labels.")
    sort_order: int = Field(default=0, description="Display sort order.")
    swatch_value: str = Field(default="", description="Optional swatch value.")


class CategoryOptionInput(BaseModel):
    code: str = Field(description="Option code, unique within the category field.")
    labels: list[LabelInput] = Field(default=[], description="Localized option labels.")
    sort_order: int = Field(default=0, description="Display sort order.")


class FamilyAttributeInput(BaseModel):
    code: str = Field(description="Attribute code to include in the family group.")
    position: int = Field(default=0, description="Position within the group.")


class FamilyGroupInput(BaseModel):
    code: str = Field(description="Attribute group code.")
    position: int = Field(default=0, description="Position of the group in the family.")
    attributes: list[FamilyAttributeInput] = Field(default=[], description="Attributes assigned to this group.")


class ProductValueInput(BaseModel):
    attribute_code: str = Field(description="Attribute code being set.")
    value: str = Field(default="", description="Scalar value as text. Omit when using values.")
    values: list[str] = Field(default=[], description="Values for a multi-value attribute.")
    channel: str = Field(default="", description="Channel code for channel-specific values.")
    locale: str = Field(default="", description="Locale code for localized values.")


class ProductAssociationInput(BaseModel):
    association_type: str = Field(description="Association type code, for example related_products.")
    related_sku: str = Field(description="SKU of the related product.")
    fields: list[KeyValueInput] = Field(default=[], description="Additional association field values.")


# =============================================================================
# Internal contract models and payload builders
# =============================================================================


class CreateAttributeGroupParam(BaseModel):
    code: str
    labels: list[LabelInput]


class CreateAttributeParam(BaseModel):
    code: str
    type: str
    labels: list[LabelInput]
    swatch_type: str = ""
    validation: str = ""
    regex_pattern: str = ""
    position: int = 0
    is_required: bool = False
    is_unique: bool = False
    value_per_locale: bool = False
    value_per_channel: bool = False
    enable_wysiwyg: bool = False


class CreateFamilyParam(BaseModel):
    code: str
    labels: list[LabelInput]
    attribute_groups: list[FamilyGroupInput] = []
    title_attribute: str = ""
    image_attribute: str = ""


class CreateCategoryFieldParam(BaseModel):
    code: str
    type: str
    labels: list[LabelInput]
    status: bool = True
    validation: str = ""
    regex_pattern: str = ""
    position: int = 0
    is_required: bool = False
    is_unique: bool = False
    value_per_locale: bool = False
    enable_wysiwyg: bool = False
    section: str = "left"


def _labels_map(labels: list[LabelInput]) -> dict[str, str]:
    return {item.locale: item.value for item in labels}


def _option_payload(option: AttributeOptionInput) -> dict[str, Any]:
    data: dict[str, Any] = {
        "code": option.code,
        "labels": _labels_map(option.labels),
        "sort_order": option.sort_order,
    }
    if option.swatch_value:
        data["swatch_value"] = option.swatch_value
    return data


def _category_option_payload(option: CategoryOptionInput) -> dict[str, Any]:
    return {
        "code": option.code,
        "labels": _labels_map(option.labels),
        "sort_order": option.sort_order,
    }


def _family_groups_payload(groups: list[FamilyGroupInput]) -> list[dict[str, Any]]:
    return [
        {
            "code": group.code,
            "position": group.position,
            "custom_attributes": [
                {"code": attribute.code, "position": attribute.position}
                for attribute in group.attributes
            ],
        }
        for group in groups
    ]


def _variant_structure_payload(
    code: str,
    levels: int,
    level_1_axes: list[str],
    name: str = "",
    level_2_axes: list[str] | None = None,
    common_placements: list[str] | None = None,
    sub_parent_placements: list[str] | None = None,
    variant_placements: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "code": code,
        "levels": levels,
        "axes": {"level_1": level_1_axes, "level_2": level_2_axes or []},
    }
    if name:
        payload["name"] = name
    placements: dict[str, list[str]] = {}
    if common_placements:
        placements["common"] = common_placements
    if sub_parent_placements:
        placements["sub_parent"] = sub_parent_placements
    if variant_placements:
        placements["variant"] = variant_placements
    if placements:
        payload["placements"] = placements
    return payload


def _category_additional_data(
    names: list[LabelInput],
    field_values: list[CategoryFieldValueInput],
) -> dict[str, Any]:
    additional: dict[str, Any] = {"common": {}, "locale_specific": {}}
    for name in names:
        additional["locale_specific"].setdefault(name.locale, {})["name"] = name.value
    for item in field_values:
        if item.locale:
            additional["locale_specific"].setdefault(item.locale, {})[item.field_code] = item.value
        else:
            additional["common"][item.field_code] = item.value
    return additional


def _product_values(entries: list[ProductValueInput], sku: str) -> dict[str, Any]:
    values: dict[str, Any] = {"common": {"sku": sku}}
    for entry in entries:
        if entry.attribute_code == "sku":
            continue
        value: Any = entry.values if entry.values else entry.value
        if entry.channel and entry.locale:
            values.setdefault("channel_locale_specific", {}).setdefault(entry.channel, {}).setdefault(entry.locale, {})[entry.attribute_code] = value
        elif entry.channel:
            values.setdefault("channel_specific", {}).setdefault(entry.channel, {})[entry.attribute_code] = value
        elif entry.locale:
            values.setdefault("locale_specific", {}).setdefault(entry.locale, {})[entry.attribute_code] = value
        else:
            values["common"][entry.attribute_code] = value
    return values


def _associations_payload(entries: list[ProductAssociationInput]) -> dict[str, Any]:
    associations: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        link: dict[str, Any] = {"sku": entry.related_sku}
        if entry.fields:
            link["additional_data"] = {"common": {field.key: field.value for field in entry.fields}}
        associations.setdefault(entry.association_type, []).append(link)
    return associations


def _additional_payload(entries: list[KeyValueInput]) -> dict[str, str]:
    return {entry.key: entry.value for entry in entries}


# =============================================================================
# Reference data reads
# =============================================================================


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("List All Locales", read=True)
)
async def list_all_locales(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all locales.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_locales(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("Get Locale By Code", read=True)
)
async def get_locale_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single locale by its code.

    Args:
        code: Locale code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_locale_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("List All Channels", read=True)
)
async def list_all_channels(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all channels.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_channels(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("Get Channel By Code", read=True)
)
async def get_channel_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single channel by its code.

    Args:
        code: Channel code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_channel_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("List All Currencies", read=True)
)
async def list_all_currencies(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all currencies.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_currencies(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("Get Currency By Code", read=True)
)
async def get_currency_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single currency by its code.

    Args:
        code: Three-letter currency code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_currency_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


# =============================================================================
# Attribute groups
# =============================================================================


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("List All Attribute Groups", read=True)
)
async def list_all_attribute_groups(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all attribute groups.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_attribute_groups(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("Get Attribute Group By Code", read=True)
)
async def get_attribute_group_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single attribute group by its code.

    Args:
        code: Attribute group code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_attribute_group_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Attribute Group", idempotent=False)
)
async def create_attribute_group(
    code: str,
    labels: list[LabelInput],
    ctx: Context = None,
) -> dict[str, Any]:
    """Create an attribute group.

    Args:
        code: Unique attribute group code, using letters, digits, and underscores.
        labels: Localized labels as LabelInput items with fields locale and value, for example [LabelInput(locale="en_US", value="General")].
    """
    params = CreateAttributeGroupParam(code=code, labels=labels)
    payload = {"code": params.code, "labels": _labels_map(params.labels)}
    return await get_client().create_attribute_group(payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Attribute Group")
)
async def update_attribute_group(
    code: str,
    labels: list[LabelInput],
    ctx: Context = None,
) -> dict[str, Any]:
    """Update an attribute group.

    Args:
        code: Attribute group code.
        labels: Localized labels as LabelInput items with fields locale and value, for example [LabelInput(locale="en_US", value="General")].
    """
    payload = {"labels": _labels_map(labels)}
    return await get_client().update_attribute_group(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Patch Attribute Group")
)
async def patch_attribute_group(
    code: str,
    labels: list[LabelInput],
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update an attribute group.

    Args:
        code: Attribute group code.
        labels: Localized labels as LabelInput items with fields locale and value, for example [LabelInput(locale="en_US", value="General")].
    """
    payload = {"labels": _labels_map(labels)}
    return await get_client().patch_attribute_group(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Attribute Group By Code", destructive=True)
)
async def delete_attribute_group_by_code(
    code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete an attribute group by its code.

    Args:
        code: Attribute group code.
    """
    return await get_client().delete_attribute_group_by_code(code, get_user_token())


# =============================================================================
# Attributes and attribute options
# =============================================================================


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("List All Attributes", read=True)
)
async def list_all_attributes(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all attributes.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_attributes(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("Get Attribute By Code", read=True)
)
async def get_attribute_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single attribute by its code.

    Args:
        code: Attribute code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_attribute_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Attribute", idempotent=False)
)
async def create_attribute(
    code: str,
    type: str,
    labels: list[LabelInput],
    swatch_type: str = "",
    validation: str = "",
    regex_pattern: str = "",
    position: int = 0,
    is_required: bool = False,
    is_unique: bool = False,
    value_per_locale: bool = False,
    value_per_channel: bool = False,
    enable_wysiwyg: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Create an attribute.

    Args:
        code: Unique attribute code, using letters, digits, and underscores.
        type: Attribute type, such as text, textarea, select, multiselect, price, boolean, date, datetime, image, or file.
        labels: Localized labels as LabelInput items with fields locale and value, for example [LabelInput(locale="en_US", value="Color")].
        swatch_type: Swatch type for swatch attributes, or an empty string.
        validation: Validation type, or an empty string.
        regex_pattern: Validation regular expression, or an empty string.
        position: Display position.
        is_required: Whether values are required.
        is_unique: Whether values must be unique.
        value_per_locale: Whether values are localized.
        value_per_channel: Whether values are channel-specific.
        enable_wysiwyg: Whether to enable WYSIWYG editing.
    """
    params = CreateAttributeParam(
        code=code, type=type, labels=labels, swatch_type=swatch_type,
        validation=validation, regex_pattern=regex_pattern, position=position,
        is_required=is_required, is_unique=is_unique,
        value_per_locale=value_per_locale, value_per_channel=value_per_channel,
        enable_wysiwyg=enable_wysiwyg,
    )
    payload = params.model_dump(exclude_none=True)
    payload["labels"] = _labels_map(labels)
    if not swatch_type:
        payload.pop("swatch_type", None)
    if not validation:
        payload.pop("validation", None)
    if not regex_pattern:
        payload.pop("regex_pattern", None)
    return await get_client().create_attribute(payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Attribute")
)
async def update_attribute(
    code: str,
    labels: list[LabelInput] = [],
    validation: str = "",
    regex_pattern: str = "",
    position: int = 0,
    is_required: bool = False,
    enable_wysiwyg: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Update an attribute.

    Args:
        code: Attribute code.
        labels: Localized labels as LabelInput items with fields locale and value.
        validation: Validation type.
        regex_pattern: Validation regular expression.
        position: Display position.
        is_required: Whether values are required.
        enable_wysiwyg: Whether to enable WYSIWYG editing.
    """
    payload: dict[str, Any] = {"position": position, "is_required": is_required, "enable_wysiwyg": enable_wysiwyg}
    if labels:
        payload["labels"] = _labels_map(labels)
    if validation:
        payload["validation"] = validation
    if regex_pattern:
        payload["regex_pattern"] = regex_pattern
    return await get_client().update_attribute(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Patch Attribute")
)
async def patch_attribute(
    code: str,
    labels: list[LabelInput] = [],
    validation: str = "",
    regex_pattern: str = "",
    position: int = 0,
    is_required: bool = False,
    enable_wysiwyg: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update an attribute.

    Args:
        code: Attribute code.
        labels: Localized labels as LabelInput items with fields locale and value.
        validation: Validation type.
        regex_pattern: Validation regular expression.
        position: Display position.
        is_required: Whether values are required.
        enable_wysiwyg: Whether to enable WYSIWYG editing.
    """
    payload: dict[str, Any] = {"position": position, "is_required": is_required, "enable_wysiwyg": enable_wysiwyg}
    if labels:
        payload["labels"] = _labels_map(labels)
    if validation:
        payload["validation"] = validation
    if regex_pattern:
        payload["regex_pattern"] = regex_pattern
    return await get_client().patch_attribute(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Attribute By Code", destructive=True)
)
async def delete_attribute_by_code(
    code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete an attribute by its code.

    Args:
        code: Attribute code.
    """
    return await get_client().delete_attribute_by_code(code, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("List Attribute Options", read=True)
)
async def list_attribute_options(
    attribute_code: str,
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List options for an attribute.

    Args:
        attribute_code: Attribute code.
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_attribute_options(
        attribute_code, get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Attribute Options", idempotent=False)
)
async def create_attribute_options(
    attribute_code: str,
    options: list[AttributeOptionInput],
    ctx: Context = None,
) -> dict[str, Any]:
    """Create one or more options for an attribute.

    Args:
        attribute_code: Attribute code.
        options: Option items. Each item has code, labels (a list of LabelInput items with locale and value), sort_order, and swatch_value. Example: [AttributeOptionInput(code="Red", labels=[LabelInput(locale="en_US", value="Red")], sort_order=1)].
    """
    payload = [_option_payload(option) for option in options]
    return await get_client().create_attribute_options(attribute_code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Attribute Options")
)
async def update_attribute_options(
    attribute_code: str,
    options: list[AttributeOptionInput],
    ctx: Context = None,
) -> dict[str, Any]:
    """Update one or more options for an attribute.

    Args:
        attribute_code: Attribute code.
        options: Option items. Each item has code, labels (a list of LabelInput items with locale and value), sort_order, and swatch_value. Example: [AttributeOptionInput(code="Red", labels=[LabelInput(locale="en_US", value="Red")], sort_order=1)].
    """
    payload = [_option_payload(option) for option in options]
    return await get_client().update_attribute_options(attribute_code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Attribute Option By Code", destructive=True)
)
async def delete_attribute_option_by_code(
    attribute_code: str,
    option_code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete an option from an attribute.

    Args:
        attribute_code: Attribute code.
        option_code: Option code to delete.
    """
    return await get_client().delete_attribute_option_by_code(attribute_code, option_code, get_user_token())


# =============================================================================
# Families
# =============================================================================


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("List All Families", read=True)
)
async def list_all_families(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all attribute families.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_families(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("Get Family By Code", read=True)
)
async def get_family_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single attribute family by its code.

    Args:
        code: Attribute family code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_family_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Family", idempotent=False)
)
async def create_family(
    code: str,
    labels: list[LabelInput],
    attribute_groups: list[FamilyGroupInput] = [],
    title_attribute: str = "",
    image_attribute: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Create an attribute family.

    Args:
        code: Unique family code, using letters, digits, and underscores.
        labels: Localized labels as LabelInput items with fields locale and value.
        attribute_groups: Family groups. Each item has code, position, and attributes; attributes is a list of FamilyAttributeInput items with code and position. Example: [FamilyGroupInput(code="general", position=1, attributes=[FamilyAttributeInput(code="name", position=1)])].
        title_attribute: Attribute code used as the family title.
        image_attribute: Attribute code used as the family image.
    """
    params = CreateFamilyParam(
        code=code, labels=labels, attribute_groups=attribute_groups,
        title_attribute=title_attribute, image_attribute=image_attribute,
    )
    payload: dict[str, Any] = {
        "code": params.code,
        "labels": _labels_map(labels),
        "attribute_groups": _family_groups_payload(attribute_groups),
    }
    if title_attribute:
        payload["title_attribute"] = title_attribute
    if image_attribute:
        payload["image_attribute"] = image_attribute
    return await get_client().create_family(payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Family")
)
async def update_family(
    code: str,
    labels: list[LabelInput] = [],
    attribute_groups: list[FamilyGroupInput] = [],
    title_attribute: str = "",
    image_attribute: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Update an attribute family.

    Args:
        code: Attribute family code.
        labels: Localized labels as LabelInput items with fields locale and value.
        attribute_groups: Family groups. Each item has code, position, and attributes; attributes is a list of FamilyAttributeInput items with code and position.
        title_attribute: Attribute code used as the family title.
        image_attribute: Attribute code used as the family image.
    """
    payload: dict[str, Any] = {}
    if labels:
        payload["labels"] = _labels_map(labels)
    if attribute_groups:
        payload["attribute_groups"] = _family_groups_payload(attribute_groups)
    if title_attribute:
        payload["title_attribute"] = title_attribute
    if image_attribute:
        payload["image_attribute"] = image_attribute
    return await get_client().update_family(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Patch Family")
)
async def patch_family(
    code: str,
    labels: list[LabelInput] = [],
    attribute_groups: list[FamilyGroupInput] = [],
    title_attribute: str = "",
    image_attribute: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update an attribute family.

    Args:
        code: Attribute family code.
        labels: Localized labels as LabelInput items with fields locale and value.
        attribute_groups: Family groups. Each item has code, position, and attributes; attributes is a list of FamilyAttributeInput items with code and position.
        title_attribute: Attribute code used as the family title.
        image_attribute: Attribute code used as the family image.
    """
    payload: dict[str, Any] = {}
    if labels:
        payload["labels"] = _labels_map(labels)
    if attribute_groups:
        payload["attribute_groups"] = _family_groups_payload(attribute_groups)
    if title_attribute:
        payload["title_attribute"] = title_attribute
    if image_attribute:
        payload["image_attribute"] = image_attribute
    return await get_client().patch_family(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Family By Code", destructive=True)
)
async def delete_family_by_code(
    code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete an attribute family by its code.

    Args:
        code: Attribute family code.
    """
    return await get_client().delete_family_by_code(code, get_user_token())


# =============================================================================
# Variant structures
# =============================================================================


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("List Variant Structures", read=True)
)
async def list_variant_structures(
    family_code: str,
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List variant structures for an attribute family.

    Args:
        family_code: Attribute family code.
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_variant_structures(
        family_code, get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Get Variant Structure By Code", read=True)
)
async def get_variant_structure_by_code(
    family_code: str,
    structure_code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single variant structure.

    Args:
        family_code: Attribute family code.
        structure_code: Variant structure code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_variant_structure_by_code(
        family_code, structure_code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Create Variant Structure", idempotent=False)
)
async def create_variant_structure(
    family_code: str,
    code: str,
    levels: int,
    level_1_axes: list[str],
    name: str = "",
    level_2_axes: list[str] = [],
    common_placements: list[str] = [],
    sub_parent_placements: list[str] = [],
    variant_placements: list[str] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a variant structure for a family.

    Args:
        family_code: Attribute family code.
        code: Unique variant structure code within the family.
        levels: Number of variant levels, either 1 or 2.
        level_1_axes: Attribute codes forming the first variant axis.
        name: Human-readable structure name.
        level_2_axes: Attribute codes forming the second variant axis.
        common_placements: Attribute codes shown at the common level.
        sub_parent_placements: Attribute codes shown at the sub-parent level.
        variant_placements: Attribute codes shown at the variant level.
    """
    payload = _variant_structure_payload(
        code, levels, level_1_axes, name, level_2_axes,
        common_placements, sub_parent_placements, variant_placements,
    )
    return await get_client().create_variant_structure(family_code, payload, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Update Variant Structure")
)
async def update_variant_structure(
    family_code: str,
    structure_code: str,
    levels: int,
    level_1_axes: list[str],
    name: str = "",
    level_2_axes: list[str] = [],
    common_placements: list[str] = [],
    sub_parent_placements: list[str] = [],
    variant_placements: list[str] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Update a variant structure.

    Args:
        family_code: Attribute family code.
        structure_code: Variant structure code.
        levels: Number of variant levels, either 1 or 2.
        level_1_axes: Attribute codes forming the first variant axis.
        name: Human-readable structure name.
        level_2_axes: Attribute codes forming the second variant axis.
        common_placements: Attribute codes shown at the common level.
        sub_parent_placements: Attribute codes shown at the sub-parent level.
        variant_placements: Attribute codes shown at the variant level.
    """
    payload = _variant_structure_payload(
        structure_code, levels, level_1_axes, name, level_2_axes,
        common_placements, sub_parent_placements, variant_placements,
    )
    return await get_client().update_variant_structure(family_code, structure_code, payload, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Patch Variant Structure")
)
async def patch_variant_structure(
    family_code: str,
    structure_code: str,
    levels: int,
    level_1_axes: list[str],
    name: str = "",
    level_2_axes: list[str] = [],
    common_placements: list[str] = [],
    sub_parent_placements: list[str] = [],
    variant_placements: list[str] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update a variant structure.

    Args:
        family_code: Attribute family code.
        structure_code: Variant structure code.
        levels: Number of variant levels, either 1 or 2.
        level_1_axes: Attribute codes forming the first variant axis.
        name: Human-readable structure name.
        level_2_axes: Attribute codes forming the second variant axis.
        common_placements: Attribute codes shown at the common level.
        sub_parent_placements: Attribute codes shown at the sub-parent level.
        variant_placements: Attribute codes shown at the variant level.
    """
    payload = _variant_structure_payload(
        structure_code, levels, level_1_axes, name, level_2_axes,
        common_placements, sub_parent_placements, variant_placements,
    )
    return await get_client().patch_variant_structure(family_code, structure_code, payload, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Delete Variant Structure By Code", destructive=True)
)
async def delete_variant_structure_by_code(
    family_code: str,
    structure_code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a variant structure from a family.

    Args:
        family_code: Attribute family code.
        structure_code: Variant structure code.
    """
    return await get_client().delete_variant_structure_by_code(family_code, structure_code, get_user_token())


# =============================================================================
# Category fields and options
# =============================================================================


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("List All Category Fields", read=True)
)
async def list_all_category_fields(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all category fields.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_category_fields(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Get Category Field By Code", read=True)
)
async def get_category_field_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single category field by its code.

    Args:
        code: Category field code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_category_field_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Category Field", idempotent=False)
)
async def create_category_field(
    code: str,
    type: str,
    labels: list[LabelInput],
    status: bool = True,
    validation: str = "",
    regex_pattern: str = "",
    position: int = 0,
    is_required: bool = False,
    is_unique: bool = False,
    value_per_locale: bool = False,
    enable_wysiwyg: bool = False,
    section: str = "left",
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a category field.

    Args:
        code: Unique category field code.
        type: Field type, such as text, textarea, select, multiselect, date, or boolean.
        labels: Localized labels as LabelInput items with fields locale and value.
        status: Whether the field is enabled.
        validation: Validation type.
        regex_pattern: Validation regular expression.
        position: Display position.
        is_required: Whether the field is required.
        is_unique: Whether values must be unique.
        value_per_locale: Whether values are localized.
        enable_wysiwyg: Whether to enable WYSIWYG editing.
        section: Form section, normally left or right.
    """
    params = CreateCategoryFieldParam(
        code=code, type=type, labels=labels, status=status,
        validation=validation, regex_pattern=regex_pattern, position=position,
        is_required=is_required, is_unique=is_unique,
        value_per_locale=value_per_locale, enable_wysiwyg=enable_wysiwyg,
        section=section,
    )
    payload: dict[str, Any] = {
        "code": code, "type": type, "labels": _labels_map(labels),
        "status": status, "position": position, "is_required": is_required,
        "is_unique": is_unique, "value_per_locale": value_per_locale,
        "enable_wysiwyg": enable_wysiwyg, "section": section,
    }
    if validation:
        payload["validation"] = validation
    if regex_pattern:
        payload["regex_pattern"] = regex_pattern
    return await get_client().create_category_field(payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Category Field")
)
async def update_category_field(
    code: str,
    labels: list[LabelInput] = [],
    status: bool = True,
    validation: str = "",
    regex_pattern: str = "",
    position: int = 0,
    is_required: bool = False,
    is_unique: bool = False,
    value_per_locale: bool = False,
    enable_wysiwyg: bool = False,
    section: str = "left",
    ctx: Context = None,
) -> dict[str, Any]:
    """Update a category field.

    Args:
        code: Category field code.
        labels: Localized labels as LabelInput items with fields locale and value.
        status: Whether the field is enabled.
        validation: Validation type.
        regex_pattern: Validation regular expression.
        position: Display position.
        is_required: Whether the field is required.
        is_unique: Whether values must be unique.
        value_per_locale: Whether values are localized.
        enable_wysiwyg: Whether to enable WYSIWYG editing.
        section: Form section, normally left or right.
    """
    payload: dict[str, Any] = {
        "status": status, "position": position, "is_required": is_required,
        "is_unique": is_unique, "value_per_locale": value_per_locale,
        "enable_wysiwyg": enable_wysiwyg, "section": section,
    }
    if labels:
        payload["labels"] = _labels_map(labels)
    if validation:
        payload["validation"] = validation
    if regex_pattern:
        payload["regex_pattern"] = regex_pattern
    return await get_client().update_category_field(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Patch Category Field")
)
async def patch_category_field(
    code: str,
    labels: list[LabelInput] = [],
    status: bool = True,
    validation: str = "",
    regex_pattern: str = "",
    position: int = 0,
    is_required: bool = False,
    is_unique: bool = False,
    value_per_locale: bool = False,
    enable_wysiwyg: bool = False,
    section: str = "left",
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update a category field.

    Args:
        code: Category field code.
        labels: Localized labels as LabelInput items with fields locale and value.
        status: Whether the field is enabled.
        validation: Validation type.
        regex_pattern: Validation regular expression.
        position: Display position.
        is_required: Whether the field is required.
        is_unique: Whether values must be unique.
        value_per_locale: Whether values are localized.
        enable_wysiwyg: Whether to enable WYSIWYG editing.
        section: Form section, normally left or right.
    """
    payload: dict[str, Any] = {
        "status": status, "position": position, "is_required": is_required,
        "is_unique": is_unique, "value_per_locale": value_per_locale,
        "enable_wysiwyg": enable_wysiwyg, "section": section,
    }
    if labels:
        payload["labels"] = _labels_map(labels)
    if validation:
        payload["validation"] = validation
    if regex_pattern:
        payload["regex_pattern"] = regex_pattern
    return await get_client().patch_category_field(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Category Field By Code", destructive=True)
)
async def delete_category_field_by_code(
    code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a category field by its code.

    Args:
        code: Category field code.
    """
    return await get_client().delete_category_field_by_code(code, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("List Category Field Options", read=True)
)
async def list_category_field_options(
    field_code: str,
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List options for a category field.

    Args:
        field_code: Category field code.
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_category_field_options(
        field_code, get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Category Field Options", idempotent=False)
)
async def create_category_field_options(
    field_code: str,
    options: list[CategoryOptionInput],
    ctx: Context = None,
) -> dict[str, Any]:
    """Create one or more options for a category field.

    Args:
        field_code: Category field code.
        options: Option items. Each item has code, labels (a list of LabelInput items with locale and value), and sort_order. Example: [CategoryOptionInput(code="Small", labels=[LabelInput(locale="en_US", value="Small")], sort_order=1)].
    """
    payload = [_category_option_payload(option) for option in options]
    return await get_client().create_category_field_options(field_code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Category Field Options")
)
async def update_category_field_options(
    field_code: str,
    options: list[CategoryOptionInput],
    ctx: Context = None,
) -> dict[str, Any]:
    """Update one or more options for a category field.

    Args:
        field_code: Category field code.
        options: Option items. Each item has code, labels (a list of LabelInput items with locale and value), and sort_order.
    """
    payload = [_category_option_payload(option) for option in options]
    return await get_client().update_category_field_options(field_code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Category Field Option By Code", destructive=True)
)
async def delete_category_field_option_by_code(
    field_code: str,
    option_code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete an option from a category field.

    Args:
        field_code: Category field code.
        option_code: Option code to delete.
    """
    return await get_client().delete_category_field_option_by_code(field_code, option_code, get_user_token())


# =============================================================================
# Association types and fields
# =============================================================================


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("List All Association Types", read=True)
)
async def list_all_association_types(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all association types.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_association_types(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Get Association Type By Code", read=True)
)
async def get_association_type_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single association type by its code.

    Args:
        code: Association type code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_association_type_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Association Type", idempotent=False)
)
async def create_association_type(
    code: str,
    labels: list[LabelInput],
    status: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a custom association type.

    Args:
        code: Unique association type code.
        labels: Localized labels as LabelInput items with fields locale and value.
        status: Whether the association type is enabled.
    """
    payload = {"code": code, "labels": _labels_map(labels), "status": status}
    return await get_client().create_association_type(payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Association Type")
)
async def update_association_type(
    code: str,
    labels: list[LabelInput] = [],
    status: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """Update an association type.

    Args:
        code: Association type code.
        labels: Localized labels as LabelInput items with fields locale and value.
        status: Whether the association type is enabled.
    """
    payload: dict[str, Any] = {"status": status}
    if labels:
        payload["labels"] = _labels_map(labels)
    return await get_client().update_association_type(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Patch Association Type")
)
async def patch_association_type(
    code: str,
    labels: list[LabelInput] = [],
    status: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update an association type.

    Args:
        code: Association type code.
        labels: Localized labels as LabelInput items with fields locale and value.
        status: Whether the association type is enabled.
    """
    payload: dict[str, Any] = {"status": status}
    if labels:
        payload["labels"] = _labels_map(labels)
    return await get_client().patch_association_type(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Association Type By Code", destructive=True)
)
async def delete_association_type_by_code(
    code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a user-defined association type.

    Args:
        code: Association type code.
    """
    return await get_client().delete_association_type_by_code(code, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("List Association Type Fields", read=True)
)
async def list_association_type_fields(
    type_code: str,
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List custom fields defined on an association type.

    Args:
        type_code: Association type code.
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_association_type_fields(
        type_code, get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Create Association Type Field", idempotent=False)
)
async def create_association_type_field(
    type_code: str,
    code: str,
    type: str,
    labels: list[LabelInput],
    status: bool = True,
    validation: str = "",
    is_required: bool = False,
    is_unique: bool = False,
    value_per_locale: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a field on an association type.

    Args:
        type_code: Association type code.
        code: Unique field code within the association type.
        type: Field type, such as text or number.
        labels: Localized labels as LabelInput items with fields locale and value.
        status: Whether the field is enabled.
        validation: Validation type.
        is_required: Whether the field is required on association links.
        is_unique: Whether values must be unique.
        value_per_locale: Whether values are localized.
    """
    payload: dict[str, Any] = {
        "code": code, "type": type, "labels": _labels_map(labels),
        "status": status, "is_required": is_required, "is_unique": is_unique,
        "value_per_locale": value_per_locale,
    }
    if validation:
        payload["validation"] = validation
    return await get_client().create_association_type_field(type_code, payload, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Update Association Type Field")
)
async def update_association_type_field(
    type_code: str,
    field_code: str,
    labels: list[LabelInput] = [],
    status: bool = True,
    validation: str = "",
    is_required: bool = False,
    is_unique: bool = False,
    value_per_locale: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Update a field on an association type.

    Args:
        type_code: Association type code.
        field_code: Field code.
        labels: Localized labels as LabelInput items with fields locale and value.
        status: Whether the field is enabled.
        validation: Validation type.
        is_required: Whether the field is required on association links.
        is_unique: Whether values must be unique.
        value_per_locale: Whether values are localized.
    """
    payload: dict[str, Any] = {
        "status": status, "is_required": is_required, "is_unique": is_unique,
        "value_per_locale": value_per_locale,
    }
    if labels:
        payload["labels"] = _labels_map(labels)
    if validation:
        payload["validation"] = validation
    return await get_client().update_association_type_field(type_code, field_code, payload, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Delete Association Type Field By Code", destructive=True)
)
async def delete_association_type_field_by_code(
    type_code: str,
    field_code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a field from an association type.

    Args:
        type_code: Association type code.
        field_code: Field code.
    """
    return await get_client().delete_association_type_field_by_code(type_code, field_code, get_user_token())


# =============================================================================
# Categories
# =============================================================================


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("List All Categories", read=True)
)
async def list_all_categories(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all categories.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_categories(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("Get Category By Code", read=True)
)
async def get_category_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single category by its code.

    Args:
        code: Category code.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_category_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Category", idempotent=False)
)
async def create_category(
    code: str,
    names: list[LabelInput],
    parent: str = "root",
    field_values: list[CategoryFieldValueInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a category.

    Args:
        code: Unique category code.
        names: Localized category names as LabelInput items with fields locale and value, for example [LabelInput(locale="en_US", value="Shoes")].
        parent: Parent category code. Defaults to root.
        field_values: Additional category field values. Each item has field_code, value, and optional locale; an empty locale writes a common value. Example: [CategoryFieldValueInput(field_code="description", value="Footwear", locale="en_US")].
    """
    payload: dict[str, Any] = {
        "code": code, "parent": parent,
        "additional_data": _category_additional_data(names, field_values),
    }
    return await get_client().create_category(payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Category")
)
async def update_category(
    code: str,
    names: list[LabelInput] = [],
    parent: str = "root",
    field_values: list[CategoryFieldValueInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Update a category.

    Args:
        code: Category code.
        names: Localized category names as LabelInput items with fields locale and value.
        parent: Parent category code.
        field_values: Additional category field values. Each item has field_code, value, and optional locale.
    """
    payload: dict[str, Any] = {"parent": parent}
    if names or field_values:
        payload["additional_data"] = _category_additional_data(names, field_values)
    return await get_client().update_category(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Patch Category")
)
async def patch_category(
    code: str,
    names: list[LabelInput] = [],
    parent: str = "root",
    field_values: list[CategoryFieldValueInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update a category.

    Args:
        code: Category code.
        names: Localized category names as LabelInput items with fields locale and value.
        parent: Parent category code.
        field_values: Additional category field values. Each item has field_code, value, and optional locale.
    """
    payload: dict[str, Any] = {"parent": parent}
    if names or field_values:
        payload["additional_data"] = _category_additional_data(names, field_values)
    return await get_client().patch_category(code, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Category By Code", destructive=True)
)
async def delete_category_by_code(
    code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a category by its code.

    Args:
        code: Category code.
    """
    return await get_client().delete_category_by_code(code, get_user_token())


# =============================================================================
# Simple products
# =============================================================================


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("List All Products", read=True)
)
async def list_all_products(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all simple products.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_products(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "unopim"}, annotations=_ann("Get Product By SKU", read=True)
)
async def get_product_by_sku(
    sku: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single simple product by SKU.

    Args:
        sku: Product SKU.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_product_by_sku(
        sku, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Create Product", idempotent=False)
)
async def create_product(
    sku: str,
    family: str,
    status: bool = True,
    parent: str = "",
    values: list[ProductValueInput] = [],
    additional: list[KeyValueInput] = [],
    associations: list[ProductAssociationInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a simple product.

    Args:
        sku: Product SKU; it is added automatically to the common SKU value.
        family: Attribute family code.
        status: Whether the product is enabled.
        parent: Parent product SKU for a variant, or an empty string for a standalone product.
        values: Attribute values. Each ProductValueInput has attribute_code, scalar value, optional values for multi-value attributes, and optional channel and locale. Empty channel and locale means common; channel only means channel-specific; locale only means locale-specific; both means channel-and-locale-specific. Example: [ProductValueInput(attribute_code="name", value="Red Shirt", channel="default", locale="en_US"), ProductValueInput(attribute_code="categories", values=["root"], channel="default")].
        additional: Extra product data items with key and value.
        associations: Related products. Each item has association_type, related_sku, and fields (a list of KeyValueInput items). Example: [ProductAssociationInput(association_type="related_products", related_sku="SKU-2")].
    """
    payload: dict[str, Any] = {
        "family": family,
        "status": status,
        "parent": parent or None,
        "values": _product_values(values, sku),
    }
    if additional:
        payload["additional"] = _additional_payload(additional)
    if associations:
        payload["associations"] = _associations_payload(associations)
    return await get_client().create_product(payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Update Product")
)
async def update_product(
    sku: str,
    family: str,
    values: list[ProductValueInput],
    status: bool = True,
    parent: str = "",
    additional: list[KeyValueInput] = [],
    associations: list[ProductAssociationInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Replace a simple product's data.

    Args:
        sku: Product SKU.
        family: Attribute family code required by UnoPim's full update contract.
        values: Attribute values. Each ProductValueInput has attribute_code, scalar value, optional values for multi-value attributes, and optional channel and locale. The SKU is injected automatically.
        status: Whether the product is enabled.
        parent: Parent product SKU, or an empty string for a standalone product.
        additional: Extra product data items with key and value.
        associations: Related products. Each item has association_type, related_sku, and optional fields items.
    """
    payload: dict[str, Any] = {
        "family": family, "status": status, "parent": parent or None,
        "values": _product_values(values, sku),
    }
    if additional:
        payload["additional"] = _additional_payload(additional)
    if associations:
        payload["associations"] = _associations_payload(associations)
    return await get_client().update_product(sku, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Patch Product")
)
async def patch_product(
    sku: str,
    status: bool = True,
    values: list[ProductValueInput] = [],
    additional: list[KeyValueInput] = [],
    associations: list[ProductAssociationInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update a simple product.

    Args:
        sku: Product SKU.
        status: Whether the product is enabled.
        values: Attribute values to write. Each ProductValueInput has attribute_code, scalar value, optional values for multi-value attributes, and optional channel and locale. The SKU is injected automatically.
        additional: Extra product data items with key and value.
        associations: Related products. Each item has association_type, related_sku, and optional fields items.
    """
    payload: dict[str, Any] = {"status": status}
    if values:
        payload["values"] = _product_values(values, sku)
    if additional:
        payload["additional"] = _additional_payload(additional)
    if associations:
        payload["associations"] = _associations_payload(associations)
    return await get_client().patch_product(sku, payload, get_user_token())


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Delete Product By SKU", destructive=True)
)
async def delete_product_by_sku(
    sku: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a simple product by SKU.

    Args:
        sku: Product SKU.
    """
    return await get_client().delete_product_by_sku(sku, get_user_token())


# =============================================================================
# Configurable products
# =============================================================================


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("List All Configurable Products", read=True)
)
async def list_all_configurable_products(
    include_all_fields: bool = False,
    limit: int = 0,
    ctx: Context = None,
) -> dict[str, Any]:
    """List all configurable and variant-group products.

    Args:
        include_all_fields: Return every backend field instead of the common fields.
        limit: Maximum number of records to return. Omit or pass 0 for all records.
    """
    data = await get_client().list_all_configurable_products(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=limit,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"primary", "unopim"}, annotations=_ann("Get Configurable Product By Code", read=True)
)
async def get_configurable_product_by_code(
    code: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single configurable or variant-group product.

    Args:
        code: Product SKU.
        include_all_fields: Return every backend field instead of the common fields.
    """
    return await get_client().get_configurable_product_by_code(
        code, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Create Configurable Product", idempotent=False)
)
async def create_configurable_product(
    sku: str,
    type: str = "configurable",
    family: str = "",
    parent: str = "",
    status: bool = True,
    super_attributes: list[str] = [],
    variant_structure: str = "",
    values: list[ProductValueInput] = [],
    additional: list[KeyValueInput] = [],
    associations: list[ProductAssociationInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a configurable product or a variant-group child product.

    Args:
        sku: Product SKU.
        type: Product type, either configurable or variant_group.
        family: Attribute family code; required for a configurable product.
        parent: Parent configurable product SKU; required for a variant_group.
        status: Whether the product is enabled.
        super_attributes: Attribute codes used to generate variants.
        variant_structure: Variant structure code from the family, or an empty string.
        values: Attribute values. Each ProductValueInput has attribute_code, scalar value, optional values, and optional channel and locale. The SKU is injected automatically. Example: [ProductValueInput(attribute_code="name", value="T-Shirt", channel="default", locale="en_US")].
        additional: Extra product data items with key and value.
        associations: Related products. Each item has association_type, related_sku, and optional fields items.
    """
    if type == "configurable" and not family:
        raise ValueError("family is required for a configurable product")
    if type == "variant_group" and not parent:
        raise ValueError("parent is required for a variant_group product")
    payload: dict[str, Any] = {
        "type": type, "status": status, "parent": parent or None,
        "values": _product_values(values, sku),
    }
    if family:
        payload["family"] = family
    if super_attributes:
        payload["super_attributes"] = super_attributes
    if variant_structure:
        payload["variant_structure"] = variant_structure
    if additional:
        payload["additional"] = _additional_payload(additional)
    if associations:
        payload["associations"] = _associations_payload(associations)
    return await get_client().create_configurable_product(payload, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Update Configurable Product")
)
async def update_configurable_product(
    code: str,
    family: str,
    values: list[ProductValueInput],
    status: bool = True,
    parent: str = "",
    additional: list[KeyValueInput] = [],
    associations: list[ProductAssociationInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Replace a configurable product's data.

    Args:
        code: Product SKU.
        family: Attribute family code required by UnoPim's full update contract.
        values: Attribute values. Each ProductValueInput has attribute_code, scalar value, optional values, and optional channel and locale. The SKU is injected automatically.
        status: Whether the product is enabled.
        parent: Parent product SKU, if applicable.
        additional: Extra product data items with key and value.
        associations: Related products. Each item has association_type, related_sku, and optional fields items.
    """
    payload: dict[str, Any] = {
        "family": family, "status": status, "parent": parent or None,
        "values": _product_values(values, code),
    }
    if additional:
        payload["additional"] = _additional_payload(additional)
    if associations:
        payload["associations"] = _associations_payload(associations)
    return await get_client().update_configurable_product(code, payload, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Patch Configurable Product")
)
async def patch_configurable_product(
    code: str,
    status: bool = True,
    values: list[ProductValueInput] = [],
    additional: list[KeyValueInput] = [],
    associations: list[ProductAssociationInput] = [],
    ctx: Context = None,
) -> dict[str, Any]:
    """Partially update a configurable product.

    Args:
        code: Product SKU.
        status: Whether the product is enabled.
        values: Attribute values to write. Each ProductValueInput has attribute_code, scalar value, optional values, and optional channel and locale. The SKU is injected automatically.
        additional: Extra product data items with key and value.
        associations: Related products. Each item has association_type, related_sku, and optional fields items.
    """
    payload: dict[str, Any] = {"status": status}
    if values:
        payload["values"] = _product_values(values, code)
    if additional:
        payload["additional"] = _additional_payload(additional)
    if associations:
        payload["associations"] = _associations_payload(associations)
    return await get_client().patch_configurable_product(code, payload, get_user_token())


@mcp.tool(
    tags={"advanced", "unopim"}, annotations=_ann("Delete Configurable Product By Code", destructive=True)
)
async def delete_configurable_product_by_code(
    code: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a configurable or variant-group product.

    Args:
        code: Product SKU.
    """
    return await get_client().delete_configurable_product_by_code(code, get_user_token())


# =============================================================================
# Entry point
# =============================================================================


def main():
    """Run the MCP server."""
    if not os.getenv("UNOPIM_BASE_URL"):
        print("ERROR: UNOPIM_BASE_URL environment variable is required", file=sys.stderr)
        print("Example: export UNOPIM_BASE_URL=http://unopim-app:80", file=sys.stderr)
        sys.exit(1)

    if not os.getenv("UNOPIM_PUBLIC_URL"):
        print("ERROR: UNOPIM_PUBLIC_URL environment variable is required", file=sys.stderr)
        print("Example: export UNOPIM_PUBLIC_URL=https://unopim.selfhostingbox.com", file=sys.stderr)
        sys.exit(1)

    port_env = os.getenv("MCP_SERVER_PORT")
    if not port_env:
        print("ERROR: MCP_SERVER_PORT environment variable is required", file=sys.stderr)
        print("Example: export MCP_SERVER_PORT=9295", file=sys.stderr)
        sys.exit(1)

    host = "0.0.0.0"
    port = int(port_env)
    path = "/mcp"
    if IS_STATEFUL:
        app = mcp.http_app(path=path)
    else:
        app = mcp.http_app(path=path, stateless_http=True)
    app = AuthMiddleware(app)
    print(f"Starting UnoPim MCP server on http://{host}:{port}{path}")
    import uvicorn

    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
