"""Fake Zoho Creator and Zoho Books for the demo and the tests. Shapes follow Zoho's API docs and
published OpenAPI files. Invented data only."""

from __future__ import annotations

import re

import httpx

API = "https://www.zohoapis.com"

BOOKS_SCRIPT = """deal = zoho.crm.getRecordById("Deals", invoice.get("cf_deal_id").toLong(), "crm_conn");
if(deal.get("Stage") == "Negotiation")
{
	info "invoice for Omar Haddad is too early";
}
"""
PUSH_INVOICE = """void automation.push_invoice(String deal_id)
{
	deal = zoho.crm.getRecordById("Deals", deal_id.toLong());
	if(deal.get("Stage") == "Negotiation")
	{
		return;
	}
	data = Map();
	data.put("customer_id", deal.get("Books_Id"));
	data.put("custom_fields", {{"api_name":"cf_deal_id","value":deal_id}});
	zoho.books.createRecord("invoices", "600001", data, "books_conn");
	viewing = Map();
	viewing.put("Property_Name", deal.get("Deal_Name"));
	viewing.put("Agent_Mail", "x");
	zoho.creator.createRecord("acme", "viewings", "Viewing", viewing, Map(), "creator_conn");
}
"""
DS_EXPORT = """/*
 * Author : acme
 */
application "Viewings"
{
	date format = "dd-MMM-yyyy"
	forms
	{
		form Viewing
		{
			displayname = "Viewing"
			Stage
			(
				type = picklist
				values = {"Planned", "Negotiation"}
			)
			actions
			{
				on add
				{
					success
					(
						deal = zoho.crm.getRecordById("Deals", input.Deal_Id);
						if(deal.get("Stage") == "Negotiation")
						{
							sendmail
							[
								from : zoho.adminuserid
								to : "sara@client.test"
							]
						}
					)
				}
			}
		}
	}
}
"""


class FakeCreator:
    def __init__(self):
        self.apps = {
            "viewings": {
                "name": "Viewings",
                "forms": {
                    "Viewing": [
                        {"link_name": "Property_Name", "display_name": "Property", "type": 1, "mandatory": True},
                        {"link_name": "Viewing_Date", "display_name": "Date", "type": 10, "mandatory": True},
                        {"link_name": "Deal", "display_name": "Deal", "type": 31, "is_integration": True, "mandatory": False},
                    ]
                },
                "reports": ["All_Viewings"],
            }
        }  # fmt: skip
        self.broken: dict[str, int] = {}  # part of a path -> HTTP status

    def import_app(self, link: str, text: str) -> None:
        """What Creator would show after "Import from file". The file is read with the parser that
        was made for exports of real apps, so this says nothing about Creator's own import."""
        from copilot.apps.creator_app import parse
        from copilot.apps.design import FILE_TYPES
        from copilot.apps.setup import CREATOR_TYPES

        app, numbers = parse(text), {v: k for k, v in CREATOR_TYPES.items()}
        plan_types = {v: k for k, v in FILE_TYPES.items() if k != "lookup"}

        def row(f) -> dict:
            kind = "currency" if re.fullmatch("[A-Z]{3}", f.type) else plan_types[f.type]
            out = {"link_name": f.link, "display_name": f.label, "type": numbers[kind], "mandatory": f.mandatory}  # fmt: skip
            if f.options:
                out["choices"] = [{"key": f"choice{n}", "value": o} for n, o in enumerate(f.options, 1)]  # fmt: skip
            if f.ref and f.type != "grid":
                out |= {"is_lookup_field": True, "ref_form": f.ref, "ref_application": link}
            return out

        forms = {k: [row(f) for f in form.fields.values()] for k, form in app.forms.items() if "." not in k}  # fmt: skip
        self.apps[link] = {"name": app.name, "forms": forms, "reports": [r.link for r in app.reports]}  # fmt: skip

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/creator/v2.1/meta/", 1)[1]
        for part, status in self.broken.items():
            if part in path:
                return httpx.Response(status, json={"code": 1130, "message": "injected"})
        if path == "applications":
            rows = [{"application_name": a["name"], "link_name": k, "workspace_name": "acme", "category": 1, "created_by": "omar"}
                    for k, a in self.apps.items()]  # fmt: skip
            rows.append({"application_name": "Shared", "link_name": "shared", "workspace_name": "someone", "category": 2})  # fmt: skip
            return httpx.Response(200, json={"code": 3000, "applications": rows})
        _, app, rest = path.split("/", 2)
        a = self.apps[app]
        if rest == "forms":
            rows = [{"link_name": f, "display_name": f, "type": 1} for f in a["forms"]]
            return httpx.Response(200, json={"code": 3000, "forms": rows})
        if rest == "reports":
            return httpx.Response(200, json={"code": 3000, "reports": [{"link_name": r, "type": 1} for r in a["reports"]]})  # fmt: skip
        form = rest.split("/")[1]
        return httpx.Response(200, json={"code": 3000, "fields": a["forms"][form]})


