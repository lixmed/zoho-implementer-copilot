"""App profiles: how to read, address and build in one Zoho app, as data instead of code.

A profile says where an app lists its fields, which read-only permissions that needs, how Deluge
addresses it, and where a person (or an agent in the browser) builds in it. Supporting another app
means writing one JSON file (docs/apps.md), not changing this tool.

A profile can't widen what the tool may do. It is checked for this: GET only, Zoho hosts only,
permissions that end in .READ only, and only the paths it names.
"""

from __future__ import annotations

import json
import re
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from copilot.orgs.registry import home_dir

_PATH = re.compile(r"(/[A-Za-z0-9_.{}-]+)+")
_SCOPE = re.compile(r"Z?[A-Za-z]+\.[A-Za-z_.]+\.read", re.I)
Path_ = Annotated[str, Field(description="path on the app's host; {container} is filled in")]


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AccountSpec(_Spec):
    """How to list the organizations of the login, and how to say which one is meant."""

    path: Path_
    rows: str = Field(description="where the list is in the answer, e.g. 'data'")
    id: str
    name: str
    send_as: Literal["header", "param"]
    send_name: str = Field(pattern=r"^[A-Za-z_-]+$")


class ContainerSpec(_Spec):
    """Modules or forms: either read from a path, or a fixed list of names."""

    names: list[str] = Field(default_factory=list)
    path: Path_ | None = None
    rows: str = ""
    id: str = ""
    name: str = ""

    @model_validator(mode="after")
    def _one_way(self):
        if bool(self.names) == bool(self.path):
            raise ValueError("containers need either `names` or `path`")
        if self.path and not (self.rows and self.id and self.name):
            raise ValueError("containers with a `path` need `rows`, `id` and `name`")
        return self


class FieldSpec(_Spec):
    path: Path_
    params: dict[str, str] = Field(default_factory=dict)
    rows: str
    id: str
    name: str
    type: str
    required: str | None = None
    custom_only: bool = Field(default=False, description="true: system fields are not listed")


class DelugeSpec(_Spec):
    """zoho.<service>.<task>(...). Positions count from 0."""

    service: str = Field(pattern=r"^[a-z]+$")
    container_at: int = Field(ge=0, le=5)
    create: dict[str, int] = Field(description="task name -> position of the values map")
    update: dict[str, int] = Field(default_factory=dict)
    ignore_keys: list[str] = Field(default_factory=list)
    create_call: str = Field(description="template with {org} {where} {values} {connection}")
    new_id: str | None = Field(default=None, description="expression for the new record's id")
    # updating: {record} is a text variable with the id, {report} is Creator's report
    update_call: str | None = None
    update_id_key: str | None = Field(default=None, description="the id goes into the values, under this key")  # fmt: skip
    updated: str | None = Field(default=None, description="condition that is true after a good update")  # fmt: skip
    no_update: list[str] = Field(default_factory=list, description="modules whose update needs full lists")  # fmt: skip
    quiet: bool = Field(default=False, description="the docs say these calls start no workflows")
    # finding a record: {key} is the field, {match} a text variable with the value
    search_call: str | None = None
    search_rows: str = "response"
    search_id: str = "id"
    search_limit: int = 200
    search_none: str | None = Field(default=None, description="true when the answer says: nothing matches")  # fmt: skip
    search_refuses: str = Field(default="\"\\(),|", description="characters that could end the value in search_call")  # fmt: skip
    search_escapes: str = Field(default="", description="characters its docs want escaped with a backslash")  # fmt: skip
    modules: dict[str, str] = Field(default_factory=dict, description="where -> its name in Deluge")
    no_connection_in: list[str] = Field(
        default_factory=list, description="apps whose code must leave the connection out of these tasks")  # fmt: skip
    date_format: str | None = Field(default=None, description="how it wants dates")


class RecordSpec(_Spec):
    """What the docs say about creating one kind of record. For apps whose settings list only
    custom fields, so that a wrong name or a missing customer is seen before the code runs."""

    required: list[str] = Field(default_factory=list)
    asks_for: list[str] = Field(
        default_factory=list, description="marked as required in the docs, but maybe not always")  # fmt: skip
    text: list[str] = Field(default_factory=list)
    number: list[str] = Field(default_factory=list)
    boolean: list[str] = Field(default_factory=list)
    date: list[str] = Field(default_factory=list)
    nested: list[str] = Field(default_factory=list, description="lists and groups of fields")
    lines: RecordSpec | None = Field(default=None, description="one entry of line_items")
    search_by: list[str] = Field(default_factory=list, description="fields its search takes")
    search_by_id: list[str] = Field(
        default_factory=list, description="ids its search takes but does not repeat in the answer")  # fmt: skip
    scope: str = Field(default="", description="permission without its last part, e.g. ZohoBooks.invoices")  # fmt: skip

    def names(self) -> list[str]:
        return [*self.text, *self.number, *self.boolean, *self.date, *self.nested]


class BuildSpec(_Spec):
    """Where fields and functions are made. Used for the handoff pack and for browser builds."""

    editor_url: str | None = None
    field_steps: list[str]
    function_steps: list[str]
    script_steps: list[str] = Field(
        default_factory=list
    )  # code without a header: a workflow's script
    code_editor: Literal["codemirror"] | None = None  # the editor the place/read scripts work with
    hints: list[str] = Field(default_factory=list)
    type_names: dict[str, str] = Field(default_factory=dict, description="type in the plan -> on the screen")  # fmt: skip
    has_development: bool = False  # the app has its own development environment
    connection_path: str = "My Connections > Create Connection"  # as in the general Deluge help
    connection_hint: str = ""


