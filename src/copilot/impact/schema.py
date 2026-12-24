"""What goes into an impact analysis (ChangeIntent) and what comes out (ImpactReport).

The model fills in a ChangeIntent from the client's sentence. Everything in the report is computed
by code from the org's metadata: the model explains findings, it never adds, drops or re-ranks them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from copilot.planner.schema import SourceIds

ChangeKind = Literal[
    "hide_field", "delete_field", "rename_field", "change_field_type", "require_field",
    "rename_picklist_value", "remove_picklist_value", "deactivate_workflow",
    "delete_form", "delete_report",
]  # fmt: skip
Severity = Literal["high", "medium", "low"]
Confidence = Literal["exact", "heuristic"]

VALUE_KINDS = ("rename_picklist_value", "remove_picklist_value")
# kind -> (needed, optional)
_INPUTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "hide_field": (("module", "field"), ()),
    "delete_field": (("module", "field"), ()),
    "rename_field": (("module", "field", "new_name"), ()),
    "change_field_type": (("module", "field", "new_type"), ()),
    "require_field": (("module", "field"), ()),
    "rename_picklist_value": (("module", "value", "new_name"), ("field",)),
    "remove_picklist_value": (("module", "value"), ("field",)),
    "deactivate_workflow": (("workflow",), ("module",)),
    "delete_form": (("module",), ()),
    "delete_report": (("creator_app", "report"), ()),
}


class ChangeIntent(BaseModel):
    """One requested change to existing setup in CRM, in a Creator app if `creator_app` is set, or in
    another Zoho app if `app` is set. Use the client's own words for names when the exact api_name is
    unknown: the server looks them up and asks back if more than one fits."""

    model_config = ConfigDict(extra="forbid")
    kind: ChangeKind
    sources: SourceIds
    creator_app: str | None = Field(
        default=None, description="Creator app that changes. Leave it out for a change in CRM"
    )
    app: str | None = Field(
        default=None, description="books, inventory, people, desk, ...: the app that changes (list_apps). "
        "Leave it out for CRM and Creator",
    )  # fmt: skip
    module: str | None = Field(
        default=None, description="module name, e.g. 'Deals' or 'invoices'. In Creator and People: the form"
    )  # fmt: skip
    field: str | None = Field(default=None, description="field api_name, label or id")
    value: str | None = Field(default=None, description="picklist value or its id")
    workflow: str | None = Field(default=None, description="workflow rule name or id")
    report: str | None = Field(default=None, description="Creator report")
    new_name: str | None = Field(default=None, description="new label or new picklist value")
    new_type: str | None = Field(default=None, description="new field type")

    @model_validator(mode="after")
    def _right_inputs(self) -> ChangeIntent:
        self.app = None if (self.app or "").strip().lower() in ("", "crm") else self.app.strip().lower()  # fmt: skip
        if self.app == "creator" and not self.creator_app:
            raise ValueError("for a change in Zoho Creator give the app's name in creator_app")
        if self.app == "creator":
            self.app = None
        if self.app and self.creator_app:
            raise ValueError("give one of `app` and `creator_app`, not both")
        if self.app and self.kind == "deactivate_workflow":
            raise ValueError(f"for {self.app} this tool can read at most the names of its workflows, not what they do")  # fmt: skip
        needed, optional = _INPUTS[self.kind]
        given = {k for k in ("module", "field", "value", "workflow", "report", "new_name",
                             "new_type", "creator_app")
                 if (getattr(self, k) or "").strip()}  # fmt: skip
        missing = [k for k in needed if k not in given]
        if self.kind == "delete_form" and not (self.app or self.creator_app):
            missing.append("app or creator_app")
        if missing:
            raise ValueError(f"{self.kind} needs: {', '.join(missing)}")
        if extra := sorted(given - {"creator_app"} - set(needed) - set(optional)):
            raise ValueError(f"{self.kind} does not use: {', '.join(extra)}")
        return self


class Target(BaseModel):
    """The thing that changes, as it exists in the org."""

    node: str
    label: str  # for people, e.g. "Deals.Stage = Negotiation"
    module: str | None = None
    field: str | None = None
    field_label: str | None = None
    value: str | None = None  # actual_value
    value_names: list[str] = Field(default_factory=list)  # display and actual
    workflow_id: str | None = None
    creator_app: str | None = None
    app: str | None = None  # neither this nor creator_app: the change is in CRM
    report: str | None = None


class Unresolved(BaseModel):
    """The client's words fit nothing, or more than one thing. Somebody has to say which."""

    resolved: Literal[False] = False
    why: str
    candidates: list[dict] = Field(default_factory=list)
    question_for_client: str
    sources: list[str] = Field(default_factory=list)