class FakeBooks:
    def __init__(self, organization: str = "600001"):
        self.organization = organization
        self.fields = {
            "invoice": [{"field_id": "f1", "label": "Deal", "api_name": "cf_deal_id", "data_type": "string", "is_active": True}]
        }  # fmt: skip
        self.functions = {"700": {"function_name": "check_deal", "entity": "invoice", "language": "deluge", "is_active": True, "script": BOOKS_SCRIPT}}  # fmt: skip
        self.workflows = [{"workflow_id": "800", "workflow_name": "On new invoice", "entity": "invoice", "rule_type": "add", "is_active": True}]  # fmt: skip
        self.modules = [
            {"module_api_name": "cm_listing", "module_name": "Listings", "is_active": True}
        ]
        self.webhooks = [{"webhook_id": "900", "webhook_name": "Notify", "entity": "invoice", "method": "POST", "is_active": True, "url": "https://hooks.example.test/x?key=topsecret"}]  # fmt: skip
        self.broken: dict[str, int] = {}
        self.writes: list[str] = []
        self.ids = iter(range(5000, 6000))
        self.refuse: list[str] = []  # parts of a path that it answers with an error
        self.suffix, self.rename = "", {}  # names it chooses that nobody expects
        self.silent = False  # a new rule's answer has no id

    def _write(self, request: httpx.Request, path: str, q) -> httpx.Response:
        import json

        self.writes.append(f"{request.method} {path}")
        if any(part in path for part in self.refuse):
            return httpx.Response(400, json={"code": 9, "message": "refused"})
        body = json.loads(request.content) if request.content else {}
        if request.method == "POST" and path == "settings/modules":
            api = "cm_" + re.sub(r"\W+", "_", body["module_name"].lower()).strip("_") + self.suffix
            row = {**body, "module_id": str(next(self.ids)), "module_api_name": api, "singular_name": body["module_name"], "is_active": True}  # fmt: skip
            self.modules.append(row)
            return httpx.Response(201, json={"code": 0, "message": "The module has been created.", "module": row})  # fmt: skip
        if m := re.fullmatch(r"settings/modules/(cm_\w+)", path):
            self.modules = [x for x in self.modules if x["module_api_name"] != m[1]]
            self.fields.pop(m[1], None)
            return httpx.Response(200, json={"code": 0, "message": "The module has been deleted."})
        if request.method == "POST" and path == "settings/workflows":
            row = {**body, "workflow_id": str(next(self.ids)), "is_active": True}
            self.workflows.append(row)
            return httpx.Response(201, json={"code": 0, "message": "success", "workflow": {} if self.silent else row})  # fmt: skip
        if m := re.fullmatch(r"settings/workflows/(\d+)(/inactive)?", path):
            if m[2]:
                next(w for w in self.workflows if w["workflow_id"] == m[1])["is_active"] = False
            else:
                self.workflows = [w for w in self.workflows if w["workflow_id"] != m[1]]
            return httpx.Response(200, json={"code": 0, "message": "success"})
        if request.method == "POST" and path == "settings/fields":
            fid = str(next(self.ids))
            api = "cf_" + re.sub(r"\W+", "_", body["label"].lower()).strip("_")
            row = {**body, "field_id": fid, "api_name": self.rename.get(body["label"], api), "is_active": True}  # fmt: skip
            self.fields.setdefault(body["entity"], []).append(row)
            return httpx.Response(
                201, json={"code": 0, "message": "The custom field has been created.", "field": row}
            )
        if request.method == "POST" and path == "integrations/customfunctions":
            fid = str(next(self.ids))
            self.functions[fid] = {"function_name": body["function_name"], "entity": body["entity"], "language": "deluge",
                                   "is_active": True, "script": body["script"], "executed": body.get("is_execute")}  # fmt: skip
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "success",
                    "customfunction": {"customfunction_id": fid},
                },
            )
        if m := re.fullmatch(r"settings/fields/(cf_\w+)/status", path):
            for f in self.fields.get(q["entity"], []):
                if f["api_name"] == m.group(1):
                    f["is_active"] = q["active"] == "true"
            return httpx.Response(
                200, json={"code": 0, "message": "The field status has been updated."}
            )
        if m := re.fullmatch(r"settings/fields/(\d+)", path):
            self.fields[q["entity"]] = [
                f for f in self.fields.get(q["entity"], []) if f["field_id"] != m.group(1)
            ]
            return httpx.Response(
                200, json={"code": 0, "message": "The custom field has been deleted."}
            )
        if m := re.fullmatch(r"integrations/customfunctions/(\d+)", path):
            self.functions.pop(m.group(1), None)
            return httpx.Response(200, json={"code": 0, "message": "success"})
        return httpx.Response(404, json={"code": 5, "message": "fake: unknown"})

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path.split("/books/v3/", 1)[1], request.url.params
        if request.method != "GET":
            if q.get("organization_id") != self.organization:
                return httpx.Response(400, json={"code": 6041, "message": "wrong organization"})
            return self._write(request, path, q)
        for part, status in self.broken.items():
            if part in path:
                return httpx.Response(status, json={"code": 57, "message": "injected"})
        if path == "organizations":
            rows = [{"organization_id": self.organization, "name": "Acme Realty", "email": "omar@acme.test", "contact_name": "Omar"}]  # fmt: skip
            return httpx.Response(
                200, json={"code": 0, "message": "success", "organizations": rows}
            )
        if q.get("organization_id") != self.organization:
            return httpx.Response(400, json={"code": 6041, "message": "wrong organization"})
        if path == "settings/fields":
            return httpx.Response(200, json={"code": 0, "fields": self.fields.get(q["entity"], [])})
        if m := re.fullmatch(r"integrations/customfunctions/(\d+)", path):
            return httpx.Response(
                200, json={"code": 0, "customfunction": self.functions[m.group(1)]}
            )
        key, rows = {
            "integrations/customfunctions": ("customfunctions", [{"customfunction_id": k, **{x: y for x, y in f.items() if x != "script"}} for k, f in self.functions.items()]),
            "settings/workflows": ("workflows", self.workflows),
            "settings/modules": ("modules", self.modules),
            "settings/webhooks": ("webhooks", self.webhooks),
            "settings/custombuttons": ("custom_buttons", []),
            "customschedulers": ("custom_schedulers", []),
        }[path]  # fmt: skip
        page, size = int(q.get("page", 1)), int(q.get("per_page", 200))
        part = rows[(page - 1) * size : page * size]
        context = {"page": page, "per_page": size, "has_more_page": page * size < len(rows)}
        return httpx.Response(200, json={"code": 0, key: part, "page_context": context})


