"""What a person does by hand in Zoho, click by click and in an order that works.

`steps` lists what no API can do. `live` lists the whole plan, for a client whose org has no sandbox
to deploy from. The menu names come from Zoho's help pages (December 2026) and change now and then.
"""

from __future__ import annotations

import itertools
import re

from copilot.apps import commands, conditions, creator_file, drafts, golive, profiles
from copilot.apps.handoff import (
    Names,
    access_steps,
    details,
    field_table,
    fill,
    lock_steps,
    module_steps,
    screen_type,
)
from copilot.apps.handoff import steps as app_steps
from copilot.apps.sides import name_of
from copilot.deluge import handoff
from copilot.orgs.registry import OrgRegistry
from copilot.planner.schema import (
    AppFieldItem,
    AppFunctionItem,
    AppModuleItem,
    AppWorkflowItem,
    Plan,
)
from copilot.planner.validate import APP_ITEMS
from copilot.projects.workspace import Project

ORDER = ("connection", "module", "app_module", "field", "app_field", "picklist_change", "layout", "function", "app_function",
         "custom_button", "related_list", "workflow", "app_workflow", "validation_rule", "blueprint", "other_ui", "pull",
         "integration", "command")  # fmt: skip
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
IMPORT = "Create Solution > Applications: Select > Import from file"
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
        self.names = Names(plan.items)
        self.labels = {(i.module, i.api_name): i.field_label for i in plan.items if i.kind == "field"}  # fmt: skip
        self.folder = project.path / "handoff" / "functions"
        # functions that hold the id of a test account: name -> which
        self.swaps = golive.functions(project, plan) if live else {}
        self.files = creator_file.of_plan(project, plan)  # new Creator apps, which come as a file
        self.in_file = {i: link for link, f in self.files.items() for i in f.inside}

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
        first = [fill(s, items[0], self.names) for s in raw[: middle[0]]]
        first.append("Add each field of the table, with exactly this label: the tool finds the field by it.")  # fmt: skip
        rows = ["| Ref. | Exact label | Type | Mandatory | Details |", "|---|---|---|---|---|"]
        rows += [f"| {i.id} | {i.label} | {screen_type(i)} | {'yes' if i.required else 'no'} | {details(i, by_code=self.by_code(i))} |" for i in items]  # fmt: skip
        after = [fill(s, items[0], self.names) for s in raw[middle[-1] + 1 :]]
        return first, rows, after + lock_steps(items[0], items, self.names)

    def by_code(self, i: AppFieldItem) -> bool:
        return name_of(i.app, i) in self.names.by_code.get((i.app, i.where), [])

    def access(self, items: list):
        """What `copilot apply` can't say of the modules and fields it made: who may use them."""
        steps = [s for i in items if isinstance(i, AppModuleItem) for s in access_steps(i, self.names)]  # fmt: skip
        for where in dict.fromkeys(i.where for i in items):
            mine = [i for i in items if i.where == where]
            fields = [f for i in mine for f in (i.fields if isinstance(i, AppModuleItem) else [i])]
            steps += lock_steps(mine[0], fields, self.names)
        return f"Say who may use what is new in {profiles.title(items[0].app)}", steps

    def rules_by_hand(self, items: list[AppWorkflowItem]):
        """What `copilot apply` could not tell the rules it made."""
        steps = []
        for i in items:
            add = [f"Fields it watches: {watched}." if (watched := self.names.watched(i)) else "",
                   f"Criteria: {asked}." if (asked := self.names.asked(i)) else ""]  # fmt: skip
            add = [a for a in add if a]
            then = (
                "Save, then Mark as Active." if add else "There is nothing to add. Mark as Active."
            )
            steps.append(" ".join([f"**{i.title}**, on {self.names.module(i.app, i.where)}:", *add, then]))  # fmt: skip
        title = profiles.title(items[0].app)
        notes = ["Do this after `copilot apply`: it makes these rules and switches them off at once, because its API can't be told criteria and watched fields."]  # fmt: skip
        if {i.runs for i in items} <= {
            x.function for x in self.plan.items if x.kind in drafts.KINDS
        }:
            notes.append("The code checks the criteria too. A rule without them only runs more often than it has to.")  # fmt: skip
        return f"Complete the rules in {title} and switch them on", f"{title}: Settings > Workflow Rules (under Automation)", steps, notes  # fmt: skip

    def started(self, i) -> str:
        """What starts the function of an integration or command, for the person who tries it."""
        link = f"through the connection `{i.connection}`"
        rules = [
            r for r in self.plan.items if isinstance(r, AppWorkflowItem) and r.runs == i.function
        ]
        if not rules:
            return f"Nothing to build here. Check that `{i.function}` runs when {i.event}, and that the connection `{i.connection}` works."  # fmt: skip
        names = " and ".join(f"**{r.label or r.title}**" for r in rules)
        made = f"starts `{i.function}` when {i.event}, {link}."
        if self.live and rules[0].app != "creator" and rules[0].trigger != "button":
            return f"Switch on the rule {names} now: Mark as Active. It {made}"
        return f"Nothing to build here. {names} {made}"

    def place(self, app: str, where: str) -> str:
        return f"{self.names.label(app, where) or where} ({profiles.title(app)})"

    def value(self, i, m) -> str:
        return self.names.field(i.source_app, i.source_where, m.source) if m.source else f'"{m.constant}"'  # fmt: skip

    def integration(self, i):
        rows = [f"| {self.place(i.source_app, i.source_where)} | {self.place(i.target_app, i.target_where)} |", "|---|---|"]  # fmt: skip
        for m, line in [(m, "") for m in i.mapping] + [(m, ", each line") for m in (i.lines.mapping if i.lines else [])]:  # fmt: skip
            by = f" (finds the {m.find.where} by {m.find.by})" if m.find else ""
            rows.append(
                f"| {self.value(i, m)} | {self.names.field(i.target_app, i.target_where, m.target)}{line}{by} |"
            )
        source, target = (self.place(a, w) for a, w in ((i.source_app, i.source_where), (i.target_app, i.target_where)))  # fmt: skip
        changes = i.action == "update"
        steps = [self.started(i),
                 f"Try it with one test record in {source}, and look {'at the one it changes' if changes else 'for it'} in {target}. Compare every field with the table."]  # fmt: skip
        if changes:
            steps.append("Start it a second time. Nothing more may change.")
        elif i.store_id_in or i.match_by:
            steps.append("Start it a second time. There still has to be only one record.")
        notes = ["This makes real records in live apps. Agree on the test record with the client."] if self.live else []  # fmt: skip
        return [*steps, "Remove the test records."], rows, notes

    def command(self, i):
        source, target = self.place(i.source_app, i.source_where), profiles.title(i.target_app)
        op = commands.operations(i.target_app).get(i.operation)
        rows = [f"| {target}: {i.operation.replace('_', ' ')} | {source} |", "|---|---|"]
        rows += [f"| {m.target} | {self.value(i, m)} |" for m in i.mapping]
        steps = [self.started(i),
                 f"Try it with one test record in {source}: {op.does if op else i.operation}. Then look in {target} whether it happened, and compare with the table."]  # fmt: skip
        if i.result_in:
            said = self.names.field(i.source_app, i.source_where, i.result_in)
            steps.append(f"The outcome is in **{said}**: `done`, or what was missing.")
        rule = next((r for r in self.plan.items if r.kind == "app_workflow" and r.runs == i.function), None)  # fmt: skip
        if (i.store_id_in or i.result_in) and not (rule and rule.trigger == "create"):
            steps.append("Start it a second time with the same record. Nothing more may happen.")
        notes = [f"Before you try it: {op.sends}"] if op and op.sends else []
        notes += ["This changes something in live apps. Agree on the test record with the client."] if self.live else []  # fmt: skip
        return [*steps, "Undo it by hand and remove the test records."], rows, notes

    def pull(self, i):
        source, own = profiles.title(i.source_app), (i.target_app, i.target_where)
        rows = [f"| {self.place(i.source_app, i.source_where)} | {self.place(*own)} |", "|---|---|"]
        rows += [f"| {self.value(i, m)} | {self.names.field(*own, m.target)}{', which tells the records apart' if m.target == i.match_by else ''} |" for m in i.mapping]  # fmt: skip
        if i.mode == "fill":
            return [f"Nothing to build here. Open the form and type a value of an existing record into **{self.names.field(*own, i.match_by)}**.",
                    "Leave the field: the others fill in. Then type one that does not exist: they are emptied, and a message says so."], rows, []  # fmt: skip
        steps = [f"Nothing to build here. Run `{i.function}` once with Execute, and read its last line: it says how many records are new, updated or could not be saved.",
                 f"Compare the number with {source}, and two or three records with the table.",
                 "Run it a second time: nothing may be new now."]  # fmt: skip
        only = " and ".join(conditions.words(c, c.field) for c in i.only)
        return steps, rows, [f"Only records for which this is true: {only}."] if only else []

    # ------------------------------------------------ a new Creator app

    def app_file(self, items: list):
        """Everything of a new app that its file makes."""
        link = self.in_file[items[0].id]
        f, path = self.files[link], creator_file.folder(self.project) / f"{link}.ds"
        used = {c for i in items if isinstance(i, AppFunctionItem) for c in i.connections}
        steps = [f"The connections have to be there first: {', '.join(f'`{c}`' for c in sorted(used))}."] if used else []  # fmt: skip
        steps += [
            f"Have the file ready: `{path}`.",
            f"In Creator choose {IMPORT}: Import > Local storage. Choose the file, then Save Script.",
            f"Open the settings of the new app and look at its link name. It has to be `{link}`, because this tool finds the app by it.",
            "Compare the app with the tables below: forms, fields, lists, functions and workflows.",
            *f.notes,
        ]  # fmt: skip
        rows: list[str] = []
        modules = [i for i in items if isinstance(i, AppModuleItem)]
        decided = [f"**{x.label}** in {i.label}" for i in modules for x in i.fields if x.later]
        steps.append("Before others work with it: Settings > User Permissions > Permissions. Make a permission set for each group, then add its users (that may send them a mail)."
                     + (f" Whoever only asks must not decide: in their set, More > Field Permissions next to the form makes {', '.join(decided)} Read Only." if decided else ""))  # fmt: skip
        for i in modules:
            lists = ", ".join([f"All {i.plural or i.label + 's'}", *(r.label for r in i.reports)])
            rows += [f"**{i.label}** ({i.id}), form `{i.where.partition('/')[2]}`, lists: {lists}", "", *field_table(i.app, i.fields, self.names.by_code.get((i.app, i.where), [])), ""]  # fmt: skip
        if rules := [i for i in items if isinstance(i, AppWorkflowItem)]:
            rows += ["**What starts the functions**", "", "| Ref. | Name | Starts when | Function |", "|---|---|---|---|"]  # fmt: skip
            rows += [
                f"| {i.id} | {i.title} | {starts_when(i, self.names)} | `{i.runs}` |" for i in rules
            ]
        notes = ["Creator's import of such files is there, but how they are written is not documented, and no file of this tool was imported into a real account yet. "
                 "If Creator refuses it, make the forms by hand: + next to the app's name > Form > From Scratch, then the fields of each table. "
                 f"The functions are in `{self.folder}`, and the table says what starts them.",
                 "An import always makes a new app. To change an app that is there, work in its builder."]  # fmt: skip
        return f"Import the Creator app '{f.name}'", steps, rows, notes

    # ------------------------------------------------ one part of the list

    def part(self, items: list) -> list[str]:
        i, rows, after = items[0], [], []
        build = profiles.get(i.app).build if isinstance(i, APP_ITEMS) else None
        if self.live and build and build.has_development:
            title, notes = f"Publish the {profiles.title(i.app)} app '{i.where.split('/')[0]}'", []
            where = "the app in the Creator builder > Environments, under Deploy"
            what = ", ".join(f"{x.title} ({x.where.partition('/')[2] or x.where})" for x in items)
            steps = [f"It was built in Development. Publish > Publish to Stage, and choose what belongs to it: {what}. "
                     "What depends on each other goes together.",
                     "Try it in Stage. Then Publish > Production, choose the version, Publish Now."]  # fmt: skip
            notes = ["Zoho can notify users about it: check whom it lists. A published version can't be taken back."]  # fmt: skip
            if (link := i.where.split("/")[0]) in self.files:
                file = golive.live_dir(self.project) / f"{link}.ds"
                notes.append(f"If the app was tried in another Creator account, import `{file}` here instead: {IMPORT}.")  # fmt: skip
            mine = [x.name for x in items if isinstance(x, AppFunctionItem)]
            if ready := [n for n in mine if self.path(n).parent != self.folder]:
                files = ", ".join(f"`{self.path(n)}`" for n in ready)
                steps.insert(0, "Right before you publish, replace the code in Development: it still writes to the test organization. "
                                f"The code for the live one is in {files}, below the header.")  # fmt: skip
            notes += self.ids(mine)
        elif i.id in self.in_file:
            title, steps, rows, notes = self.app_file(items)
            where, build = "", None
        elif _half_done(i, self) and isinstance(i, AppWorkflowItem):
            title, where, steps, notes = self.rules_by_hand(items)
        elif _half_done(i, self):
            title, steps = self.access(items)
            where, notes = "", ["Do this after `copilot apply`."]
        elif isinstance(i, AppModuleItem):
            title, where, notes = f"{i.title}: '{i.label}' in {profiles.title(i.app)}, {i.where}", "", []  # fmt: skip
            steps, after = module_steps(i, self.names)
            after += access_steps(i, self.names)
            rows = field_table(i.app, i.fields, self.names.by_code.get((i.app, i.where), []))
        elif isinstance(i, AppWorkflowItem):
            title, where = f"{i.title}: starts `{i.runs}` in {profiles.title(i.app)}", ""
            saved = (self.folder / f"{i.runs}.dg").exists()
            steps = app_steps(i, handoff.load_function_code(self.project, i.runs) if saved else None, self.names)  # fmt: skip
            notes = self.ids([i.runs]) if i.trigger in ("button", "schedule") and i.app == "books" else []  # fmt: skip
        elif isinstance(i, AppFieldItem):
            title, where = f"Fields in {profiles.title(i.app)}, {i.where}", ""
            steps, rows, after = self.app_fields(items)
            notes = []
        elif isinstance(i, AppFunctionItem):
            title, where, notes = f"{i.title}: `{i.name}` in {profiles.title(i.app)}", "", self.ids([i.name])  # fmt: skip
            path = self.path(i.name)
            code = handoff.load_function_code(self.project, i.name) if (self.folder / f"{i.name}.dg").exists() else None  # fmt: skip
            rules = [
                r for r in self.plan.items if isinstance(r, AppWorkflowItem) and r.runs == i.name
            ]
            steps = [f"Have the code ready: `{path}`." if code else self.code(i.name), *app_steps(i, code, self.names, rules)]  # fmt: skip
        elif i.kind == "field":
            title, notes = f"Fields in {i.module}", []
            where, steps, rows, after = self.fields(items)
        elif i.kind in ("integration", "command", "pull"):
            title, where = f"Try it: {i.title}", ""
            steps, rows, notes = getattr(self, i.kind)(i)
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
        why: dict[str, list[str]] = {}
        for x in items:
            why.setdefault(x.rationale, []).append(x.id)
        out += [f"- Why{f' ({', '.join(ids)})' if len(why) > 1 else ''}: {text}" for text, ids in why.items()]  # fmt: skip
        tests = [x.acceptance_test for x in items if x.acceptance_test]
        return [*out, f"- [ ] Done{': ' + ' / '.join(tests) if tests else ''}", ""]


