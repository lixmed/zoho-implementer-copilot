"""A stateful fake of the Zoho CRM settings APIs the Builder uses (fields, layouts, actions,
workflow rules, modules). Writes change the state; later reads see the change.

Request/response shapes follow the v8 doc samples. Invented data only.
"""

from __future__ import annotations

import copy
import itertools
import json
import re

import httpx

ACCOUNTS = "https://accounts.zoho.com"
API_DOMAIN = "https://developer.zohoapis.com"
API = f"{API_DOMAIN}/crm/v8"


class FakeOrg:
    def __init__(self, api_domain: str = API_DOMAIN):
        self.api_domain = api_domain
        self.ids = itertools.count(9000)
        self.modules = {"Leads": {"api_name": "Leads", "id": "m1", "api_supported": True},
                        "Deals": {"api_name": "Deals", "id": "m2", "api_supported": True}}  # fmt: skip
        self.fields = {
            "Leads": {
                "Last_Name": {"id": "f1", "api_name": "Last_Name", "field_label": "Last Name", "data_type": "text"},
                "Lead_Source": {"id": "f2", "api_name": "Lead_Source", "field_label": "Lead Source", "data_type": "picklist"},
            },
            "Deals": {
                "Deal_Name": {"id": "f10", "api_name": "Deal_Name", "field_label": "Deal Name", "data_type": "text"},
                "Property": {"id": "f11", "api_name": "Property", "field_label": "Property", "data_type": "lookup"},
            },
        }  # fmt: skip
        self.picklists = {"f2": [{"id": "p1", "display_value": "Website", "actual_value": "Website"},
                                 {"id": "p2", "display_value": "Referral", "actual_value": "Referral"}]}  # fmt: skip
        self.unused: dict[str, set[str]] = {}
        self.layouts = {
            "Leads": [{"id": "l1", "name": "Standard", "status": "active", "sections": [
                {"id": "s1", "display_label": "Lead Information",
                 "fields": [{"id": "f1", "api_name": "Last_Name", "required": True},
                            {"id": "f2", "api_name": "Lead_Source", "required": False}]}]}],
            "Deals": [{"id": "l2", "name": "Standard", "status": "active", "sections": [
                {"id": "s2", "display_label": "Deal Information",
                 "fields": [{"id": "f10", "api_name": "Deal_Name", "required": True}]},
                {"id": "s3", "display_label": "Other", "fields": [{"id": "f11", "api_name": "Property", "required": False}]}]}],
        }  # fmt: skip
        self.workflows: dict[str, dict] = {}
        self.actions: dict[str, dict] = {}
        self.profiles = [{"id": "pr1", "name": "Administrator"}]
        self.org_functions: dict[str, str] = {}  # api_name -> id (functions already in the org)
        self.function_code: dict[str, str] = {}  # api_name -> Deluge source
        self.function_language: dict[str, str] = {}  # api_name -> e.g. "python"
        self.blueprints: dict[str, dict] = {}
        self.usage: dict[str, dict] = {}  # rule id -> usage report
        self.broken: dict[str, str] = {}  # path prefix -> error code, for reads that fail
        self.fail_on: str | None = None  # e.g. "POST workflow_rules" to inject a failure
        self.writes: list[str] = []

    def new_id(self) -> str:
        return str(next(self.ids))

    # ------------------------------------------------------------ helpers

    def _field_by_id(self, fid):
        for mod, fs in self.fields.items():
            for f in fs.values():
                if f["id"] == fid:
                    return mod, f
        return None, None

    def _remove_from_layouts(self, module, fid):
        for lay in self.layouts.get(module, []):
            for s in lay["sections"]:
                s["fields"] = [f for f in s["fields"] if f["id"] != fid]

    @staticmethod
    def page(request: httpx.Request, key: str, rows: list[dict]) -> httpx.Response:
        """One page, like Zoho v8: at most 200 rows, `page` only reaches the first 2,000, and a
        `page_token` is needed after that."""
        q = request.url.params
        size = min(int(q.get("per_page", 200)), 200)
        token = q.get("page_token")
        start = int(token.removeprefix("after-")) if token else (int(q.get("page", 1)) - 1) * size
        if not token and start >= 2000:
            return httpx.Response(400, json={"code": "DISCRETE_PAGINATION_LIMIT_EXCEEDED",
                                             "message": "use page_token"})  # fmt: skip
        part, end = copy.deepcopy(rows[start : start + size]), start + size
        if not part:
            return httpx.Response(204)
        more = end < len(rows)
        info = {"per_page": size, "count": len(part), "page": start // size + 1, "more_records": more,
                "next_page_token": f"after-{end}" if more else None}  # fmt: skip
        return httpx.Response(200, json={key: part, "info": info})

    # ------------------------------------------------------------ handlers

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/crm/v8", 1)[1]
        method = request.method
        module = request.url.params.get("module")
        is_json = "json" in request.headers.get("content-type", "")
        body = json.loads(request.content) if request.content and is_json else {}
        if method != "GET":
            key = f"{method} {path}"
            self.writes.append(key)
            if self.fail_on and self.fail_on in key:
                return httpx.Response(
                    400,
                    json={"code": "INVALID_DATA", "message": "injected failure", "status": "error"},
                )

        else:
            for prefix, code in self.broken.items():
                if path.startswith(prefix):
                    status = {"OAUTH_SCOPE_MISMATCH": 401, "TOO_MANY_REQUESTS": 429}.get(code, 500)
                    return httpx.Response(status, json={"code": code, "message": "injected"})
            if found := self.automation(request, path):
                return found

        if method == "GET" and path == "/settings/modules":
            return httpx.Response(200, json={"modules": list(self.modules.values())})
        if method == "GET" and path == "/settings/fields":
            return httpx.Response(
                200, json={"fields": copy.deepcopy(list(self.fields.get(module, {}).values()))}
            )
        if m := re.fullmatch(r"/settings/fields/(\w+)/pick_list_values", path):
            return httpx.Response(
                200,
                json={
                    "pick_list_values": [
                        {
                            "type": "unused"
                            if p["id"] in self.unused.get(m.group(1), ())
                            else "used",
                            **p,
                        }
                        for p in copy.deepcopy(self.picklists.get(m.group(1), []))
                    ]
                },
            )
        if method == "GET" and path == "/settings/layouts":
            return httpx.Response(
                200, json={"layouts": copy.deepcopy(self.layouts.get(module, []))}
            )
        if method == "GET" and path == "/settings/profiles":
            return httpx.Response(200, json={"profiles": self.profiles})
        if method == "GET" and path == "/settings/functions":
            fns = [
                {
                    "api_name": n,
                    "id": i,
                    "category": "automation",
                    "language": self.function_language.get(n, "deluge"),
                }
                for n, i in self.org_functions.items()
            ]
            return self.page(request, "functions", fns)
        if m := re.fullmatch(r"/settings/functions/([\w-]+)/code", path):
            by_id = {i: n for n, i in self.org_functions.items()}
            code = self.function_code.get(by_id.get(m.group(1), m.group(1)))
            if code is None:
                return httpx.Response(400, json={"code": "INVALID_DATA", "message": "invalid id"})
            return httpx.Response(200, text=code)

        if method == "POST" and path == "/settings/modules":
            mod = body["modules"][0]
            self.modules[mod["api_name"]] = {
                "api_name": mod["api_name"],
                "id": self.new_id(),
                "api_supported": True,
            }
            self.fields[mod["api_name"]] = {}
            return self.ok("modules", self.modules[mod["api_name"]]["id"])
        if method == "POST" and path == "/settings/fields":
            results = []
            for f in body["fields"]:
                fid = self.new_id()
                api = re.sub(r"\W+", "_", f["field_label"]).strip("_")
                self.fields[module][api] = {
                    "id": fid,
                    "api_name": api,
                    **{k: v for k, v in f.items() if k != "layout_associations"},
                }
                if f.get("pick_list_values"):
                    self.picklists[fid] = [
                        {"id": self.new_id(), **v} for v in f["pick_list_values"]
                    ]
                targets = {a["id"] for a in f.get("layout_associations", [])} or {
                    self.layouts[module][0]["id"]
                }
                for lay in self.layouts.get(module, []):
                    if lay["id"] in targets:
                        lay["sections"][0]["fields"].append(
                            {"id": fid, "api_name": api, "required": False}
                        )
                results.append(
                    {
                        "code": "SUCCESS",
                        "details": {"id": fid},
                        "message": "field created",
                        "status": "success",
                    }
                )
            return httpx.Response(201, json={"fields": results})
        if (m := re.fullmatch(r"/settings/fields/(\w+)", path)) and method == "PATCH":
            fid = m.group(1)
            for v in body["fields"][0].get("pick_list_values", []):
                existing = next(
                    (p for p in self.picklists.setdefault(fid, []) if p["id"] == v.get("id")), None
                )
                if existing:
                    existing["display_value"] = v["display_value"]
                else:
                    self.picklists[fid].append({"id": self.new_id(), "display_value": v["display_value"],
                                                "actual_value": v.get("actual_value", v["display_value"])})  # fmt: skip
            return self.ok("fields", fid)
        if (m := re.fullmatch(r"/settings/fields/(\w+)", path)) and method == "DELETE":
            mod, f = self._field_by_id(m.group(1))
            del self.fields[mod][f["api_name"]]
            self._remove_from_layouts(mod, f["id"])
            return self.ok("fields", f["id"])
        if (m := re.fullmatch(r"/settings/layouts/(\w+)", path)) and method == "PATCH":
            lay = next(x for x in self.layouts[module] if x["id"] == m.group(1))
            for s_in in body["layouts"][0]["sections"]:
                target = next(s for s in lay["sections"] if s["id"] == s_in["id"])
                for f_in in s_in["fields"]:
                    fid = f_in["id"]
                    if f_in.get("_delete"):
                        self._remove_from_layouts(module, fid)
                        continue
                    if "pick_list_values" in f_in:
                        keep = {v["id"] for v in f_in["pick_list_values"]}
                        self.unused[fid] = {p["id"] for p in self.picklists.get(fid, [])} - keep
                        continue
                    _, f = self._field_by_id(fid)
                    self._remove_from_layouts(module, fid)
                    target["fields"].append(
                        {
                            "id": fid,
                            "api_name": f["api_name"],
                            "required": f_in.get("required", False),
                        }
                    )
            return self.ok("layouts", lay["id"])
        if method == "POST" and path in (
            "/settings/automation/field_updates",
            "/settings/automation/tasks",
        ):
            key = "field_updates" if "field_updates" in path else "tasks"
            aid = self.new_id()
            self.actions[aid] = {**body[key][0], "kind": key}
            return self.ok(key, aid)
        if (
            m := re.fullmatch(r"/settings/automation/(field_updates|tasks)/(\w+)", path)
        ) and method == "DELETE":
            self.actions.pop(m.group(2))
            return self.ok(m.group(1), m.group(2))
        if method == "POST" and path == "/settings/automation/workflow_rules":
            rid = self.new_id()
            rule = body["workflow_rules"][0]
            for a in rule["conditions"][0]["instant_actions"]["actions"]:
                known = self.org_functions.values() if a["type"] == "functions" else self.actions
                assert a["id"] in known, f"rule references unknown {a['type']} {a['id']}"
            self.workflows[rid] = {
                "id": rid,
                **rule,
                "status": rule.get("status", {"active": True}),
            }
            return self.ok("workflow_rules", rid)
        if (
            m := re.fullmatch(r"/settings/automation/workflow_rules/(\w+)", path)
        ) and method == "PUT":
            self.workflows[m.group(1)]["status"] = body["workflow_rules"][0]["status"]
            return self.ok("workflow_rules", m.group(1))
        if (
            m := re.fullmatch(r"/settings/automation/workflow_rules/(\w+)", path)
        ) and method == "DELETE":
            self.workflows.pop(m.group(1))
            return self.ok("workflow_rules", m.group(1))
        return httpx.Response(
            404, json={"code": "INVALID_URL_PATTERN", "message": f"fake: {method} {path}"}
        )

    def automation(self, request: httpx.Request, path: str) -> httpx.Response | None:
        """Reading workflow rules, field updates and blueprints, the way the v8 docs describe it."""
        q = request.url.params

        def one(key: str, row: dict | None) -> httpx.Response:
            return (
                httpx.Response(200, json={key: [copy.deepcopy(row)]})
                if row
                else httpx.Response(204)
            )

        def named(rule: dict) -> dict:
            """Zoho returns the name of each action, also if only its id was sent."""
            rule = copy.deepcopy(rule)
            for c in rule.get("conditions") or []:
                for a in (c.get("instant_actions") or {}).get("actions") or []:
                    a.setdefault("name", self.actions.get(a.get("id"), {}).get("name"))
            return rule

        base = "/settings/automation/workflow_rules"
        if path == base:
            rows, inner = (
                [named(r) for r in self.workflows.values()],
                q.get("include_inner_details"),
            )
            if inner and not q.get("module"):
                return httpx.Response(
                    400, json={"code": "REQUIRED_PARAM_MISSING", "message": "module"}
                )
            if q.get("module"):
                rows = [r for r in rows if r["module"]["api_name"] == q["module"]]
            if not inner:
                rows = [{k: v for k, v in r.items() if k != "conditions"} for r in rows]
            return self.page(request, "workflow_rules", rows)
        if m := re.fullmatch(base + r"/(\w+)/actions/usage", path):
            if not q.get("executed_from") or not q.get("executed_till"):
                return httpx.Response(
                    400, json={"code": "REQUIRED_PARAM_MISSING", "message": "dates"}
                )
            return httpx.Response(200, json=self.usage.get(
                m.group(1), {"workflow_rules": [{"id": m.group(1), "trigger_count": 0, "conditions": []}]}))  # fmt: skip
        if m := re.fullmatch(base + r"/(\w+)", path):
            row = self.workflows.get(m.group(1))
            return one("workflow_rules", named(row) if row else None)
        updates = {i: a for i, a in self.actions.items() if a["kind"] == "field_updates"}
        if path == "/settings/automation/field_updates":
            return self.page(request, "field_updates", [{"id": i, **a} for i, a in updates.items() if not a.get("_unlisted")])  # fmt: skip
        if m := re.fullmatch(r"/settings/automation/field_updates/(\w+)", path):
            row = updates.get(m.group(1))
            return one("field_updates", {"id": m.group(1), **row} if row else None)
        if path == "/settings/blueprints":
            summary = ("id", "name", "module", "field", "layout", "status", "continuous")
            rows = [{k: b[k] for k in summary if k in b} for b in self.blueprints.values()]
            return self.page(request, "blueprints", rows)
        if m := re.fullmatch(r"/settings/blueprints/(\w+)", path):
            bp = dict(self.blueprints.get(m.group(1), {}))
            if q.get("include") != "state":
                bp.pop("states", None)
            if q.get("include") != "transition":
                bp.pop("transitions", None)
            return one("blueprints", bp)
        return None

    @staticmethod
    def ok(key, rid):
        return httpx.Response(
            200,
            json={
                key: [
                    {
                        "code": "SUCCESS",
                        "details": {"id": rid},
                        "message": "ok",
                        "status": "success",
                    }
                ]
            },
        )

    def transport(self) -> httpx.MockTransport:
        """An httpx transport answering the OAuth token endpoint and the CRM settings APIs, so
        the real clients can run fully offline (used by `copilot demo`)."""

        def route(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url.startswith(f"{ACCOUNTS}/oauth/v2/token"):
                return httpx.Response(200, json={"access_token": "demo-access", "api_domain": self.api_domain,
                                                 "expires_in": 3600, "token_type": "Bearer"})  # fmt: skip
            if url.startswith(f"{self.api_domain}/crm/v8"):
                return self.handle(request)
            return httpx.Response(
                404, json={"code": "DEMO_OFFLINE", "message": f"no network in demo: {url}"}
            )

        return httpx.MockTransport(route)

    # convenience
    def layout_field(self, module, api_name):
        for lay in self.layouts[module]:
            for s in lay["sections"]:
                for f in s["fields"]:
                    if f["api_name"] == api_name:
                        return s["display_label"], f["required"]
        return None
