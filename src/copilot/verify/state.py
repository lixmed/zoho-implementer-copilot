"""What the org looks like right now, for `verify` and `drift`. Read-only, settings only.

Function code is compared in memory. Only its hash is written to disk.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from copilot.deluge.orgcode import normalized
from copilot.impact import collect
from copilot.impact.schema import SourceStatus
from copilot.zoho import metadata
from copilot.zoho.client import ZohoReadClient


class OrgState(BaseModel):
    org: str
    environment: str
    zoho_org_id: str | None = None
    taken_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    modules: list[dict] = Field(default_factory=list)
    fields: dict[str, list[dict]] = Field(default_factory=dict)  # module -> fields with options
    layouts: dict[str, list[dict]] = Field(default_factory=dict)
    workflows: list[dict] = Field(default_factory=list)
    field_updates: list[dict] = Field(default_factory=list)
    blueprints: list[dict] = Field(default_factory=list)
    functions: list[dict] = Field(default_factory=list)  # id, api_name, category, code_sha
    sources: list[SourceStatus] = Field(default_factory=list)

    def source(self, area: str) -> str:
        return next((s.status for s in self.sources if s.area == area), "failed")

    def field(self, module: str, api_name: str) -> dict | None:
        return next((f for f in self.fields.get(module, []) if f["api_name"] == api_name), None)


class NoCrm(BaseModel):
    """In place of the org, for a project that uses other Zoho apps but not CRM."""

    slug: str
    environment: str
    zoho_org_id: str | None = None


def sha(code: str | None) -> str | None:
    return hashlib.sha256(normalized(code).encode()).hexdigest() if code is not None else None


def read_state(
    org, reader: ZohoReadClient, modules: set[str]
) -> tuple[OrgState, dict[str, str | None], collect.OrgWide]:
    """(state, code of each function by name, the org-wide data for reuse). Always reads fresh."""
    reader.clear_cache()
    rows = metadata.list_modules(reader)
    s = OrgState(
        org=org.slug, environment=org.environment, zoho_org_id=org.zoho_org_id, modules=rows
    )
    existing = {m["api_name"] for m in rows}
    for module in sorted(modules & existing):
        s.fields[module], status = _fields(reader, module)
        s.sources.append(status)
        s.layouts[module], status = collect.layouts(reader, module)
        s.sources.append(status)
    wide = collect.collect_org(reader, rows)
    s.workflows, s.field_updates, s.blueprints = wide.workflows, wide.field_updates, wide.blueprints
    s.functions = [
        {"id": f.id, "api_name": f.api_name, "category": f.category, "code_sha": sha(f.code)}
        for f in wide.functions
    ]
    s.sources += wide.sources
    return s, {f.api_name: f.code for f in wide.functions}, wide


def _fields(reader: ZohoReadClient, module: str) -> tuple[list[dict], SourceStatus]:
    area = f"fields of {module}"
    try:
        rows = metadata.get_fields(reader, module)
        for f in rows:
            if "picklist" in str(f.get("data_type")):
                keys = ("id", "display_value", "actual_value", "type")
                values = metadata.get_picklist_values(reader, module, str(f["id"]))
                f["pick_list_values"] = [{k: v[k] for k in keys if k in v} for v in values]
    except collect.ERRORS as exc:
        return [], SourceStatus(area=area, status="failed", detail=collect.reason(exc))
    return rows, SourceStatus(area=area, status="checked", count=len(rows))
