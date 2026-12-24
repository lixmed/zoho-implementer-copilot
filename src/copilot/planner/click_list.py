"""What a person does by hand in Zoho, click by click and in an order that works.

`steps` lists what no API can do. `live` lists the whole plan, for a client whose org has no sandbox
to deploy from. The menu names come from Zoho's help pages (December 2026) and change now and then.
"""

from __future__ import annotations

import itertools
import re

from copilot.apps import golive, profiles
from copilot.apps.handoff import fill, screen_type
from copilot.apps.handoff import steps as app_steps
from copilot.deluge import handoff
from copilot.orgs.registry import OrgRegistry
from copilot.planner.schema import AppFieldItem, AppFunctionItem, Plan
from copilot.projects.workspace import Project

ORDER = ("connection", "module", "field", "app_field", "picklist_change", "layout", "function", "app_function",
         "custom_button", "related_list", "workflow", "validation_rule", "blueprint", "other_ui", "integration")  # fmt: skip
MODULES = "Setup > Customization > Modules and Fields"
TYPES = {
    "text": "Single Line", "textarea": "Multi-Line", "email": "Email", "phone": "Phone", "picklist": "Pick List",
    "multiselectpicklist": "Multi-Select Pick List", "date": "Date", "datetime": "Date/Time", "integer": "Number",
    "bigint": "Long Integer", "double": "Decimal", "currency": "Currency", "percent": "Percent", "boolean": "Checkbox",
    "lookup": "Lookup", "website": "URL", "autonumber": "Auto-Number", "formula": "Formula", "fileupload": "File Upload",
    "rollup_summary": "Rollup Summary", "multi_user_lookup": "User (Multiple Users)",
}  # fmt: skip
WHEN = {
    "create": "**Create**", "edit": "**Edit**", "create_or_edit": "**Create or Edit**", "delete": "**Delete**",
    "field_update": "**Edit**, Specific field(s) gets modified", "date": "**Execute Based on Date or Date Time Field's Value**",
}  # fmt: skip
SANDBOX = ("Setup > Data Administration > Sandbox > your sandbox: choose the changes in the Change Set list, "
           "Deploy Changes to Production, resolve what it calls conflicted, then Yes, Proceed")  # fmt: skip


def in_order(items: list) -> list:
    """What others need comes first: by kind, unless the plan says otherwise with depends_on."""
    left = sorted(items, key=lambda i: (ORDER.index(i.kind), str(getattr(i, "app", "") or ""), str(getattr(i, "module", "") or ""), i.id))  # fmt: skip
    out = []
    while left:
        waiting = {i.id for i in left}
        # if every one waits for another, the first has to start anyway
        ready = next((i for i in left if not waiting & set(i.depends_on) - {i.id}), left[0])
        left.remove(ready)
        out.append(ready)
    return out


