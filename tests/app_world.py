"""Plan items and connected apps in memory, for the tests of what is built in other Zoho apps."""

from copilot.apps.connection import AppConnection
from copilot.apps.setup import AppSetup
from copilot.planner import schema
from copilot.planner.validate import OrgMetadata

_KINDS = {
    "integration": schema.IntegrationItem, "command": schema.CommandItem, "pull": schema.PullItem,
    "app_workflow": schema.AppWorkflowItem, "app_module": schema.AppModuleItem, "app_field": schema.AppFieldItem,
    "app_function": schema.AppFunctionItem, "connection": schema.ConnectionItem,
}  # fmt: skip
HOSTS = {"people": "https://people.zoho.com"}


def item(kind, id_, **rest):
    base = {"kind": kind, "id": id_, "title": rest.pop("title", id_), "rationale": "r", "sources": ["r:1"], "estimate_minutes": 5}  # fmt: skip
    return _KINDS[kind].model_validate(base | rest)


def connection(link="people_conn", *scopes, id_="P-090"):
    scopes = scopes or ["ZohoPeople.fullaccess.all"]
    return item("connection", id_, service="Zoho", connection_name=link, link_name=link,
                scopes=[{"scope": s, "reason": "r"} for s in scopes])  # fmt: skip


def function(name, app="creator", where="desk", links=(), id_="P-091"):
    return item("app_function", id_, app=app, name=name, where=where, purpose="x", runs_when="x", connections=list(links))  # fmt: skip


def rule(runs, app="creator", where="desk/Request", trigger="edit", id_="P-092", **rest):
    return item("app_workflow", id_, app=app, where=where, trigger=trigger, runs=runs, **rest)


def rows(*fields):
    """(name, type) or (name, type, more) -> the fields of a form."""
    return [{"link_name": n, "display_name": n.replace("_", " "), "type": t, "mandatory": False} | (more[0] if more else {})
            for n, t, *more in fields]  # fmt: skip


def lookup(form):
    return {"ref_form": form, "is_lookup_field": True}


def custom(*fields):
    """Books: (label, type) or (label, type, more) -> custom fields of an entity."""
    return [{"field_id": str(4600 + i), "label": n, "api_name": "cf_" + n.lower().replace(" ", "_"), "data_type": t, "is_active": True}
            | (more[0] if more else {}) for i, (n, t, *more) in enumerate(fields)]  # fmt: skip


def connected(app, account="600001", **parts):
    c = AppConnection(slug=app, app=app, name=app, dc="us", accounts_server="https://accounts.zoho.com",
                      api_domain=HOSTS.get(app, "https://www.zohoapis.com"), scopes=[], account=account)  # fmt: skip
    return AppSetup(c, **parts)


def world(creator=None, books=None, people=None, modules=(), reports=(), **crm):
    """`creator`: app -> form -> rows(...). `books`: entity -> custom(...). `people`: form -> rows(...)."""
    apps = []
    if creator is not None:
        apps.append(connected("creator", "acme", apps={
            app: {"name": app, "forms": {f: {"name": f, "fields": r} for f, r in forms.items()}, "reports": list(reports)}
            for app, forms in creator.items()}))  # fmt: skip
    if books is not None:
        fields = {e: [] for e in ("invoice", "contact", "item", "estimate", "salesorder", "purchaseorder", "bill")}  # fmt: skip
        apps.append(connected("books", fields=fields | books, modules=[{"module_api_name": m} for m in modules]))  # fmt: skip
    if people is not None:
        apps.append(connected("people", "people", forms={f: {"name": f, "custom": False, "fields": r} for f, r in people.items()}))  # fmt: skip
    return OrgMetadata(fields_by_module={m: set(f) for m, f in crm.items()}, details=crm, apps=apps)
