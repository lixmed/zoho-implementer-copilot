"""Code that was written and tried with test accounts, for the client's live ones.

The id of a Books organization (and of others) is written into the Deluge that uses it. Deploying a
sandbox, or publishing a Creator app, takes the code along as it is, so the live org would keep
writing to the test organization.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from copilot.apps import links, profiles
from copilot.apps.connection import AppConnection, AppRegistry
from copilot.deluge import handoff
from copilot.impact.code_refs import Code
from copilot.impact.schema import FunctionSource
from copilot.planner.schema import Plan
from copilot.projects.workspace import Project


@dataclass(frozen=True)
class Swap:
    test: AppConnection
    live: AppConnection | None  # None: no live account of this app is linked


def _accounts(project: Project) -> list[AppConnection]:
    linked = set(project.info.apps)
    return [c for c in AppRegistry().list() if c.slug in linked]


def _places(source: str, account: str) -> list[int]:
    """Where the id stands on its own, in a text or as a number. Comments don't count."""
    code = Code(source)
    whole = re.compile(rf"(?<!\w){re.escape(account)}(?!\w)")
    texts = [at + m.start() for at, text in code.literals for m in whole.finditer(text)]
    return sorted({*texts, *(m.start() for m in whole.finditer(code.bare))})


def swaps(project: Project, code: str) -> list[Swap]:
    """The test accounts whose id is in this code."""
    accounts = _accounts(project)
    return [
        Swap(t, next((c for c in accounts if c.app == t.app and c.live), None))
        for t in accounts
        if t.environment == "test" and _places(code, t.account)
    ]


def for_live(project: Project, code: str) -> str:
    for s in swaps(project, code):
        if s.live:
            for at in reversed(_places(code, s.test.account)):
                code = code[:at] + s.live.account + code[at + len(s.test.account) :]
    return code


def live_dir(project: Project) -> Path:
    return project.path / "handoff" / "live"


def functions(project: Project, plan: Plan) -> dict[str, list[Swap]]:
    """Saved functions of the plan (and their testable cores) that name a test account."""
    out = {}
    for i in plan.items:
        if i.kind not in ("function", "app_function"):
            continue
        for name in (f"{i.name}{handoff.CORE_SUFFIX}", i.name):
            try:
                found = swaps(project, handoff.load_function_code(project, name))
            except LookupError:
                continue
            if found:
                out[name] = found
    return out


def write_code(project: Project, plan: Plan) -> None:
    """A copy with the live ids for each function that needs one. What is tested stays as it is."""
    folder = live_dir(project)
    ready = [name for name, found in functions(project, plan).items() if all(s.live for s in found)]
    for old in folder.glob("*.dg"):
        if old.stem not in ready:
            old.unlink()
    if ready:
        folder.mkdir(parents=True, exist_ok=True)
    for name in ready:
        text = (handoff.handoff_dir(project) / f"{name}.dg").read_text("utf-8")
        (folder / f"{name}.dg").write_text(for_live(project, text), "utf-8")


def writes_to_live(project: Project, code: str) -> list[str]:
    """Live accounts of other apps this code can write to. Without an id in the code it is taken to
    be the live one: whoever tests it has to know."""
    accounts = _accounts(project)
    source = FunctionSource(id="code", api_name="code", code=code)
    written = {x.app for x in links.find([source], [], "CRM") if x.action != "reads from"}
    out = []
    for c in accounts:
        if not c.live or profiles.short(c.app) not in written:
            continue
        tests = [t for t in accounts if t.app == c.app and t.environment == "test"]
        if _places(code, c.account) or not any(_places(code, t.account) for t in tests):
            out.append(c.label())
    return out