class FakePeople:
    def __init__(self):
        self.forms = {
            "employee": {"displayName": "Employee", "iscustom": False, "fields": [
                {"comptype": "Text", "ismandatory": True, "displayname": "First Name", "labelname": "FirstName"},
                {"comptype": "Email", "ismandatory": True, "displayname": "Email address", "labelname": "EmailID"},
                {"comptype": "Lookup", "ismandatory": False, "displayname": "Reporting To", "labelname": "Reporting_To",
                 "Options": {"Option1": {"Value": "Omar Haddad", "Id": "759415000000240001"}},
                 "ReferedFormName": "P_Employee", "ReferedFieldName": "EmployeeID"},
                {"tabularSections": [{"WorkExperience": [{"comptype": "Text", "ismandatory": True, "displayname": "Company",
                                                         "labelname": "Employer"}], "sectionId": 1}]},
            ]},
            "Onboarding": {"displayName": "Onboarding", "iscustom": True, "fields": [
                {"comptype": "Text", "ismandatory": True, "displayname": "Deal", "labelname": "Deal_Name"}]},
        }  # fmt: skip
        self.broken: dict[str, int] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/people/api/")
        for part, status in self.broken.items():
            if part in path:
                return httpx.Response(status, json={"response": {"status": 1, "errors": {"code": 7011, "message": "injected"}}})  # fmt: skip
        if path == "forms":
            rows = [{"formLinkName": k, "displayName": f["displayName"], "iscustom": f["iscustom"], "componentId": n}
                    for n, (k, f) in enumerate(self.forms.items())]  # fmt: skip
            return httpx.Response(
                200,
                json={
                    "response": {
                        "result": rows,
                        "message": "Data fetched successfully",
                        "status": 0,
                    }
                },
            )
        form = path.split("/")[1]
        if form not in self.forms:
            return httpx.Response(200, json={"response": {"status": 1, "errors": {"code": 7011, "message": f"Form name '{form}' is invalid"}}})  # fmt: skip
        return httpx.Response(
            200, json={"response": {"result": self.forms[form]["fields"], "status": 0}}
        )


class FakeSuite:
    """CRM, Creator and Books behind one transport."""

    def __init__(self, crm):
        self.crm, self.creator, self.books, self.seen = crm, FakeCreator(), FakeBooks(), []
        self.people = FakePeople()
        self.other_books: dict[str, FakeBooks] = {}  # organization id -> a second organization

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if path.startswith("/creator/"):
            return self.creator.handle(request)
        if path.startswith("/books/"):
            org = request.url.params.get("organization_id")
            return self.other_books.get(org, self.books).handle(request)
        if path.startswith("/people/"):
            return self.people.handle(request)
        return self.crm.handle(request)

    def transport(self) -> httpx.MockTransport:
        inner = self.crm.transport()

        def route(request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith(("/creator/", "/books/", "/people/")):
                return self.handle(request)
            return inner.handle_request(request)

        return httpx.MockTransport(route)