def starts_when(i: AppWorkflowItem, names: Names | None = None) -> str:
    names = names or Names()
    what = {"create": "a record is created", "edit": "a record is edited", "create_or_edit": "a record is created or edited",
            "delete": "a record is deleted", "field_input": "somebody fills in the form", "button": f"somebody clicks {i.label}",
            "schedule": f"every {i.every}" + (f" at {i.at}" if i.at else "")}[i.trigger]  # fmt: skip
    watched = f", field {names.watched(i)}" if i.on_fields else ""
    return what + watched + (f", if {asked}" if (asked := names.asked(i)) else "")


def _together(i) -> tuple:
    """Fields of one form are one part of the list, and so is one Creator app when it is published."""
    if i.kind == "field":
        return ("field", i.module)
    if i.kind == "app_field":
        return ("app_field", i.app, i.where)
    return (i.id,)


def _half_done(i, build: _List) -> bool:
    """`copilot apply` makes it, but its API can't say everything: what a rule watches, who may use a
    module, which fields nobody should type into."""
    if build.live or build.plan.delivery.get(i.id) != "api":
        return False
    return isinstance(i, (AppWorkflowItem, AppModuleItem)) or isinstance(i, AppFieldItem) and build.by_code(i)  # fmt: skip


def _intro(project: Project, plan: Plan, live: bool, swaps: dict) -> list[str]:
    """`swaps`: the functions with the id of a test account in them."""
    org = OrgRegistry()
    build = org.get(project.info.org) if project.info.org else None
    crm = any(i.kind == "function" for i in plan.items)
    if not live:
        where = f" In the org '{build.name}' ({build.environment})." if build else ""
        rest = " The rest is built by `copilot apply`" + (
            " and `copilot deluge push`." if crm else "."
        )
        rest = rest if crm or "api" in plan.delivery.values() else ""
        return [f"What no API can do, in an order that works.{where}{rest}", ""]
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
    build = _List(project, plan, live)
    todo = in_order([i for i in plan.items if live or plan.delivery.get(i.id) in ("handoff", "decision") or _half_done(i, build)])  # fmt: skip
    for i in todo:  # what needs something that waits, waits too
        if need := [d for d in i.depends_on if d in waits and i.id not in waits]:
            waits[i.id] = f"it needs {title[need[0]]} ({need[0]})"

    out = [f"# {'Going live' if live else 'Steps by hand'}: {project.slug} (plan v{plan.version})", "", *_intro(project, plan, live, build.swaps)]  # fmt: skip
    now = [i for i in todo if i.id not in waits]

    def key(i) -> tuple:
        if live and isinstance(i, APP_ITEMS) and profiles.get(i.app).build.has_development:
            return ("app", i.app, i.where.split("/")[0])
        if _half_done(i, build):
            return ("rules" if isinstance(i, AppWorkflowItem) else "access", i.app)
        return ("app", build.in_file[i.id]) if i.id in build.in_file else _together(i)

    once = ("app", "rules", "access")  # one part of the list, wherever its items stand
    whole = {k: [i for i in now if key(i) == k] for k in map(key, now) if k[0] in once}
    n = 0
    for k, group in itertools.groupby(now, key):
        items = whole.pop(k, None) if k[0] in once else list(group)
        if items:  # an app is imported or published once
            n += 1
            head, *rest = build.part(items)
            out += [f"## {n}. {head}", *rest]
    if not now:
        out += ["Nothing in this plan has to be done by hand.", ""]
    if waiting := [i for i in todo if i.id in waits]:
        out += ["## Not yet", ""]
        out += [f"- {i.title} ({i.id}) waits: {waits[i.id] or 'for an answer of the client'}" for i in waiting] + [""]  # fmt: skip
    if live:
        tried = {
            i.function for i in now if i.kind in ("integration", "command")
        }  # switched on there
        rules = [i.title for i in now if i.kind == "workflow" or (i.kind == "app_workflow" and i.app != "creator" and i.runs not in tried)]  # fmt: skip
        out += ["## At the end", ""]
        out += [f"- Switch the workflow rules on, one by one: {', '.join(rules)}."] if rules else []
        what = "the live org with the plan, once it is" if project.info.org else "the live accounts with the plan, once they are"  # fmt: skip
        return "\n".join([*out, f"- `copilot verify {project.slug} --live` compares {what} connected (read-only) and linked.", ""])  # fmt: skip
    example = next((i.id for i in now), "P-001")
    return "\n".join([*out, "## Afterwards", "",
                      f"- `copilot verify {project.slug}` compares what is there with the plan.",
                      f'- What it can\'t read, you sign for: `copilot verify {project.slug} --confirm {example} --note "what you checked"`.', ""])  # fmt: skip