class _List:
    def __init__(self, project: Project, plan: Plan, live: bool) -> None:
        self.project, self.plan, self.live = project, plan, live
        self.functions = {i.name: i for i in plan.items if i.kind in ("function", "app_function")}
        self.labels = {(i.module, i.api_name): i.field_label for i in plan.items if i.kind == "field"}  # fmt: skip
        self.folder = project.path / "handoff" / "functions"
        # functions that hold the id of a test account: name -> which
        self.swaps = golive.functions(project, plan) if live else {}

    # ------------------------------------------------ CRM: (where, steps, table, notes)

    def fields(self, items: list) -> tuple[str, list[str], list[str], list[str]]:
        rows = ["| Ref. | Name | Type | Layout and section | Details | API name |", "|---|---|---|---|---|---|"]  # fmt: skip
        for i in items:
            places = "; ".join(f"{p.layout}: {p.section}" + (", required" if p.required else "") for p in i.placement)  # fmt: skip
            more = [f"options: {', '.join(i.picklist_values)}"] if i.picklist_values else []
            more += [f"looks up {i.lookup_module}"] if i.lookup_module else []
            more += [f"{i.length} characters"] if i.length else []
            cells = (i.id, i.field_label, TYPES[i.data_type], places or "where it belongs", "; ".join(more), f"`{i.api_name}`")  # fmt: skip
            rows.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
        layouts = list(dict.fromkeys(p.layout for i in items for p in i.placement)) or ["Standard"]
        steps = ["Open the layout. Drag each field from the New Fields tray into its section and name it.",
                 "Set it up as the table says. Options in this order. For a required field: its settings > Mark as required."]  # fmt: skip
        return (f"{MODULES} > {items[0].module} > {' / '.join(layouts)}", steps, rows,
                ["Save the layout. Then search Setup for \"API Names\" and compare: code and rules use these names."])  # fmt: skip

    def module(self, i):
        return f"{MODULES} > Create New Module", [
            "Choose Organization modules.",
            f"Singular name: **{i.singular_label}**. Plural name: **{i.plural_label}**. Save.",
            f"Module Permission: {', '.join(i.profiles)}. Save.",
            f'Its API name has to be `{i.api_name}`: search Setup for "API Names".',
        ], []  # fmt: skip

    def picklist_change(self, i):
        steps = [f"Open the layout, and Edit Properties of the field `{i.field_api_name}`."]
        steps += [f"Add: {', '.join(i.add_values)}."] if i.add_values else []
        steps += [f"Rename {a} to {b}: type over it." for a, b in i.rename_values.items()]
        steps += [f"Remove {', '.join(i.retire_values)}. Zoho keeps them under Unused Values, and in the records that have them."] if i.retire_values else []  # fmt: skip
        notes = ["Zoho's help pages disagree on whether records with the old name follow a rename. Look at one "
                 "afterwards. To move them: the field's settings > Replace Values."] if i.rename_values else []  # fmt: skip
        return (
            f"{MODULES} > {i.module} > its layout",
            [*steps, "Done, then Save the layout."],
            notes,
        )

    def layout(self, i):
        changes = [f"Drag `{p.field}` into the section **{p.section}**" + (", and Mark as required." if p.required else ".")
                   for p in i.field_placements] or [f"{c[0].upper()}{c[1:].rstrip('.')}." for c in i.changes]  # fmt: skip
        if i.create_new:
            return f"{MODULES} > {i.module} > Create New Layout", [
                f"Name it **{i.layout}**.", *changes,
                "Save, and choose the profiles that work with it (Layout Permission).",
            ], []  # fmt: skip
        return f"{MODULES} > {i.module} > {i.layout}", [*changes, "Save the layout."], []

    def workflow(self, i):
        joined = f" {i.condition_operator} ".join(
            f"{self.label(i, c.field)} is not empty" if c.value == "${NOTEMPTY}" else
            f"{self.label(i, c.field)} {c.comparator.replace('_', ' ')} {', '.join(c.value) if isinstance(c.value, list) else c.value}"
            for c in i.conditions)  # fmt: skip
        steps = [f"Module: **{i.module}**. Rule name: **{i.title}**. Next.", f"When: {WHEN[i.trigger]}.",
                 f"Condition: Records Matching the Conditions: {joined or i.criteria}."]  # fmt: skip
        for a in i.actions:
            if a.field_update:
                value = a.field_update.value
                steps.append(f"Instant action, field update: {self.label(i, a.field_update.field)} = {', '.join(value) if isinstance(value, list) else value}.")  # fmt: skip
            elif a.task:
                steps.append(f"Instant action, task: {a.task.subject}, due after {a.task.due_in_days} day(s), priority {a.task.priority}.")  # fmt: skip
            elif a.function:
                fn = self.functions.get(a.function)
                maps = ", ".join(f"{k} from {v}" for k, v in getattr(fn, "arguments", {}).items())
                steps.append(f"Instant action, function: `{a.function}`" + (f". Its arguments: {maps}." if maps else "."))  # fmt: skip
            else:
                steps.append(
                    f"Instant action, {a.type.replace('_', ' ')}: {a.details.rstrip('.')}."
                )
        steps.append("Save.")
        if i.creates_inactive or self.live:
            steps.append("Leave it switched off until everything it uses is there and tried.")
        return "Setup > Automation > Workflow Rules > Create Rule", steps, []

    def label(self, item, api_name: str) -> str:
        """What the screen shows, if this plan makes the field. Of others only the API name is known."""
        return self.labels.get((item.module, api_name), f"`{api_name}`")

    def function(self, i):
        core = f"{i.name}{handoff.CORE_SUFFIX}"
        steps = []
        for name in ([core] if (self.folder / f"{core}.dg").exists() else []) + [i.name]:
            fn = handoff.find_function(self.plan, name)
            args = ", ".join(f"{k} (from {v})" for k, v in fn.arguments.items())
            steps.append(f"Name `{name}`, category **{handoff.CATEGORY_LABEL[fn.category]}**" + (f", arguments: {args}." if args else "."))  # fmt: skip
            steps.append(self.code(name))
        how = {
            "schedule": "Make it run: Setup > Automation > Schedules > Create New Schedule, with this function, a start time and how often.",
            "button": f"Make it run: {MODULES} > the module > Buttons > Create New Button.",
            "related_list": f"Show it: {MODULES} > the module > Related Lists > Create New Related List, source Function.",
            "validation": f"Use it: {MODULES} > the module > Validation Rules, validation type Using a function.",
        }.get(i.category)  # fmt: skip
        links = [f"The connection has to be there first: {', '.join(f'`{c}`' for c in i.connections)}."] if i.connections else []  # fmt: skip
        return handoff.MENU_PATH.replace("+ ", ""), [*links, *steps, *([how] if how else [])], self.ids([core, i.name])  # fmt: skip

    def path(self, name: str):
        found = self.swaps.get(name)
        ready = found and all(s.live for s in found)
        return (golive.live_dir(self.project) if ready else self.folder) / f"{name}.dg"

    def code(self, name: str) -> str:
        if not (self.folder / f"{name}.dg").exists():
            return "Its code is not saved yet: write it with the write_deluge prompt."
        return f"Replace the code with the one in `{self.path(name)}`, only the part below the header. Save."  # fmt: skip

    def ids(self, names: list[str]) -> list[str]:
        """What to know about the ids of accounts in the code of these functions."""
        out = []
        for name in names:
            for s in self.swaps.get(name, []):
                title, test = profiles.title(s.test.app), f"{s.test.account} ({s.test.label()})"
                if s.live:
                    out.append(f"The code of `{name}` was tried with {test}. That file already has the live organization, {s.live.account}.")  # fmt: skip
                else:
                    out.append(f"**The code of `{name}` still writes to {test}.** Connect the live {title} (read-only: `copilot connect-app {s.test.app} --name <name>`), "
                               "link it and export this list again: then the code comes with its id. Or change the id yourself.")  # fmt: skip
        return out

    def connection(self, i):
        places = handoff.connection_places(self.plan, i.link_name)
        steps = [
            f"Service: {i.service}. Name: **{i.connection_name}**. Link name, exactly: `{i.link_name}`.",
            "Permissions, these and no others: " + "; ".join(f"`{s.scope}`: {s.reason}" for s in i.scopes) + ".",
            "Create it. An administrator of the client signs in and accepts.",
        ]  # fmt: skip
        if len(places) > 1:
            steps.append("Code in each of these apps uses it, so make it in each, with the same link name.")  # fmt: skip
        hints = [p.build.connection_hint for a, p in profiles.all_profiles().items() if profiles.title(a) in places]  # fmt: skip
        return "; ".join(f"{app}: {path}" for app, path in places.items()), steps, [h for h in hints if h]  # fmt: skip

    def validation_rule(self, i):
        return f"{MODULES} > {i.module} > Validation Rules > Create New Validation Rule", [
            f"What it has to do: {i.steps_hint}.",
            "Choose the layout and the field, Based on Criteria, and when it checks (Save Only, or Field Verify and Save). Next.",
            "Enter the condition that is not allowed, choose When criteria is met, and write the message the user sees. Save.",
        ], ["Zoho's FAQ says that these rules can't check a custom field. If yours isn't offered, a Client Script is another way.",
            "They don't stop records that come in through an import, the API, a workflow or a web form."]  # fmt: skip

    def custom_button(self, i):
        return f"{MODULES} > {i.module} > Buttons > Create New Button", [
            f"What it has to do: {i.steps_hint}.",
            "Choose where it appears: In record, In list or In related list.",
            "Choose what it does. For a function: Edit Arguments, and map each one with #.",
            "Choose the profiles that see it. Save.",
        ], []  # fmt: skip

    def blueprint(self, i):
        return "Setup > Process Management > Blueprint > Create Blueprint", [
            f"What it has to do: {i.steps_hint}.",
            f"Choose the module{f' {i.module}' if i.module else ''}, the layout and the field it follows. Draw the states and what leads from one to the next.",
            "Publish it only when it is complete. Then take one test record through it.",
        ], []  # fmt: skip

    def related_list(self, i):
        return f"{MODULES} > {i.module} > Related Lists > Create New Related List", [f"What it has to show: {i.steps_hint}.", "Save."], []  # fmt: skip

    def other_ui(self, i):
        return f"Zoho CRM{f', {i.module}' if i.module else ''}", [f"{i.steps_hint}."], []

    # ------------------------------------------------ other apps, and between apps

    def app_fields(self, items: list[AppFieldItem]):
        """The profile's steps, with one table instead of the same steps for each field."""
        one = re.compile(r"\{(type|label|required|options)\}")
        raw = profiles.get(items[0].app).build.field_steps
        middle = [n for n, s in enumerate(raw) if one.search(s)] or [len(raw)]
        first = [fill(s, items[0]) for s in raw[: middle[0]]]
        first.append("Add each field of the table, with exactly this label: the tool finds the field by it.")  # fmt: skip
        rows = ["| Ref. | Exact label | Type | Mandatory | Options |", "|---|---|---|---|---|"]
        rows += [f"| {i.id} | {i.label} | {screen_type(i)} | {'yes' if i.required else 'no'} | {', '.join(i.options)} |" for i in items]  # fmt: skip
        return first, rows, [fill(s, items[0]) for s in raw[middle[-1] + 1 :]]

    def integration(self, i):
        source, target = profiles.title(i.source_app), profiles.title(i.target_app)
        rows = [f"| {source} {i.source_where} | {target} {i.target_where} |", "|---|---|"]
        for m, line in [(m, "") for m in i.mapping] + [(m, ", each line") for m in (i.lines.mapping if i.lines else [])]:  # fmt: skip
            by = f" (finds the {m.find.where} by {m.find.by})" if m.find else ""
            rows.append(f"| {m.source or f'"{m.constant}"'} | {m.target}{line}{by} |")
        steps = [f"Nothing to build here. Check that `{i.function}` runs when {i.event}, and that the connection `{i.connection}` works.",
                 f"Try it with one test record in {source}, and look for it in {target}. Compare every field with the table."]  # fmt: skip
        if i.store_id_in or i.match_by:
            steps.append("Start it a second time. There still has to be only one record.")
        notes = ["This makes real records in live apps. Agree on the test record with the client."] if self.live else []  # fmt: skip
        return [*steps, "Remove the test records."], rows, notes

    # ------------------------------------------------ one part of the list

    def part(self, items: list) -> list[str]:
        i, rows, after = items[0], [], []
        build = profiles.get(i.app).build if isinstance(i, (AppFieldItem, AppFunctionItem)) else None  # fmt: skip
        if self.live and build and build.has_development:
            title, notes = f"Publish the {profiles.title(i.app)} app '{i.where.split('/')[0]}'", []
            where = "the app in the Creator builder > Environments, under Deploy"
            what = ", ".join(f"{x.title} ({x.where.partition('/')[2] or x.where})" for x in items)
            steps = [f"It was built in Development. Publish > Publish to Stage, and choose what belongs to it: {what}. "
                     "What depends on each other goes together.",
                     "Try it in Stage. Then Publish > Production, choose the version, Publish Now."]  # fmt: skip
            notes = ["Zoho can notify users about it: check whom it lists. A published version can't be taken back."]  # fmt: skip
            mine = [x.name for x in items if isinstance(x, AppFunctionItem)]
            if ready := [n for n in mine if self.path(n).parent != self.folder]:
                files = ", ".join(f"`{self.path(n)}`" for n in ready)
                steps.insert(0, "Right before you publish, replace the code in Development: it still writes to the test organization. "
                                f"The code for the live one is in {files}, below the header.")  # fmt: skip
            notes += self.ids(mine)
        elif isinstance(i, AppFieldItem):
            title, where = f"Fields in {profiles.title(i.app)}, {i.where}", ""
            steps, rows, after = self.app_fields(items)
            notes = []
        elif isinstance(i, AppFunctionItem):
            title, where, notes = f"{i.title}: `{i.name}` in {profiles.title(i.app)}", "", self.ids([i.name])  # fmt: skip
            path = self.path(i.name)
            code = handoff.load_function_code(self.project, i.name) if (self.folder / f"{i.name}.dg").exists() else None  # fmt: skip
            steps = [f"Have the code ready: `{path}`." if code else self.code(i.name), *app_steps(i, code)]  # fmt: skip
        elif i.kind == "field":
            title, notes = f"Fields in {i.module}", []
            where, steps, rows, after = self.fields(items)
        elif i.kind == "integration":
            title, where = f"Try it: {i.title}", ""
            steps, rows, notes = self.integration(i)
        else:
            title = i.title
            where, steps, notes = getattr(self, i.kind)(i)
        if build and not self.live and i.app != "books":
            notes.append(f"Or let an agent do it in the browser: `copilot build start {self.project.slug} --app {i.app}`.")  # fmt: skip

        out = [f"{title} ({', '.join(x.id for x in items)})", ""]
        out += [f"**Where:** {where}", ""] if where else []
        steps = [re.sub(r"([.?!])\.$", r"\1", s) for s in steps]
        out += [*(f"{n}. {s}" for n, s in enumerate(steps, 1)), ""]
        out += [*rows, ""] if rows else []
        out += [*(f"{n}. {s}" for n, s in enumerate(after, len(steps) + 1)), ""] if after else []
        out += [f"- {n}" for n in notes]
        for x in items:
            out.append(f"- Why{f' ({x.id})' if len(items) > 1 else ''}: {x.rationale}")
        tests = [x.acceptance_test for x in items if x.acceptance_test]
        return [*out, f"- [ ] Done{': ' + ' / '.join(tests) if tests else ''}", ""]


