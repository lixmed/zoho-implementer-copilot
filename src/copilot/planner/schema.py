"""plan.json schema. The LLM fills this in; the server validates it.

Design rules:
- Every item, question and ticket cites `sources`: requirement unit ids (traceability).
- Coverage is COMPUTED by the server from those citations, never claimed by the LLM.
- `delivery` (api / handoff / decision) is DERIVED from the Phase 0 coverage table,
  so the plan can't promise API automation Zoho doesn't offer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ItemId = Annotated[str, Field(pattern=r"^P-\d{3,}$", description="e.g. P-001; keep ids stable")]
SourceIds = Annotated[
    list[str],
    Field(min_length=1, description="requirement unit ids this item comes from, e.g. 'kickoff:3'"),
]

FieldType = Literal[
    "text", "textarea", "email", "phone", "picklist", "multiselectpicklist", "date",
    "datetime", "integer", "bigint", "double", "currency", "percent", "boolean", "lookup",
    "website", "autonumber", "formula", "fileupload", "rollup_summary", "multi_user_lookup",
]  # fmt: skip


class _Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: ItemId
    title: str
    rationale: str = Field(description="why, in terms the client would understand")
    sources: SourceIds
    depends_on: list[str] = Field(default_factory=list)
    estimate_minutes: int = Field(ge=0, description="implementer effort to build and test")
    acceptance_test: str | None = Field(
        default=None, description="how the client verifies it in UAT, one or two steps"
    )
    addresses: list[str] = Field(
        default_factory=list, description="ids of impact findings (F-...) this takes care of"
    )


class LayoutPlacement(BaseModel):  # for FieldItem.placement
    model_config = ConfigDict(extra="forbid")
    layout: str = "Standard"
    section: str
    required: bool = False


class FieldItem(_Item):
    kind: Literal["field"] = "field"
    module: str = Field(description="module api_name, existing or created in this plan")
    field_label: str
    api_name: str = Field(description="proposed api_name; Zoho derives it from the label")
    data_type: FieldType
    picklist_values: list[str] = Field(default_factory=list)
    lookup_module: str | None = None
    length: int | None = None
    placement: list[LayoutPlacement] = Field(default_factory=list)


class PicklistChangeItem(_Item):
    kind: Literal["picklist_change"] = "picklist_change"
    module: str
    field_api_name: str
    add_values: list[str] = Field(default_factory=list)
    rename_values: dict[str, str] = Field(default_factory=dict)
    retire_values: list[str] = Field(default_factory=list)


class ModuleItem(_Item):
    kind: Literal["module"] = "module"
    singular_label: str
    plural_label: str
    api_name: str
    profiles: list[str] = Field(default_factory=lambda: ["Administrator"])


class FieldPlacement(BaseModel):
    """Structured layout change the Builder can apply: put a field in a section, set required."""

    model_config = ConfigDict(extra="forbid")
    field: str = Field(
        description="field api_name in this module (existing or created in this plan)"
    )
    section: str = Field(description="existing section label in the layout")
    required: bool = False


class LayoutItem(_Item):
    kind: Literal["layout"] = "layout"
    module: str
    layout: str
    create_new: bool = Field(description="true = new layout (UI only); false = edit existing")
    changes: list[str] = Field(description="sections/fields to add, move, make required")
    field_placements: list[FieldPlacement] = Field(
        default_factory=list,
        description="structured version of `changes`; needed for the Builder to apply it via API",
    )


class FieldUpdateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(description="field api_name in the rule's module")
    value: str | list[str]


class TaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str
    due_in_days: int = Field(ge=0, description="due date = trigger time + N days")
    priority: Literal["Highest", "High", "Normal", "Low", "Lowest"] = "High"


class WorkflowAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["field_update", "email_notification", "task", "webhook", "function"]
    details: str
    uses_fields: list[str] = Field(default_factory=list, description="'Module.Field_Api_Name'")
    field_update: FieldUpdateSpec | None = Field(
        default=None, description="needed to apply via API"
    )
    task: TaskSpec | None = Field(default=None, description="needed to apply via API")
    function: str | None = Field(
        default=None,
        description="api_name of an automation function already in the org (type=function). "
        "EXPERIMENTAL: the rule is always created INACTIVE; check argument mapping in Zoho before activating.",
    )

    def api_ready(self) -> bool:
        """Field updates and tasks have verified formats; function attachment is experimental."""
        return (
            (self.type == "field_update" and self.field_update is not None)
            or (self.type == "task" and self.task is not None)
            or (self.type == "function" and bool(self.function))
        )


class WorkflowCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(description="field api_name in the rule's module")
    # equal / contains / greater_than appear in Zoho's workflow samples; the others follow
    # the same naming and are confirmed on the first sandbox run.
    comparator: Literal["equal", "not_equal", "contains", "greater_than", "less_than"]
    value: str | list[str] = Field(description='use "${NOTEMPTY}" for "is not empty"')


class WorkflowItem(_Item):
    kind: Literal["workflow"] = "workflow"
    module: str
    trigger: Literal["create", "edit", "create_or_edit", "field_update", "date", "delete"]
    criteria: str = Field(description="plain-language condition, with field api_names")
    criteria_fields: list[str] = Field(default_factory=list, description="'Module.Field'")
    actions: list[WorkflowAction] = Field(min_length=1)
    conditions: list[WorkflowCondition] = Field(
        default_factory=list, description="structured criteria; needed to apply via API"
    )
    condition_operator: Literal["and", "or"] = "and"
    active: bool = Field(
        default=True,
        description="create the rule active; rules with a function action are always created inactive",
    )

    @property
    def creates_inactive(self) -> bool:
        return not self.active or any(a.type == "function" for a in self.actions)

    def api_ready(self) -> bool:
        return (
            self.trigger in ("create", "edit", "create_or_edit", "delete")
            and bool(self.conditions)
            and all(a.api_ready() for a in self.actions)
        )


class FunctionItem(_Item):
    kind: Literal["function"] = "function"
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    category: Literal[
        "automation", "button", "standalone", "validation", "related_list", "schedule"
    ]
    purpose: str
    arguments: dict[str, str] = Field(
        default_factory=dict, description="arg name -> source, e.g. 'deal_id': 'Deals.id'"
    )
    uses_fields: list[str] = Field(default_factory=list, description="'Module.Field_Api_Name'")
    connections: list[str] = Field(default_factory=list, description="connection link names")


OtherApp = Annotated[
    str,
    Field(pattern=r"^[a-z][a-z0-9_]{1,30}$", description="app of a connection from list_apps, e.g. books, "
          "creator, people, desk, recruit, inventory, bigin"),
]  # fmt: skip


class AppFieldItem(_Item):
    """A field in another Zoho app. Books: built through the API (experimental). Every other app: a
    step in the handoff pack, done by hand or by an agent in the browser."""

    kind: Literal["app_field"] = "app_field"
    app: OtherApp
    where: str = Field(description="books: entity such as invoice or contact; creator: "
                       "'<app link name>/<form link name>'; other apps: the form or module name from get_app_setup")  # fmt: skip
    label: str
    data_type: str = Field(description="books: string, number, amount, date, dropdown, check_box, "
                           "multiline, email, url, phone, percent, decimal; other apps: as in their UI")  # fmt: skip
    options: list[str] = Field(default_factory=list)
    required: bool = False


class AppFunctionItem(_Item):
    """Deluge that runs in another Zoho app. Books: saved through the API, never attached to a
    workflow automatically. Every other app: placed from the handoff pack, by hand or by an agent
    in the browser."""

    kind: Literal["app_function"] = "app_function"
    app: OtherApp
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    where: str = Field(
        description="books: entity; creator: app link name; other apps: form or module"
    )
    purpose: str
    runs_when: str = Field(
        description="what starts it: a workflow, a button, a schedule, a form event"
    )
    connections: list[str] = Field(default_factory=list, description="connection link names")


class ValueMap(BaseModel):
    """One target field, filled from a source field or with a fixed text."""

    model_config = ConfigDict(extra="forbid")
    target: str = Field(pattern=r"^\w+$", description="api or link name in the target app")
    source: str | None = Field(
        default=None, pattern=r"^\w+(\.\w+)?$",
        description="field in the source app. A lookup holds an id and a name: Account_Name.name, Account_Name.id",
    )  # fmt: skip
    constant: str | None = None

    @model_validator(mode="after")
    def _one(self) -> ValueMap:
        if (self.source is None) == (self.constant is None):
            raise ValueError("give either `source` or `constant`")
        return self


class Find(BaseModel):
    """For a target field that needs the id of another record there, such as the customer of an
    invoice. The mapped value is searched, and exactly one record must have it."""

    model_config = ConfigDict(extra="forbid")
    where: str = Field(
        pattern=r"^[\w/-]+$",
        description="module, form or entity of the target app: contact, item, Accounts; creator: '<app>/<form>'",
    )  # fmt: skip
    by: str = Field(pattern=r"^\w+$", description="field there: contact_name, email, sku")
    report: str | None = Field(default=None, pattern=r"^\w+$", description="creator only: the report to search")  # fmt: skip
    if_missing: Literal["stop", "create"] = Field(
        default="stop", description="stop: nothing is sent, and the outcome says what was missing")  # fmt: skip
    new_fields: list[ValueMap] = Field(
        default_factory=list, description="with create: more fields of the new record. `by` is filled already")  # fmt: skip


class FieldMap(ValueMap):
    find: Find | None = None


class LineMap(BaseModel):
    """The lines of an order, invoice or form: one line in the target for each line of the source."""

    model_config = ConfigDict(extra="forbid")
    source: str | None = Field(
        default=None, pattern=r"^\w+$",
        description="subform or line items of the source record. Leave it out for one line that is filled from the record itself",
    )  # fmt: skip
    related_list: bool = Field(default=False, description="crm: `source` is a related list, such as the Products of a deal")  # fmt: skip
    target: str = Field(default="line_items", pattern=r"^\w+$", description="line_items in Books and Inventory, or a subform")  # fmt: skip
    mapping: list[FieldMap] = Field(min_length=1, description="`source` names a field of the line")

    @model_validator(mode="after")
    def _named(self) -> LineMap:
        if self.related_list and not self.source:
            raise ValueError("related_list needs `source`, the name of the related list")
        return self


AnyApp = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,30}$", description="crm, or an app from list_apps")]  # fmt: skip


class IntegrationItem(_Item):
    """When something happens in one Zoho app, create or update a record in another. The code lives in
    `function`, a separate item of this plan that runs in the source app. draft_integration writes
    its first version from the mapping."""

    kind: Literal["integration"] = "integration"
    source_app: AnyApp
    source_where: str = Field(
        pattern=r"^[\w/-]+$", description="module, form or entity; creator: '<app>/<form>'"
    )
    event: str = Field(description="what starts it, e.g. 'the deal is won'")
    target_app: AnyApp
    target_where: str = Field(
        pattern=r"^[\w/-]+$", description="module, form or entity; creator: '<app>/<form>'"
    )
    function: str = Field(
        pattern=r"^[a-z][a-z0-9_]*$", description="name of the function item with the code"
    )
    connection: str = Field(pattern=r"^[a-z][a-z0-9_]{0,49}$", description="connection link name")
    mapping: list[FieldMap] = Field(min_length=1)
    lines: LineMap | None = Field(default=None, description="for records with lines: invoices, orders, subforms")  # fmt: skip
    store_id_in: str | None = Field(
        default=None, pattern=r"^\w+$",
        description="field of the source record that keeps the new record's id, so running twice is harmless",
    )  # fmt: skip
    action: Literal["create", "update", "update_or_create"] = Field(
        default="create", description="update: does nothing if there is no linked or matching record")  # fmt: skip
    match_by: str | None = Field(
        default=None, pattern=r"^\w+$",
        description="target field of the mapping that finds the record when no id is stored yet, e.g. Email",
    )  # fmt: skip
    target_report: str | None = Field(
        default=None, pattern=r"^\w+$", description="creator only: records are found and updated through a report")  # fmt: skip
    last_sent_in: str | None = Field(
        default=None, pattern=r"^\w+$",
        description="text field of the source record. Nothing is sent when nothing changed, which stops two apps "
        "from starting each other forever",
    )  # fmt: skip
    result_in: str | None = Field(
        default=None, pattern=r"^\w+$", description="text field of the source record for the outcome, so failures are seen")  # fmt: skip


class ScopeReason(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str
    reason: str


class ConnectionItem(_Item):
    kind: Literal["connection"] = "connection"
    service: str = Field(description="e.g. 'Zoho Books', 'Google Sheets', 'Custom: Acme API'")
    connection_name: str
    link_name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,49}$")
    scopes: list[ScopeReason] = Field(min_length=1, description="minimum scopes, each justified")


class UiOnlyItem(_Item):
    """Settings with no public API (validation rules, buttons, blueprints, related lists...)."""

    kind: Literal["validation_rule", "custom_button", "blueprint", "related_list", "other_ui"]
    module: str | None = None
    steps_hint: str = Field(description="what to configure; the handoff pack turns it into clicks")


PlanItem = Annotated[
    FieldItem | PicklistChangeItem | ModuleItem | LayoutItem | WorkflowItem | FunctionItem
    | ConnectionItem | UiOnlyItem | AppFieldItem | AppFunctionItem | IntegrationItem,
    Field(discriminator="kind"),
]  # fmt: skip


class ClientQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^Q-\d{3,}$")
    question: str
    why_it_matters: str
    options: list[str] = Field(default_factory=list, description="suggested answers, if any")
    blocks: list[str] = Field(default_factory=list, description="plan item ids waiting on this")
    sources: SourceIds
    addresses: list[str] = Field(
        default_factory=list, description="ids of impact findings (F-...) this takes care of"
    )


class DevTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^T-\d{3,}$")
    title: str
    description: str
    acceptance_criteria: list[str] = Field(min_length=1)
    related_items: list[str] = Field(default_factory=list)
    estimate_hours: float = Field(ge=0)
    sources: SourceIds
    addresses: list[str] = Field(
        default_factory=list, description="ids of impact findings (F-...) this takes care of"
    )


class OutOfScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_id: str = Field(description="one unit, or several in a row of one document: 'chat:12-57'")
    reason: str = Field(description="e.g. 'greeting', 'already exists in org', 'not a CRM need'")
    nothing_asked: bool = Field(
        default=False,
        description="true if the client asks for nothing here (small talk, thanks, an explanation). "
        "It is then not listed under 'Not included' in the document for the client",
    )


class AcceptedRisk(BaseModel):
    """An impact finding that is deliberately left as it is."""

    model_config = ConfigDict(extra="forbid")
    finding_id: str
    reason: str = Field(min_length=10, description="why it is fine to leave it, for the client")


class PlanDraft(BaseModel):
    """What the LLM submits."""

    model_config = ConfigDict(extra="forbid")
    summary: str = Field(description="3-5 sentences, client-readable")
    items: list[PlanItem] = Field(default_factory=list)
    questions: list[ClientQuestion] = Field(default_factory=list)
    tickets: list[DevTicket] = Field(default_factory=list)
    out_of_scope: list[OutOfScope] = Field(default_factory=list)
    accepted_risks: list[AcceptedRisk] = Field(default_factory=list)


Delivery = Literal["api", "handoff", "decision"]
CoverageStatus = Literal["covered", "needs_clarification", "out_of_scope", "not_addressed"]


class CoverageEntry(BaseModel):
    unit_id: str
    status: CoverageStatus
    refs: list[str] = Field(default_factory=list)
    note: str | None = None
    nothing_asked: bool = False


class Issue(BaseModel):
    level: Literal["error", "warning"]
    ref: str | None = None
    message: str


class ImpactRef(BaseModel):
    """Which impact analysis the plan was checked against."""

    version: int
    change: str
    headline: str
    complete: bool


class Plan(PlanDraft):
    """A saved plan version: the draft plus everything the server computed."""

    model_config = ConfigDict(extra="forbid")
    project: str
    version: int
    org: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    based_on_version: int | None = None
    requirements_sha256: str | None = None  # of the requirement units it was written for
    delivery: dict[str, Delivery] = Field(default_factory=dict)
    coverage: list[CoverageEntry] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    impact: list[ImpactRef] = Field(default_factory=list)
