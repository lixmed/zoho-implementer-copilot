"""Plays a generated Creator app in memory. Its forms, functions, buttons and what starts them are
read from the app file (.ds), so what is tried is the file that a person imports, not the plan.

It shows what the app does if Creator reads the file the way this tool does. Whether Creator accepts
the file can only be seen in Creator.
"""

import copy
import re
from types import SimpleNamespace

from mini_deluge import Form, Record, run

from copilot.apps.creator_app import Part, parse, prop

HOLDS = {"text": "text", "textarea": "text", "email": "text", "picklist": "text", "date": "date", "number": "number", "checkbox": "boolean"}  # fmt: skip


class _Rows(Form):
    """A form that also knows the fields nobody filled in: they are empty, not unknown."""

    def __init__(self, form):
        fields = form.fields.values()
        super().__init__(
            required=[f.link for f in fields if f.mandatory],
            unique=[f.link for f in fields if "unique" in f.node.header.split()],
            **{f.link: HOLDS[f.type] for f in fields if not f.ref},
        )
        self.empty = {f.link: f.default for f in fields}

    def insert(self, **values):
        assert not (unknown := set(values) - set(self.empty)), f"no field {unknown}"
        return super().insert(**self.empty | values)


class PlayedApp:
    def __init__(self, text: str, zoho):
        self.app, self.zoho = parse(text), zoho
        assert (self.app.problems, self.app.unknown) == ([], [])
        self.forms = {link: _Rows(f) for link, f in self.app.forms.items()}
        self.functions = {f.link: f for f in self.app.functions}
        self.thisapp = SimpleNamespace(**{name: self._starter(f) for name, f in self.functions.items()})  # fmt: skip
        self.ran: list[tuple] = []  # (function, what it said)

    def _text(self, node) -> str:
        return self.app.text[node.start : node.end].strip("\n")

    def _starter(self, f: Part):
        names = [x.split()[-1] for x in f.inputs.split(",") if x.strip()]

        def start(*given):
            assert len(given) == len(names), f"{f.link} takes {names}"
            said, _ = run(self._text(f.node), self.zoho, **self.forms, **dict(zip(names, given, strict=True)))  # fmt: skip
            self.ran.append((f.link, said))

        return start

    def _start(self, workflow: Part, **names) -> None:
        (script,) = [n for n in workflow.node.walk() if n.header in ("custom deluge script", "on click")]  # fmt: skip
        run(self._text(script), self.zoho, thisapp=self.thisapp, status="", **self.forms, **names)

    def _event(self, form: str, event: str, **names) -> None:
        for w in self._waiting(form, event):
            if "on load" not in [n.header for n in w.node.walk()]:
                self._start(w, **names)

    def _waiting(self, form: str, event: str) -> list[Part]:
        return [w for w in self.app.workflows if w.kind == "form" and w.form == form and w.active
                and prop(self.app, w.node, "record event") == event]  # fmt: skip

    def _typed(self, form: str, event: str, values: dict) -> None:
        """Nobody can fill in a field that the form hides or locks when it opens."""
        shut = {n for w in self._waiting(form, event) for n in re.findall(r"(?:hide|disable) (\w+);", self._text(w.node))}  # fmt: skip
        assert not (typed := shut & set(values)), f"the form does not let anybody fill in {typed}"

    # ---------------------------------------------------------------- what people do in it

    def submit(self, form: str, **values) -> Record:
        self._typed(form, "on add", values)
        new = self.forms[form].insert(**values)
        record = next(r for r in self.forms[form].rows if new == r.ID)
        self._event(form, "on add", input=record)
        return record

    def edit(self, form: str, record: Record, **values) -> None:
        self._typed(form, "on edit", values)
        old = copy.copy(record)
        for name, value in Record(**values).__dict__.items():
            setattr(record, name, value)
        self._event(form, "on edit", input=record, old=old)

    def buttons(self, report: str, record: Record) -> list[str]:
        """The buttons that somebody sees next to this record in this list."""
        (r,) = [r for r in self.app.reports if r.link == report]
        out = []
        for n in (n for n in r.node.walk() if n.header.startswith("custom action")):
            if "condition" in self._text(n):
                field = re.search(r"condition = \((\w+) is not null\)", self._text(n))[1]
                if getattr(record, field) in (None, ""):
                    continue
            out.append(n.header.split('"')[1])
        return out

    def click(self, report: str, button: str, record: Record) -> None:
        assert button in self.buttons(report, record), f"nobody sees '{button}' here"
        (r,) = [r for r in self.app.reports if r.link == report]
        (n,) = [n for n in r.node.walk() if n.header == f'custom action "{button}"']
        name = prop(self.app, n, "workflow")
        self._start(next(w for w in self.app.workflows if w.link == name), input=record)

    def switch_on(self, label: str) -> None:
        next(w for w in self.app.workflows if w.label == label).active = True

    def night(self) -> None:
        for w in self.app.workflows:
            if w.kind == "schedule" and w.active:
                self._start(w)

    def rows(self, report: str) -> list[Record]:
        """What a list shows, by its criteria."""
        (r,) = [r for r in self.app.reports if r.link == report]
        only = re.search(r"show all rows from \w+\s*(?:\[(\w+) == \"(.*?)\"\])?", self._text(r.node))  # fmt: skip
        return [x for x in self.forms[r.form].rows if not only[1] or getattr(x, only[1]) == only[2]]