def _together(i) -> tuple:
    """Fields of one form are one part of the list, and so is one Creator app when it is published."""
    if i.kind == "field":
        return ("field", i.module)
    if i.kind == "app_field":
        return ("app_field", i.app, i.where)
    return (i.id,)


def _intro(project: Project, plan: Plan, live: bool, swaps: dict) -> list[str]:
    """`swaps`: the functions with the id of a test account in them."""
    org = OrgRegistry()
    build = org.get(project.info.org) if project.info.org else None
    crm = any(i.kind == "function" for i in plan.items)
    if not live:
        where = f" In the org '{build.name}' ({build.environment})." if build else ""
        rest = "`copilot apply`" + (" and `copilot deluge push`" if crm else "")
        return [f"What no API can do, in an order that works.{where} The rest is built by {rest}.", ""]  # fmt: skip
    whose = "a live org without a sandbox to deploy from" if build else "the client's live accounts"
    out = [f"Everything in the plan, in an order that works, for {whose}. "
           "Start when the client has tried it and agreed. This tool never writes to a live account.", ""]  # fmt: skip
    if build and build.environment == "sandbox":
        out += [f"**You built in a sandbox, so deploy it instead:** {SANDBOX}. Use this list only for what stays behind.", ""]  # fmt: skip
        mine = {i.name for i in plan.items if i.kind == "function"}
        if names := [f"`{n}`" for n in swaps if n.removesuffix(handoff.CORE_SUFFIX) in mine]:
            out += [f"**After the deploy, replace the code of {', '.join(names)}.** It still has the id of a test account in it. "
                    "The step for each function below says where the right code is.", ""]  # fmt: skip
    return [
        *out,
        "Back up the data first if anything here changes a field that is already in use.",
        "",
    ]


