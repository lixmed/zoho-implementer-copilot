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
    def __init__(self):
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

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path.split("/books/v3/", 1)[1], request.url.params
        for part, status in self.broken.items():
            if part in path:
                return httpx.Response(status, json={"code": 57, "message": "injected"})
        if path == "organizations":
            rows = [{"organization_id": "600001", "name": "Acme Realty", "email": "omar@acme.test", "contact_name": "Omar"}]  # fmt: skip
            return httpx.Response(
                200, json={"code": 0, "message": "success", "organizations": rows}
            )
        if q.get("organization_id") != "600001":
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


class FakeSuite:
    """CRM, Creator and Books behind one transport."""

    def __init__(self, crm):
        self.crm, self.creator, self.books, self.seen = crm, FakeCreator(), FakeBooks(), []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if path.startswith("/creator/"):
            return self.creator.handle(request)
        if path.startswith("/books/"):
            return self.books.handle(request)
        return self.crm.handle(request)

    def transport(self) -> httpx.MockTransport:
        inner = self.crm.transport()

        def route(request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith(("/creator/", "/books/")):
                return self.handle(request)
            return inner.handle_request(request)

        return httpx.MockTransport(route)
