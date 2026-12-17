"""Small helpers to describe a fake org in a few lines. Invented data only."""

from __future__ import annotations

from copilot.demo.fakezoho import FakeOrg

API = "https://www.zohoapis.com"
IDS = {"Leads": "m1", "Deals": "m2", "Cases": "m3"}


def deluge(body: str, name: str = "f", args: str = "String id") -> str:
    return (
        f"void automation.{name}({args})\n{{\n"
        + "\n".join("\t" + x for x in body.splitlines())
        + "\n}\n"
    )


class Org(FakeOrg):
    """An org with Leads, Deals and Cases, and nothing that refers to anything yet."""

    def __init__(self):
        super().__init__(API)
        self.modules["Cases"] = {"api_name": "Cases", "id": "m3", "api_supported": True}
        self.fields["Cases"], self.layouts["Cases"] = {}, []
        self._n = 0

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def field(
        self,
        module: str,
        api: str,
        label: str | None = None,
        type_: str = "text",
        values=(),
        **extra,
    ) -> dict:
        fid = self._id("fld")
        self.fields[module][api] = {
            "id": fid,
            "api_name": api,
            "field_label": label or api.replace("_", " "),
            "data_type": type_,
            **extra,
        }
        if values:
            pairs = [v if isinstance(v, tuple) else (v, v) for v in values]
            self.picklists[fid] = [
                {"id": self._id("opt"), "display_value": d, "actual_value": a} for d, a in pairs
            ]
        return self.ref(module, api)

    def ref(self, module: str, api: str) -> dict:
        return {"api_name": api, "id": self.fields[module][api]["id"]}

    def cond(self, module: str, api: str, value, comparator: str = "equal") -> dict:
        return {
            "comparator": comparator,
            "field": self.ref(module, api),
            "type": "value",
            "value": value,
        }

    def rule(
        self,
        name: str,
        module: str,
        criteria=None,
        actions=(),
        active=True,
        trigger="edit",
        details=None,
        **condition,
    ) -> str:
        rid = self._id("wf")
        ref = {"api_name": module, "id": IDS[module]}
        self.workflows[rid] = {
            "id": rid,
            "name": name,
            "module": ref,
            "status": {"active": active},
            "execute_when": {
                "type": trigger,
                "details": {"trigger_module": ref, **(details or {})},
            },
            "conditions": [
                {
                    "id": rid + "c",
                    "sequence_number": 1,
                    "criteria_details": {
                        "criteria": criteria,
                        "relational_criteria": None,
                        **condition.pop("details2", {}),
                    },
                    "instant_actions": {"actions": list(actions)},
                    "scheduled_actions": [],
                    **condition,
                }
            ],
        }
        return rid

    def update(self, name: str, module: str, api: str, value, associated=True) -> dict:
        aid = self._id("fu")
        self.actions[aid] = {
            "kind": "field_updates",
            "name": name,
            "module": {"api_name": module, "id": IDS[module]},
            "field": self.ref(module, api),
            "type": "static",
            "value": value,
            "associated": associated,
        }
        return {"type": "field_updates", "id": aid, "name": name}

    def function(
        self, name: str, body: str, args: str = "String id", language: str = "deluge"
    ) -> dict:
        fid = self._id("fn")
        self.org_functions[name] = fid
        self.function_code[name] = deluge(body, name, args)
        self.function_language[name] = language
        return {"type": "functions", "id": fid, "name": name}

    def blueprint(
        self, name: str, module: str, api: str, states=(), transitions=(), status="Active", **extra
    ) -> None:
        bid = self._id("bp")
        options = {
            p["actual_value"]: p["id"]
            for p in self.picklists.get(self.fields[module][api]["id"], [])
        }
        self.blueprints[bid] = {
            "id": bid,
            "name": name,
            "status": status,
            "module": {
                "api_name": "Potentials" if module == "Deals" else module,
                "id": IDS[module],
            },
            "field": self.ref(module, api),
            "connections": [],
            "transitions": list(transitions),
            "states": [
                {"name": s, "pick_list_value": {"id": options.get(s), "actual_value": s}}
                for s in states
            ],
            **extra,
        }

    def place(self, module: str, *apis: str, section: str = "sec1") -> None:
        fields = [
            {"id": self.fields[module][a]["id"], "api_name": a, "required": False} for a in apis
        ]
        self.layouts[module] = [
            {
                "id": "lay" + module,
                "name": f"{module} layout",
                "sections": [{"id": section, "display_label": "Main", "fields": fields}],
            }
        ]


def deals(*stages) -> Org:
    org = Org()
    org.field(
        "Deals",
        "Stage",
        type_="picklist",
        values=stages or ("Qualification", "Negotiation", "Closed Won", "Closed Lost"),
    )
    return org
