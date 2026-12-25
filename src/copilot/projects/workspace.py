"""Client project workspaces, in a folder the user chooses (outside the git repo).

<root>/<client>/<project>/
    project.json          client, project, linked org slug
    requirements/         whatever the client sent (docs/client-files.md)
    plans/plan.vN.json    machine-readable plan versions
    plans/plan.vN.md      human-readable rendering
    plans/approvals.json  who approved which version, signed
    exports/              sign-off doc, UAT script, change requests
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel, Field

from copilot.orgs.registry import (
    NO_CRM,
    NO_CRM_LIVE,
    WRITABLE_ENVS,
    OrgRegistry,
    home_dir,
    slugify,
)


class ProjectInfo(BaseModel):
    client: str
    project: str
    slug: str  # "<client-slug>/<project-slug>"
    org: str | None = None  # developer/sandbox/test org: plans are checked and applied here
    production_org: str | None = None  # the client's live org: read-only
    apps: list[str] = Field(default_factory=list)  # connected Creator / Books, read-only


class OrgRoleError(ValueError):
    pass


class WorkspaceNotConfiguredError(LookupError):
    pass


def _config_path() -> Path:
    return home_dir() / "config.json"


def _read_config() -> dict:
    p = _config_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def set_workspace_root(path: Path) -> Path:
    path = path.expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    cfg = _read_config()
    cfg["workspace_root"] = str(path)
    _config_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return path


def workspace_root() -> Path:
    if env := os.environ.get("COPILOT_PROJECTS"):
        return Path(env)
    root = _read_config().get("workspace_root")
    if not root:
        raise WorkspaceNotConfiguredError(
            "no projects folder set. Run: copilot workspace set C:/path/to/ZohoProjects"
        )
    return Path(root)


class Project:
    def __init__(self, path: Path, info: ProjectInfo):
        self.path = path
        self.info = info

    @property
    def requirements_dir(self) -> Path:
        return self.path / "requirements"

    @property
    def plans_dir(self) -> Path:
        return self.path / "plans"

    @property
    def exports_dir(self) -> Path:
        return self.path / "exports"

    @property
    def slug(self) -> str:
        return self.info.slug

    def target(self, live: bool = False) -> str | None:
        """What reports and changes are filed under: the CRM org, or "no CRM" if there are only
        other apps. None: nothing is linked."""
        if live:
            return self.info.production_org or (NO_CRM_LIVE if self.info.apps else None)
        return self.info.org or (NO_CRM if self.info.apps else None)


def check_org_roles(org: str | None, production_org: str | None) -> None:
    """A sandbox cannot stand in for the live org, and the live org is never applied to."""
    registry = OrgRegistry()
    if org and registry.get(org).environment not in WRITABLE_ENVS:
        raise OrgRoleError(
            f"'{org}' is a {registry.get(org).environment} org, which is never written to. "
            "Link it with --production-org, and use --org for a sandbox"
        )
    if production_org and registry.get(production_org).environment != "production":
        raise OrgRoleError(f"'{production_org}' is not a production org. Link it with --org")


def link_orgs(
    project: Project, org: str | None, production_org: str | None, apps: list[str] | None = None
) -> None:
    """Change the given links, keep the others. Apps are added to the ones already there."""
    check_org_roles(org, production_org)
    given: dict = {k: v for k, v in (("org", org), ("production_org", production_org)) if v}
    if apps:
        given["apps"] = list(dict.fromkeys([*project.info.apps, *apps]))
    project.info = project.info.model_copy(update=given)
    (project.path / "project.json").write_text(
        project.info.model_dump_json(indent=2), encoding="utf-8"
    )


def create_project(
    client: str, project: str, org: str | None = None, production_org: str | None = None
) -> Project:
    slug = f"{slugify(client)}/{slugify(project)}"
    path = workspace_root() / slug
    if (path / "project.json").exists():
        raise FileExistsError(f"project {slug} already exists at {path}")
    for sub in ("requirements", "plans", "exports"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    info = ProjectInfo(
        client=client, project=project, slug=slug, org=org, production_org=production_org
    )
    (path / "project.json").write_text(info.model_dump_json(indent=2), encoding="utf-8")
    return Project(path, info)


def open_project(slug: str) -> Project:
    path = workspace_root() / slug
    meta = path / "project.json"
    if not meta.exists():
        known = ", ".join(p.slug for p in list_projects()) or "none"
        raise LookupError(f"unknown project {slug!r} (known: {known})")
    return Project(path, ProjectInfo.model_validate_json(meta.read_text(encoding="utf-8")))


def list_projects() -> list[Project]:
    try:
        root = workspace_root()
    except WorkspaceNotConfiguredError:
        return []
    out = []
    for meta in sorted(root.glob("*/*/project.json")):
        out.append(Project(meta.parent, ProjectInfo.model_validate_json(meta.read_text("utf-8"))))
    return out