def render_click_list(project: Project, plan: Plan, live: bool = False) -> str:
    title = {i.id: i.title for i in plan.items}
    waits = {i.id: "" for i in plan.items if plan.delivery.get(i.id) == "decision"}
    for q in plan.questions:
        waits |= {b: f"{q.question} ({q.id})" for b in q.blocks if b in waits}
    todo = in_order([i for i in plan.items if live or plan.delivery.get(i.id) in ("handoff", "decision")])  # fmt: skip
    for i in todo:  # what needs something that waits, waits too
        if need := [d for d in i.depends_on if d in waits and i.id not in waits]:
            waits[i.id] = f"it needs {title[need[0]]} ({need[0]})"

    build = _List(project, plan, live)
    out = [f"# {'Going live' if live else 'Steps by hand'}: {project.slug} (plan v{plan.version})", "", *_intro(project, plan, live, build.swaps)]  # fmt: skip
    now = [i for i in todo if i.id not in waits]

    def key(i) -> tuple:
        if live and isinstance(i, (AppFieldItem, AppFunctionItem)) and profiles.get(i.app).build.has_development:  # fmt: skip
            return ("publish", i.app, i.where.split("/")[0])
        return _together(i)

    publish = {k: [i for i in now if key(i) == k] for k in map(key, now) if k[0] == "publish"}
    n = 0
    for k, group in itertools.groupby(now, key):
        items = publish.pop(k, None) if k[0] == "publish" else list(group)
        if items:  # an app is published once
            n += 1
            head, *rest = build.part(items)
            out += [f"## {n}. {head}", *rest]
    if not now:
        out += ["Nothing in this plan has to be done by hand.", ""]
    if waiting := [i for i in todo if i.id in waits]:
        out += ["## Not yet", ""]
        out += [f"- {i.title} ({i.id}) waits: {waits[i.id] or 'for an answer of the client'}" for i in waiting] + [""]  # fmt: skip
    if live:
        rules = [i.title for i in now if i.kind == "workflow"]
        out += ["## At the end", ""]
        out += [f"- Switch the workflow rules on, one by one: {', '.join(rules)}."] if rules else []
        what = "the live org with the plan, once it is" if project.info.org else "the live accounts with the plan, once they are"  # fmt: skip
        return "\n".join([*out, f"- `copilot verify {project.slug} --live` compares {what} connected (read-only) and linked.", ""])  # fmt: skip
    example = next((i.id for i in now), "P-001")
    return "\n".join([*out, "## Afterwards", "",
                      f"- `copilot verify {project.slug}` compares what is there with the plan.",
                      f'- What it can\'t read, you sign for: `copilot verify {project.slug} --confirm {example} --note "what you checked"`.', ""])  # fmt: skip