class SourceStatus(BaseModel):
    area: str
    status: Literal["checked", "partial", "failed"]
    count: int = 0
    detail: str | None = None


class Usage(BaseModel):
    since: str
    till: str
    trigger_count: int | None = None  # Zoho reports "-" for some triggers
    actions_run: int = 0
    reset_time: str | None = None

    def text(self) -> str:
        period = f"between {self.since} and {self.till}"
        if self.trigger_count is not None:
            out = f"triggered {self.trigger_count} times {period}"
        else:
            out = f"its actions ran {self.actions_run} times {period} (Zoho gives no trigger count)"
        reset = (self.reset_time or "")[:10]
        return out + (f"; counter was reset on {reset}" if reset > self.since else "")


class FunctionSource(BaseModel):
    """Kept in memory only. Raw code is never written to the project folder or sent to the model."""

    id: str
    api_name: str
    category: str | None = None
    code: str | None = None
    where: str | None = None  # the module or form it belongs to, if the app says so
    active: bool = True
    by_line: bool = (
        False  # not pure Deluge (a Creator export): a stray quote must not hide the rest
    )
    label: str | None = None  # how reports name it, if its category and name don't say enough
    own_app: str | None = None  # the Creator app it is in: a workspace has many
    started_by: list[str] = Field(default_factory=list)  # as far as it can be seen


class Snapshot(BaseModel):
    """Everything the analysis looks at. Same snapshot + same change = same findings."""

    org: str
    environment: str
    taken_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    modules: list[dict] = Field(default_factory=list)
    fields: list[dict] = Field(default_factory=list)  # of the module that changes
    layouts: list[dict] = Field(default_factory=list)  # of the module that changes
    workflows: list[dict] = Field(default_factory=list)
    field_updates: list[dict] = Field(default_factory=list)
    blueprints: list[dict] = Field(default_factory=list)
    functions: list[FunctionSource] = Field(default_factory=list)
    other_apps: list[FunctionSource] = Field(default_factory=list)  # their code that uses CRM
    usage: dict[str, Usage] = Field(default_factory=dict)
    sources: list[SourceStatus] = Field(default_factory=list)


class Finding(BaseModel):
    id: str
    node: str = ""  # the thing in the org, as in the graph
    severity: Severity
    confidence: Confidence
    what: str
    where: str
    evidence: list[str]
    severity_rule: str
    used_by: list[str] = Field(default_factory=list)
    recent_usage: str | None = None
    other_apps: list[str] = Field(default_factory=list)  # what this function does with other apps
    suggested_action: str
    estimate_minutes: tuple[int, int]


class NotChecked(BaseModel):
    area: str
    why: str


class ImpactReport(BaseModel):
    project: str
    version: int = 0
    org: str
    environment: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    snapshot_taken_at: datetime
    snapshot_sha256: str
    intent: ChangeIntent
    target: Target
    complete: bool
    headline: str
    findings: list[Finding] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    checked: list[SourceStatus] = Field(default_factory=list)
    not_checked: list[NotChecked] = Field(default_factory=list)
    estimate_minutes: tuple[int, int] = (0, 0)

    @property
    def change_key(self) -> tuple[str, str]:
        return self.intent.kind, self.target.node

    def high(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "high"]