class Profile(_Spec):
    app: str = Field(pattern=r"^[a-z][a-z0-9_]{1,30}$")
    title: str = Field(pattern=r"^Zoho [A-Za-z0-9 ]{2,30}$|^Bigin$")
    host: str = Field(pattern=r"^[a-z]{2,20}$", description="'api', or 'desk' for desk.zoho.<dc>")
    scopes: list[str] = Field(default_factory=list)
    account: AccountSpec | None = None
    containers: ContainerSpec | None = None
    fields: FieldSpec | None = None
    ok_code: int | None = None  # the answer's `code` when all went well, if the app sends one
    deluge: DelugeSpec | None = None
    records: dict[str, RecordSpec] = Field(default_factory=dict)
    build: BuildSpec
    docs: str = ""
    unverified: list[str] = Field(default_factory=list)
    built_in_reader: bool = False  # Creator, Books and People are read by their own code

    @property
    def short(self) -> str:
        return self.title.removeprefix("Zoho ")

    @field_validator("scopes")
    @classmethod
    def _read_only(cls, value):
        for s in value:
            if not _SCOPE.fullmatch(s):
                raise ValueError(f"only permissions that end in .READ are allowed, not {s!r}")
        return value

    @model_validator(mode="after")
    def _usable(self):
        for p in self.paths():
            if (
                not _PATH.fullmatch(p)
                or ".." in p
                or set(re.findall(r"\{(\w*)\}", p)) - {"container"}
            ):
                raise ValueError(f"not an allowed path: {p!r}")
        if not self.built_in_reader and not (self.scopes and self.containers and self.fields):
            raise ValueError("a profile needs `scopes`, `containers` and `fields`")
        if self.build.editor_url and not re.match(
            r"https://[a-z]+\.zoho\.\{tld\}/", self.build.editor_url
        ):
            raise ValueError("editor_url must start with https://<app>.zoho.{tld}/")
        return self

    def paths(self) -> list[str]:
        specs = (self.account, self.containers, self.fields)
        return [s.path for s in specs if s is not None and s.path]

    def allowed(self) -> re.Pattern:
        def pattern(path: str) -> str:
            return re.escape(path).replace(r"\{container\}", r"[A-Za-z0-9_-]+")

        return re.compile("|".join(f"(?:{pattern(p)})" for p in self.paths()) or r"(?!)")


# ---------------------------------------------------------------- where profiles come from


RESERVED = {"crm"}


@cache
def built_in() -> dict[str, Profile]:
    out = {}
    for f in resources.files("copilot.apps").joinpath("builtin").iterdir():
        if f.name.endswith(".json"):
            p = Profile.model_validate_json(f.read_text("utf-8"))
            out[p.app] = p
    return out


def user_dir() -> Path:
    return home_dir() / "app-profiles"


def parse(text: str) -> Profile:
    """A profile written by the user. It can't replace a built-in one or claim its reader."""
    p = Profile.model_validate_json(text)
    if p.app in RESERVED or p.app in built_in():
        raise ValueError(f"'{p.app}' is built in")
    if p.built_in_reader:
        raise ValueError("built_in_reader is only for the apps that come with this tool")
    return p


def add(text: str) -> Profile:
    p = parse(text)
    user_dir().mkdir(parents=True, exist_ok=True)
    (user_dir() / f"{p.app}.json").write_text(p.model_dump_json(indent=2), "utf-8")
    return p


def all_profiles() -> dict[str, Profile]:
    out = dict(built_in())
    for path in sorted(user_dir().glob("*.json")) if user_dir().exists() else []:
        try:
            p = parse(path.read_text("utf-8"))
        except ValueError:
            continue  # reported by `copilot app-profile list`; a broken file must not stop the rest
        out[p.app] = p
    return out


def broken_files() -> dict[str, str]:
    out = {}
    for path in sorted(user_dir().glob("*.json")) if user_dir().exists() else []:
        try:
            parse(path.read_text("utf-8"))
        except ValueError as exc:
            out[path.name] = str(exc).splitlines()[-1][:200]
    return out


def get(app: str) -> Profile:
    known = all_profiles()
    if app not in known:
        raise LookupError(f"no profile for the app {app!r} (known: {', '.join(sorted(known))}). "
                          "Add one with: copilot app-profile add <file>")  # fmt: skip
    return known[app]


def title(app: str) -> str:
    """'Zoho Desk' for 'desk'. Also for apps without a profile, so it can be used in messages."""
    if app == "crm":
        return "Zoho CRM"
    p = all_profiles().get(app)
    return p.title if p else f"Zoho {app.capitalize()}"


def short(app: str) -> str:
    return title(app).removeprefix("Zoho ")


def by_service() -> dict[str, Profile]:
    """Deluge service name -> profile."""
    return {p.deluge.service: p for p in all_profiles().values() if p.deluge}


def template() -> str:
    """A starting point for a new profile: the Desk one, which uses every part."""
    p = built_in()["desk"]
    return json.dumps(
        p.model_dump(exclude={"built_in_reader"}) | {"app": "myapp", "title": "Zoho My App"},
        indent=2,
    )
