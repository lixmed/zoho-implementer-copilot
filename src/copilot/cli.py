"""Command line: `copilot <command>`."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import webbrowser
from pathlib import Path

import httpx

from copilot.auth import console, keys, oauth, secrets
from copilot.auth.dc import DATA_CENTRES, dc_for_accounts_server, get_dc
from copilot.orgs.registry import (
    NO_CRM,
    NO_CRM_LIVE,
    OrgProfile,
    OrgRegistry,
    environment_from_api_domain,
    shown,
    slugify,
)
from copilot.orgs.session import open_read_client
from copilot.zoho import metadata
from copilot.zoho.client import ZohoAPIError, ZohoReadClient


def cmd_client_set(args: argparse.Namespace) -> int:
    try:
        creds = secrets.load_client()
    except secrets.MissingSecretError:
        creds = None
    client_id = input(f"Zoho client ID{f' [{creds.client_id}]' if creds else ''}: ").strip()
    if not client_id and creds:
        client_id = creds.client_id
    if not client_id:
        print("client ID is required", file=sys.stderr)
        return 1
    stored = dict(creds.secrets) if creds and creds.client_id == client_id else {}
    for key in args.dc:
        dc = get_dc(key)
        secret = getpass.getpass(f"Client secret for {dc.label} ({dc.key}), input hidden: ").strip()
        if secret:
            stored[dc.key] = secret
    secrets.save_client(secrets.ClientCredentials(client_id=client_id, secrets=stored))
    print(
        f"Saved to OS keychain. Data centres with a secret: {', '.join(sorted(stored)) or 'none'}"
    )
    return 0


class _Unlock:
    """Asks for the passphrase at the console the first time a write needs it, once per command."""

    def __init__(self, reason: str):
        self.reason, self._key = reason, None

    def __call__(self) -> keys.UnlockedKey:
        if self._key is None:
            self._key = keys.unlock(
                console.read_secret(f"{self.reason}\nPassphrase (input hidden): ")
            )
        return self._key


def _require_human() -> None:
    """Before any work: there is a key, and a person at a real console who can unlock it."""
    if not keys.exists():
        raise keys.NoKeyError()
    console.require()


def _typed(expected: str):
    return lambda prompt: console.read_line(prompt) == expected


def _shown(text: str) -> bool:
    """For steps where seeing it and then entering the passphrase is the confirmation."""
    console.show(text)
    return True


def _confirm_test_run(name: str):
    """Show what a test run will do. Calls that reach outside need a typed yes, once per list, and
    every time if they can write to a live account."""
    accepted: set[tuple[str, ...]] = set()

    def confirm(preview) -> bool:
        if not preview.live and (not preview.effects or preview.effects in accepted):
            return _shown(preview.text)
        if not _typed(name)(f"{preview.text}\nType {name} to run it anyway: "):
            return False
        accepted.add(preview.effects)
        return True

    return confirm


def cmd_keys_init(args: argparse.Namespace) -> int:
    console.require()
    if keys.exists():
        if not args.replace:
            print(
                "An approval key already exists (copilot keys status). To start over, e.g. after "
                "forgetting the passphrase: copilot keys init --replace",
                file=sys.stderr,
            )
            return 2
        if not _typed("REPLACE")(
            "Replacing the key cancels every approval and makes stored write access unusable. "
            "Each org must be reconnected with --allow-writes, and its old write token revoked in "
            "your Zoho account's list of connected apps. Type REPLACE to continue: "
        ):
            print("Nothing changed.", file=sys.stderr)
            return 2
    print(
        "Choose a passphrase only you know. It cannot be recovered. Never give it to an AI agent."
    )
    first = console.read_secret(
        f"New passphrase (at least {keys.MIN_PASSPHRASE} characters, hidden): "
    )
    keys.check_passphrase(first)
    if console.read_secret("Repeat it: ") != first:
        print("The two entries differ. Nothing was saved.", file=sys.stderr)
        return 2
    key = keys.create(first, replace=args.replace)
    print(f"Approval key created. Fingerprint: {keys.fingerprint(key.public_key)}")
    return 0


def cmd_keys_status(args: argparse.Namespace) -> int:
    public = keys.public_key()
    if public is None:
        print("No approval key. Create one with: copilot keys init")
        return 1
    print(f"Approval key fingerprint: {keys.fingerprint(public)}")
    return 0


class _StaticToken:
    def __init__(self, token: str):
        self._token = token

    def get(self, force_refresh: bool = False) -> str:
        return self._token


class _Grant:
    """One completed consent: the tokens, and how to take them back."""

    def __init__(self, http, creds, callback, dc, tok):
        self.http, self.creds, self.callback, self.dc, self.tok = http, creds, callback, dc, tok
        self.reader = ZohoReadClient(tok.api_domain, _StaticToken(tok.access_token), http=http)

    def scopes(self, requested: tuple[str, ...]) -> list[str]:
        return self.tok.scope.replace(",", " ").split() if self.tok.scope else list(requested)

    def revoke(self) -> None:
        oauth.revoke_refresh_token(
            self.http,
            self.callback.accounts_server,
            self.creds.client_id,
            self.creds.secret_for(self.dc.key),
            self.tok.refresh_token,
        )


def _consent(http, creds, scopes: tuple[str, ...], port: int) -> _Grant | None:
    redirect, state = oauth.redirect_uri(port), oauth.new_state()
    verifier, challenge = oauth.new_pkce_pair()
    url = oauth.build_authorize_url(creds.client_id, redirect, scopes, state, challenge)
    print(f"Redirect URI (must be registered in api-console.zoho.com): {redirect}")
    print("Opening Zoho consent page. If it doesn't open, paste this URL into a browser:\n")
    print(url, "\n")
    webbrowser.open(url)
    callback = oauth.wait_for_callback(port, state)
    dc = dc_for_accounts_server(callback.accounts_server)
    tok = oauth.exchange_code(
        http,
        callback.accounts_server,
        creds.client_id,
        creds.secret_for(dc.key),
        callback.code,
        redirect,
        verifier,
    )
    print(f"Token exchange OK (request format: {oauth.last_transport}).")
    if not tok.refresh_token:
        print(
            "Zoho did not return a refresh token; cannot keep the org connected.", file=sys.stderr
        )
        return None
    return _Grant(http, creds, callback, dc, tok)


def _requested_write_scopes(args: argparse.Namespace) -> tuple[str, ...]:
    from copilot.zoho.write import (
        BUILDER_WRITE_SCOPES,
        FUNCTION_EXECUTE_SCOPES,
        FUNCTION_WRITE_SCOPES,
        test_record_scopes,
    )

    scopes: tuple[str, ...] = ()
    if args.allow_writes:
        scopes += FUNCTION_WRITE_SCOPES + BUILDER_WRITE_SCOPES
        print(
            "Write access will cover: Deluge functions, modules, fields, layouts, "
            "workflow rules and their actions (no record access)."
        )
    if args.allow_test_records:
        modules = [m.strip() for m in (args.test_modules or "").split(",") if m.strip()]
        if not modules:
            raise ValueError(
                "--allow-test-records needs --test-modules, e.g. --test-modules Leads,Deals"
            )
        scopes += test_record_scopes(modules)
        if not args.no_execute_scope:
            scopes += FUNCTION_EXECUTE_SCOPES
        print(
            f"Test-record access will cover {modules} (fake test records only; sandbox/test orgs)."
        )
    # org.READ is only used to check that the second consent was given for the same org
    return (*scopes, "ZohoCRM.org.READ") if scopes else ()


def _drop_legacy_token(http, creds, slug: str) -> None:
    """Older versions kept one token that could also write. Take it back before reconnecting."""
    token = secrets.load_legacy_token(slug)
    if not token:
        return
    try:
        org = OrgRegistry().get(slug)
        oauth.revoke_refresh_token(
            http, org.accounts_server, creds.client_id, creds.secret_for(org.dc), token
        )
        print("Revoked the old combined read/write token of this org.")
    except (oauth.OAuthError, LookupError, httpx.HTTPError) as exc:
        print(
            f"Could not revoke the old token at Zoho ({exc}). It is deleted from this machine; "
            "also remove this app from your Zoho account's connected apps.",
            file=sys.stderr,
        )
    secrets.delete_legacy_token(slug)


def cmd_connect(args: argparse.Namespace) -> int:
    wants_writes = args.allow_writes or args.allow_test_records
    if wants_writes and (args.read_only or args.env == "production"):
        print(
            "refused: a production org can only be connected with --read-only, and --read-only "
            "cannot be combined with --allow-writes or --allow-test-records",
            file=sys.stderr,
        )
        return 2
    if args.env == "production" and not args.read_only:
        print(
            "refused: this is a live org. To read its setup (never records, never writing), add "
            "--read-only",
            file=sys.stderr,
        )
        return 2
    slug = slugify(args.slug or args.name)
    creds = secrets.load_client()
    write_scopes = _requested_write_scopes(args)
    key = None
    if write_scopes:
        _require_human()
        key = _Unlock(f"Write access for '{slug}' will be stored encrypted with your key.")()
    elif args.env in ("test", "production"):
        console.require()  # the org id has to be typed below

    with httpx.Client(timeout=30.0) as http:
        _drop_legacy_token(http, creds, slug)
        if write_scopes:
            print("\nZoho will ask twice: first for read-only access, then for write access.")
        profile = _connect_read(args, slug, http, creds)
        if isinstance(profile, int):
            return profile
        if write_scopes:
            return _connect_write(args, profile, http, creds, write_scopes, key)
    return 0


def _connect_read(args: argparse.Namespace, slug: str, http, creds) -> OrgProfile | int:
    """First consent: READ scopes only. Saves the token the MCP server uses."""
    grant = _consent(http, creds, oauth.LEVEL1_SCOPES, args.port)
    if grant is None:
        return 1
    tok, reader = grant.tok, grant.reader
    detected = environment_from_api_domain(tok.api_domain)

    def refuse(message: str, show_edition: bool = True) -> int:
        print(f"Refusing: {message} Nothing was saved.", file=sys.stderr)
        if show_edition:
            try:  # evidence for the user: how does Zoho describe this org's edition?
                print("Org edition info (no names/emails):", file=sys.stderr)
                print(json.dumps(metadata.org_edition_info(reader), indent=2), file=sys.stderr)
            except Exception as exc:  # noqa: BLE001 (diagnostic only, must not block revoke)
                print(f"(could not read org edition info: {exc})", file=sys.stderr)
        grant.revoke()
        return 2

    granted = grant.scopes(oauth.LEVEL1_SCOPES)
    # Not "ends with .READ": ZohoCRM.modules.READ does too, and it reads customer records.
    extra = sorted(set(granted) - set(oauth.LEVEL1_SCOPES))
    if extra:
        return refuse(f"Zoho granted more than was asked for ({', '.join(extra)}).", False)

    environment = detected
    if args.env == "test":
        # Your own free/trial org: Zoho reports it as "production". Accept it only if it's
        # unpaid AND the user confirms its id. A real client's live org is almost always paid.
        if detected != "production":
            return refuse(
                f"--env test is for a production-type org you own, but Zoho says this is {detected}; use --env {detected}."
            )
        lic = metadata.org_edition_info(reader).get("license_details", {})
        if lic.get("paid") is not False:
            return refuse(
                "this org has a PAID license, so it looks like a real (client) org. --env test only accepts unpaid orgs."
            )
        org_info = metadata.get_org(reader)
        org_id = str(org_info.get("id", ""))
        about = (
            f"\nOrg: {org_info.get('company_name', '?')} (id {org_id}): "
            f"{lic.get('paid_type')}, {lic.get('trial_type')} trial until {lic.get('trial_expiry')}"
        )
        if not org_id or not _typed(org_id)(
            f"{about}\nType the org id to confirm this is YOUR OWN test org with fake data only: "
        ):
            return refuse("org id not confirmed.", show_edition=False)
        environment = "test"
        edition = f"{lic.get('paid_type')} ({lic.get('trial_type')} trial)"
    elif detected != args.env:
        return refuse(
            f"you said --env {args.env} but Zoho issued a token for a {detected} "
            f"environment ({tok.api_domain}). If this is your own unpaid test org, use --env test."
        )
    else:
        org_info = metadata.get_org(reader)
        edition = org_info.get("type")

    registry = OrgRegistry()
    existing = next((o for o in registry.list() if o.slug == slug), None)
    if existing and "production" in (existing.environment, environment) and (
        existing.environment != environment
    ):  # fmt: skip
        return refuse(
            f"'{slug}' is already the name of a {existing.environment} org. Keep the live org and "
            "the sandbox apart: use another --slug.",
            show_edition=False,
        )
    if environment == "production":
        problem = _confirm_production(org_info, granted, grant)
        if problem:
            return refuse(problem, show_edition=False)

    profile = OrgProfile(
        slug=slug,
        name=args.name,
        environment=environment,
        dc=grant.dc.key,
        accounts_server=grant.callback.accounts_server,
        api_domain=tok.api_domain,
        scopes=granted,
        zoho_org_id=str(org_info.get("id")) if org_info.get("id") else None,
        edition=edition,
    )
    if existing and existing.write_scopes:
        same = ("zoho_org_id", "environment", "dc", "api_domain")
        if any(getattr(existing, f) != getattr(profile, f) for f in same):
            return refuse(
                f"'{slug}' already has write access to a different org. Use another --slug, or "
                f"first run: copilot orgs remove {slug} --revoke.",
                show_edition=False,
            )
        profile.write_scopes = existing.write_scopes  # a read-only reconnect keeps write access
    secrets.save_read_token(slug, tok.refresh_token)
    registry.upsert(profile)
    print(
        f"Connected '{args.name}' as '{slug}' ({environment}, DC {profile.dc}, {tok.api_domain}), read-only token."
    )
    return profile


def _confirm_production(org_info: dict, granted: list[str], grant: _Grant) -> str | None:
    """Show which live org this is and what the token may do. Returns why to refuse, or None."""
    if grant.tok.scope:
        evidence = "Zoho reports exactly these permissions:"
    else:
        # Zoho's documented token response has no scope field. So ask for something that needs
        # record access and must be refused. Record 1 does not exist, so no data can come back.
        try:
            grant.reader.get("/Leads/1", use_cache=False)
            return "this token can read customer records, although that was not asked for."
        except ZohoAPIError as exc:
            result = (
                "record access was refused, as it should be"
                if exc.code == "OAUTH_SCOPE_MISMATCH"
                else f"that record access is blocked could not be confirmed ({exc.code})"
            )
        evidence = (
            f"Zoho did not say which permissions it granted. Checked with a request: {result}.\n"
            "Permissions that were asked for:"
        )
    org_id = str(org_info.get("id") or "")
    listed = "\n".join(f"  - {s}" for s in granted)
    prompt = (
        f"\nPRODUCTION org: {org_info.get('company_name', '?')} (id {org_id})\n{evidence}\n{listed}\n"
        "They cover the org's setup and its user list (names are hidden from the AI), not customer "
        "records. Nothing can be changed with them. Connect only with the client's permission.\n"
        "Type the org id to connect it read-only: "
    )
    return None if org_id and _typed(org_id)(prompt) else "org id not confirmed."


def _connect_write(args, profile: OrgProfile, http, creds, scopes, key: keys.UnlockedKey) -> int:
    """Second consent: a separate token, stored encrypted, that only this CLI can unlock."""
    from copilot.orgs.write_access import save_write_token

    print("\nSecond consent: write access.")
    grant = _consent(http, creds, scopes, args.port)
    if grant is None:
        return 1
    org_id = str(metadata.get_org(grant.reader).get("id") or "") or None
    if (grant.tok.api_domain, grant.callback.accounts_server, org_id) != (
        profile.api_domain, profile.accounts_server, profile.zoho_org_id,
    ):  # fmt: skip
        grant.revoke()
        print(
            "Refusing write access: the second consent was given for a different org or "
            "environment. That token was revoked; the org stays connected read-only.",
            file=sys.stderr,
        )
        return 2
    extra = sorted(set(grant.scopes(scopes)) - set(scopes))
    if extra:
        grant.revoke()
        print(
            f"Refusing write access: Zoho granted more than was asked for ({', '.join(extra)}). "
            "That token was revoked; the org stays connected read-only.",
            file=sys.stderr,
        )
        return 2
    profile.write_scopes = grant.scopes(scopes)
    save_write_token(profile, grant.tok.refresh_token, key)
    OrgRegistry().upsert(profile)
    print(f"Write access for '{profile.slug}' stored, encrypted with your key.")
    return 0


def cmd_connect_app(args: argparse.Namespace) -> int:
    """Any Zoho app with a profile. Read-only, except Books organizations marked as test orgs."""
    from copilot.apps import connection as ap
    from copilot.apps import profiles
    from copilot.apps.write import save_write_token

    title, scopes = profiles.title(args.app), ap.scopes_for(args.app)

    if args.stage and args.app != "creator":
        raise ValueError("--stage is for Creator only")
    if args.allow_writes and (args.app != "books" or not args.test):
        print("refused: write access is only for Zoho Books, and only with --test (an organization "
              "with fake data only). The other apps have no API for building", file=sys.stderr)  # fmt: skip
        return 2
    key = None
    if args.allow_writes:
        _require_human()
        key = _Unlock("Write access will be stored encrypted with your key.")()
    console.require()  # the account has to be confirmed below
    slug, creds = slugify(args.slug or args.name), secrets.load_client()
    registry = ap.AppRegistry()
    existing = next((c for c in registry.list() if c.slug == slug), None)
    with httpx.Client(timeout=30.0) as http:
        grant = _consent(http, creds, scopes, args.port)
        if grant is None:
            return 1

        def refuse(message: str, g=grant) -> int:
            g.revoke()
            print(f"Refusing: {message} Nothing was saved.", file=sys.stderr)
            return 2

        if extra := sorted(set(grant.scopes(scopes)) - set(scopes)):
            return refuse(f"Zoho granted more than was asked for ({', '.join(extra)}).")
        base = ap.base_url(args.app, grant.callback.accounts_server, grant.tok.api_domain)
        client = ap.AppClient(
            args.app, base, _StaticToken(grant.tok.access_token), http, stage=args.stage
        )
        try:
            found = ap.accounts(client)
        except (ZohoAPIError, httpx.HTTPError, LookupError, ValueError) as exc:
            return refuse(f"the account could not be read ({exc}).")
        if not found:
            return refuse(f"this account has no {title} data you can access.")
        what = "workspace" if args.app == "creator" else "organization id"
        if list(found) == [args.app]:  # this app's API names no organization
            what = f"word {args.app}"
        reported = "Zoho reports exactly these permissions" if grant.tok.scope else "Permissions that were asked for (Zoho did not say which it granted)"  # fmt: skip
        listed = "\n".join(f"  {k}: {v}" for k, v in found.items())
        test = ("\nYou say this is a TEST organization with fake data only. The tool may then write to it "
                "after your approval.") if args.test else ""  # fmt: skip
        account = console.read_line(
            f"\n{title}.\n{reported}:\n"
            + "\n".join(f"  - {s}" for s in scopes)
            + f"\nOnly setup is read, no records. Connect only with the owner's permission.{test}\n\n{listed}\n"
            f"Type the {what} to connect: "
        ).strip()
        if account not in found:
            return refuse(f"{what} not confirmed.")
        if existing and (existing.app, existing.account) != (args.app, account):
            return refuse(
                f"'{slug}' is already the name of another connection. Use another --slug."
            )
        conn = ap.AppConnection(
            slug=slug, app=args.app, name=args.name, dc=grant.dc.key, account=account, stage=args.stage,
            accounts_server=grant.callback.accounts_server, api_domain=base, scopes=grant.scopes(scopes),
            environment="test" if args.test else "production",
        )  # fmt: skip
        if existing and existing.write_scopes and existing.environment == conn.environment:
            conn.write_scopes = existing.write_scopes  # a read-only reconnect keeps write access
        secrets.save_app_token(slug, grant.tok.refresh_token)
        registry.upsert(conn)
        print(f"Connected {title} as '{slug}' ({conn.environment}), read-only token.")
        if key is not None:
            print("\nSecond consent: write access (custom fields and functions).")
            write_scopes = ap.WRITE_SCOPES["books"]
            second = _consent(http, creds, write_scopes, args.port)
            if second is None:
                return 1
            if extra := sorted(set(second.scopes(write_scopes)) - set(write_scopes)):
                return refuse(f"Zoho granted more than was asked for ({', '.join(extra)}). The org stays read-only.", second)  # fmt: skip
            check = ap.AppClient(
                "books", second.tok.api_domain, _StaticToken(second.tok.access_token), http
            )
            try:
                same = account in ap.accounts(check) and second.tok.api_domain == conn.api_domain
            except (ZohoAPIError, httpx.HTTPError, LookupError):
                same = False
            if not same:
                return refuse(
                    "the second consent was for a different account. It stays read-only.", second
                )
            conn.write_scopes = second.scopes(write_scopes)
            save_write_token(conn, second.tok.refresh_token, key)
            registry.upsert(conn)
            print("Write access stored, encrypted with your key.")
    print(f"Link it to a project: copilot project link <project> --app {slug}")
    return 0


def cmd_profile_list(args: argparse.Namespace) -> int:
    from copilot.apps import profiles

    own = profiles.built_in()
    for app, p in sorted(profiles.all_profiles().items()):
        where = "built in" if app in own else "added by you"
        builds = "API, browser" if app == "books" else "browser"
        print(f"{app:12} {p.title:18} {where:13} builds through: {builds}")
        for note in p.unverified:
            print(f"{'':12} unverified: {note}")
    for name, why in profiles.broken_files().items():
        print(f"ignored, not valid: {name}: {why}", file=sys.stderr)
    return 0


def cmd_profile_template(args: argparse.Namespace) -> int:
    from copilot.apps import profiles

    _utf8_output()
    print(profiles.template())
    return 0


def cmd_profile_add(args: argparse.Namespace) -> int:
    """A profile decides where a read-only token is sent, so a person looks at it first."""
    from copilot.apps import profiles

    text = Path(args.file).read_text("utf-8-sig")
    p = profiles.parse(text)
    console.require()
    host = "Zoho's shared API host" if p.host == "api" else f"{p.host}.zoho.<data centre>"
    asked = "\n".join(f"  - {s}" for s in p.scopes)
    paths = "\n".join(f"  GET {x}" for x in p.paths())
    if not _typed(p.app)(f"\n{p.title}, on {host}\nPermissions it will ask for:\n{asked}\nIt can read only:\n{paths}\n"
                         f"Type {p.app} to add it: "):  # fmt: skip
        print("Not added.", file=sys.stderr)
        return 2
    profiles.add(text)
    print(f"Added. Connect it with: copilot connect-app {p.app} --name ...")
    return 0


def cmd_apps_list(args: argparse.Namespace) -> int:
    from copilot.apps.connection import AppRegistry

    rows = AppRegistry().list()
    if not rows:
        print("No other app connected. Run: copilot connect-app books --name 'Client Books'")
    for c in rows:
        print(f"{c.slug:24} {c.app:8} {c.account:20} {c.stage or 'production':12} {c.name}")
    return 0


def cmd_apps_remove(args: argparse.Namespace) -> int:
    from copilot.apps.connection import AppRegistry

    c = AppRegistry().get(args.slug)
    if args.revoke:
        creds = secrets.load_client()
        with httpx.Client(timeout=30.0) as http:
            oauth.revoke_refresh_token(http, c.accounts_server, creds.client_id, creds.secret_for(c.dc),
                                       secrets.load_app_token(c.slug))  # fmt: skip
        print("Token revoked at Zoho.")
    secrets.delete_app_token(c.slug)
    AppRegistry().remove(c.slug)
    print(f"Removed {c.slug} from this machine.")
    return 0


def cmd_links(args: argparse.Namespace) -> int:
    from copilot.apps.service import link_report, render
    from copilot.impact.service import org_for
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    _, reader = open_read_client(org_for(p))
    report = link_report(p, reader)
    md = render(report)
    out = p.path / "apps" / "links.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(md, encoding="utf-8")
    _utf8_output()
    print(md)
    print(f"Saved: {out}")
    return 3 if report.problems or any(s.status != "checked" for s in report.sources) else 0


def cmd_orgs_list(args: argparse.Namespace) -> int:
    orgs = OrgRegistry().list()
    if not orgs:
        print("No orgs connected. Run: copilot connect --name 'My Dev Org' --env developer")
    for o in orgs:
        print(f"{o.slug:24} {o.environment:11} {o.dc:3} {o.name}")
    return 0


def cmd_orgs_remove(args: argparse.Namespace) -> int:
    from copilot.orgs.write_access import load_write_token

    registry = OrgRegistry()
    org = registry.get(args.slug)
    if args.revoke:
        tokens = []
        if secrets.load_sealed_write_token(org.slug):
            _require_human()
            key = _Unlock(f"Revoking the write access of '{org.slug}'.")()
            tokens.append(load_write_token(org, key))
        tokens.append(secrets.load_legacy_token(org.slug) or secrets.load_read_token(org.slug))
        creds = secrets.load_client()
        with httpx.Client(timeout=30.0) as http:
            for token in tokens:
                oauth.revoke_refresh_token(
                    http, org.accounts_server, creds.client_id, creds.secret_for(org.dc), token
                )
        print(f"{len(tokens)} refresh token(s) revoked at Zoho.")
    secrets.delete_org_tokens(org.slug)
    registry.remove(org.slug)
    print(f"Removed {org.slug} from this machine.")
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    org, c = open_read_client(args.slug)
    modules = [m for m in metadata.list_modules(c) if m.get("api_supported")]
    snap = {
        "org": org.model_dump(mode="json", include={"slug", "name", "environment", "dc"}),
        "modules": modules,
        "fields": {m["api_name"]: metadata.get_fields(c, m["api_name"]) for m in modules},
        "workflow_rules": metadata.list_workflow_rules(c),
        "functions": metadata.list_functions(c),
    }
    out = Path(args.out) / f"{org.slug}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snap, indent=2), encoding="utf-8")
    print(
        f"Wrote {out} ({c.calls_made} API calls, credits remaining: {c.credits_remaining or 'n/a'})"
    )
    return 0


def cmd_workspace_set(args: argparse.Namespace) -> int:
    from copilot.projects.workspace import set_workspace_root

    print(f"Projects folder: {set_workspace_root(Path(args.path))}")
    return 0


def _known_apps(slugs: list[str] | None) -> None:
    from copilot.apps.service import require_known

    require_known(slugs or [])


def cmd_project_new(args: argparse.Namespace) -> int:
    from copilot.projects.workspace import check_org_roles, create_project, link_orgs

    check_org_roles(args.org, args.production_org)
    _known_apps(args.app)
    p = create_project(args.client, args.project, args.org, args.production_org)
    if args.app:
        link_orgs(p, None, None, args.app)
    print(f"Created {p.slug} at {p.path}")
    print(f"Put everything the client sent into {p.requirements_dir}")
    return 0


def cmd_project_link(args: argparse.Namespace) -> int:
    from copilot.projects.workspace import link_orgs, open_project

    if not args.org and not args.production_org and not args.app:
        raise ValueError(
            "say what to link: --org <sandbox>, --production-org <live org>, --app <creator or books>"
        )
    _known_apps(args.app)
    p = open_project(args.project)
    before = p.info.org
    link_orgs(p, args.org, args.production_org, args.app)
    print(f"{p.slug}: org={p.info.org or '-'} production={p.info.production_org or '-'} "
          f"apps={', '.join(p.info.apps) or '-'}")  # fmt: skip
    if before and before != p.info.org:
        print(
            "Plans approved for the previous org no longer count. Save and approve a new version."
        )
    return 0


def cmd_project_list(args: argparse.Namespace) -> int:
    from copilot.projects.workspace import list_projects

    projects = list_projects()
    if not projects:
        print("No projects. Run: copilot project new 'Client' 'Project' --org <slug>")
    for p in projects:
        print(f"{p.slug:40} org={p.info.org or '-'} production={p.info.production_org or '-'}")
    return 0


def cmd_project_ingest(args: argparse.Namespace) -> int:
    from copilot.privacy.untrusted import suspicious
    from copilot.projects.requirements import read_files
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    files = read_files(p.requirements_dir)
    units = [u for f in files for u in f.units]
    for u in units:
        where = f" p{u.page}" if u.page else ""
        print(f"{u.id:28}{where} {u.text[:100]}")
    if not files:
        print(f"No files yet. Put what the client sent into {p.requirements_dir}")
        return 0
    unread = [u for u in units if u.unread]
    print(
        f"\n{len(units) - len(unread)} requirement units from {len(files)} files, {len(unread)} not read"
    )
    for f in files:
        read = sum(not u.unread for u in f.units)
        print(f"  {f.path}: {f'its content is in {f.typed_in}' if f.typed_in else f'{read} units'}")
        for u in f.units:
            if u.unread:
                print(f"    {u.text.strip('[]')}")
        if f.left_out:
            words = ", ".join(repr(" ".join(x.split())[:40]) for x in f.left_out[:8])
            more = f" and {len(f.left_out) - 8} more" if len(f.left_out) > 8 else ""
            print(f"    left out (greetings, signatures, single words): {words}{more}")
    flagged = [(u.id, hit) for u in units if (hit := suspicious(u.text))]
    if flagged:
        print("\nLook at these: they read like instructions to an AI, not like requirements:")
        for unit_id, hit in flagged:
            print(f"  {unit_id}: {hit!r}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Only reads the project's files: no call to Zoho."""
    from copilot.projects.status import render_status, status
    from copilot.projects.workspace import list_projects, open_project

    _utf8_output()
    if args.project:
        print(render_status(status(open_project(args.project))))
        return 0
    projects = list_projects()
    if not projects:
        print("No projects yet. Run: copilot project new 'Client' 'Project' --org <slug>")
    for p in projects:
        s = status(p)
        plan = "no plan" if s.plan is None else f"plan v{s.plan}" + ("" if s.approved == s.plan else ", not approved")  # fmt: skip
        done = f", {sum(i.state == 'done' for i in s.items)} of {len(s.items)} done" if s.approved else ""  # fmt: skip
        print(f"{p.slug:36} {plan}{done}\n    next: {s.next[0].command or s.next[0].what}")
    return 0


def cmd_plan_show(args: argparse.Namespace) -> int:
    from copilot.planner.store import NotApprovedError, load_plan, require_approved_plan
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    plan = load_plan(p, args.version)
    approved, reason = None, ""
    try:
        approved = require_approved_plan(p).plan.version
    except NotApprovedError as exc:
        reason = str(exc)
    path = p.plans_dir / f"plan.v{plan.version}.md"
    state = "APPROVED" if approved == plan.version else "not approved"
    print(f"{p.slug} plan v{plan.version} ({state}). Read it: {path}")
    if reason:
        print(f"  {reason}")
    print(f"items={len(plan.items)} questions={len(plan.questions)} tickets={len(plan.tickets)}")
    for i in plan.issues:
        print(f"  {i.level}: {i.ref or ''} {i.message}")
    return 0


def cmd_plan_render(args: argparse.Namespace) -> int:
    from copilot.planner.store import load_plan, render_plan
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    path = render_plan(p, load_plan(p, args.version).version)
    print(f"Rebuilt {path} from the plan's JSON. Read it again before approving.")
    return 0


def cmd_plan_approve(args: argparse.Namespace) -> int:
    from copilot.planner.render import short_hash
    from copilot.planner.store import approve, load_plan, prepare_approval
    from copilot.projects.workspace import open_project

    _require_human()
    p = open_project(args.project)
    plan = load_plan(p, args.version)
    prepared = prepare_approval(p, plan.version, note=args.note)
    what = f"{p.slug} plan v{plan.version}, plan hash {short_hash(prepared.sha256)}"
    print(f"Read it first: {p.plans_dir / f'plan.v{plan.version}.md'}")
    if not _typed(p.slug)(
        f"About to approve {what} ({len(plan.items)} items). The same hash must be at the top of "
        f"the plan you read.\nType the project slug ({p.slug}) to approve: "
    ):
        print("Not approved.", file=sys.stderr)
        return 2
    a = approve(p, prepared, _Unlock(f"Signing the approval of {what}.")())
    print(f"Approved v{a.version} by {a.approver} at {a.approved_at:%Y-%m-%d %H:%M} UTC (signed)")
    return 0


def cmd_plan_diff(args: argparse.Namespace) -> int:
    from copilot.planner.export import change_request
    from copilot.planner.store import last_signed_version, load_plan
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    new = load_plan(p, args.new)
    old_v = args.old or last_signed_version(p) or new.based_on_version
    if not old_v:
        print("Nothing to compare against (no approved or earlier version).", file=sys.stderr)
        return 1
    return _written(lambda: change_request(p, load_plan(p, old_v), new, args.lang), show=True)


def _written(write, show: bool = False) -> int:
    """Write documents, and say which files there are."""
    from copilot.planner.export import NotTranslatedError
    from copilot.planner.word import WordFileOpenError

    try:
        done = write()
    except (NotTranslatedError, WordFileOpenError) as exc:
        print(exc, file=sys.stderr)
        return 1
    if show:
        print(done.text)
    for line in (*(f"Wrote {f}" for f in done.files), *done.notes):
        print(line)
    return 0


def cmd_plan_export(args: argparse.Namespace) -> int:
    from copilot.planner.export import export
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    return _written(lambda: export(p, args.what, args.version, args.lang))


def cmd_deluge_check(args: argparse.Namespace) -> int:
    from copilot.deluge import handoff
    from copilot.deluge.checks import check_function as check_deluge
    from copilot.planner.service import org_metadata
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    plan = handoff.plan_for_functions(p)
    fn = handoff.find_function(plan, args.name)
    reader = open_read_client(p.info.org)[1] if p.info.org else None
    catalog = handoff.field_catalog(plan, org_metadata(reader))
    issues = check_deluge(handoff.load_function_code(p, args.name), fn, catalog)
    for i in issues:
        print(f"{i.level:8} {i.ref}: {i.message}")
    errors = sum(i.level == "error" for i in issues)
    print(f"{errors} error(s), {len(issues) - errors} warning(s)")
    return 1 if errors else 0


def cmd_deluge_push(args: argparse.Namespace) -> int:
    from copilot.deluge.push import PushRefusedError, push_function
    from copilot.projects.workspace import open_project

    _require_human()
    unlock = _Unlock(f"Pushing function '{args.name}' to Zoho.")
    try:
        out = push_function(open_project(args.project), args.name, _typed(args.name), unlock)
    except PushRefusedError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if not out["pushed"]:
        print(f"Not pushed: {out.get('reason') or out.get('code')}: {out.get('message') or ''}")
        if out.get("details"):
            print(json.dumps(out["details"], indent=2))
        if out.get("fallback"):
            print(out["fallback"])
        return 1
    print(f"{out['action'].title()}d '{args.name}' in {out['org']} (plan v{out['plan_version']}).")
    print("Not attached to any workflow: attach it after approval, using the handoff checklist.")
    return 0


def cmd_impact(args: argparse.Namespace) -> int:
    """Read-only. Without options it repeats the last analysis against the org as it is now."""
    from copilot.impact import service
    from copilot.impact.render import render_impact_md
    from copilot.impact.schema import ChangeIntent, Unresolved
    from copilot.orgs.session import open_read_client
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    given = {k: getattr(args, k) for k in ("kind", "app", "creator_app", "module", "field", "value", "workflow",
                                           "report", "new_name", "new_type", "sources") if getattr(args, k)}  # fmt: skip
    if given:
        intents = [ChangeIntent.model_validate(given)]
    else:
        intents = [r.intent for r in service.latest_reports(p)]
        if not intents:
            raise ValueError("no analysis to repeat yet. Say what should change, for example: "
                             f"copilot impact {p.slug} --kind remove_picklist_value --module Deals "
                             "--field Stage --value Negotiation --sources <unit id>")  # fmt: skip
    _utf8_output()
    org = reader = None
    if any(not (i.creator_app or i.app) for i in intents):
        org, reader = open_read_client(service.org_for(p))
    code = 0
    for intent in intents:
        result = service.run(p, intent, org, reader)
        if isinstance(result, Unresolved):
            print(f"{result.why}. Candidates:", file=sys.stderr)
            for c in result.candidates:
                print("  " + ", ".join(f"{k}: {v}" for k, v in c.items()), file=sys.stderr)
            print(f"Question for the client: {result.question_for_client}", file=sys.stderr)
            code = 1
            continue
        print(render_impact_md(result))
        print(f"Saved: {service.impact_dir(p) / f'impact.v{result.version}.md'}")
    return code


def _utf8_output() -> None:
    import contextlib

    with contextlib.suppress(AttributeError, ValueError):  # names can be in any script
        sys.stdout.reconfigure(errors="replace")


def cmd_check_org(args: argparse.Namespace) -> int:
    from copilot.orgs.check import run
    from copilot.orgs.session import open_read_client

    org, reader = open_read_client(args.slug)
    _utf8_output()
    print(
        f"Checking a {org.environment} org, read-only. No names or values from the org are shown.\n"
    )
    results = run(reader)
    for r in results:
        print(f"[{r.state}] {r.what}\n      {r.detail}")
    print(f"\n{reader.calls_made} API calls")
    return 0 if all(r.state in ("ok", "nothing to check") for r in results) else 3


def cmd_build(args: argparse.Namespace) -> int:
    from copilot.browser import session
    from copilot.projects.workspace import open_project

    p = open_project(args.project)
    if args.build_cmd == "stop":
        print("Session ended." if session.stop(p, args.app) else "There was no session.")
        return 0
    if args.build_cmd == "status":
        s, _ = session.current(p, args.app)
        done = [
            x
            for x in session.log(p)
            if x["app"] == args.app and x["plan_version"] == s.plan_version
        ]
        print(f"{s.place}: {len(s.items)} item(s), until {s.expires_at.astimezone():%H:%M}")
        for x in done:
            print(f"  {x['item_id']} {x['status']}: {x['seen']}")
        return 0
    _require_human()
    prepared = session.prepare(p, args.app)
    text = (
        f"\nAn AI agent will build {len(prepared.items)} item(s) of the approved plan v{prepared.plan_version} "
        f"({', '.join(prepared.items)}) in your browser, with your login.\nPlace: {prepared.place}\n"
        f"For {session.HOURS} hours, or until: copilot build stop {p.slug} --app {args.app}\n"
        "It is told not to publish, delete, or touch records, but your login would allow it. Watch it, "
        "and use a browser that is signed in to nothing else.\n"
        f"Type {p.slug} to start: "
    )  # fmt: skip
    if not _typed(p.slug)(text):
        print("Not started.", file=sys.stderr)
        return 2
    s = session.start(p, prepared, _Unlock("Signing the build session.")())
    print(f"Started, until {s.expires_at.astimezone():%H:%M}. In Claude, use the build_in_browser prompt "
          f"with project {p.slug} and app {args.app}.")  # fmt: skip
    return 0


def cmd_scope(args: argparse.Namespace) -> int:
    """From the saved scope and the documents only. No org is read."""
    from copilot.planner import scope
    from copilot.planner.export import Exported, write_word
    from copilot.projects.requirements import load_units
    from copilot.projects.workspace import open_project

    if args.rate is not None and args.rate <= 0:
        raise ValueError("--rate must be more than 0")
    p = open_project(args.project)
    s = scope.load(p)
    _utf8_output()
    md = scope.render_scope(s, load_units(p.requirements_dir), args.rate, args.currency)

    def write() -> Exported:
        out = Exported()
        write_word(p, f"scope-v{s.version}", md, f"{p.slug}, scope v{s.version}", out)
        return out

    return _written(write, show=True)


def cmd_verify(args: argparse.Namespace) -> int:
    from copilot.orgs.session import open_read_client
    from copilot.projects.workspace import open_project
    from copilot.verify import service
    from copilot.verify.render import render_verify_md

    p = open_project(args.project)
    org = service.org_for(p, args.live)
    if args.confirm:
        _require_human()
        prepared = service.prepare_confirmation(p, args.confirm, org.slug, args.note or "")
        what = f"{args.confirm} is done in {shown(org.slug)}: {prepared.note}"
        if not _typed(args.confirm)(f"You confirm that {what}\nType {args.confirm} to confirm: "):
            print("Not confirmed.", file=sys.stderr)
            return 2
        service.confirm(p, prepared, _Unlock(f"Signing: {what}")())
        print(f"{args.confirm} confirmed (signed). Run copilot verify {p.slug} for a new report.")
        return 0
    reader = None if org.slug in (NO_CRM, NO_CRM_LIVE) else open_read_client(org.slug)[1]
    report, baseline = service.verify(p, org, reader)
    _utf8_output()
    print(render_verify_md(report))
    print(f"Saved: {p.path / 'verify' / f'verify.v{report.version}.md'}")
    if baseline is not None:
        print("This is now the state `copilot drift` compares with." if baseline else
              "Some areas failed to load, so `copilot drift` keeps comparing with the earlier state.")  # fmt: skip
    return 0 if report.ok else 3


def cmd_drift(args: argparse.Namespace) -> int:
    from copilot.orgs.session import open_read_client
    from copilot.projects.workspace import open_project
    from copilot.verify.drift import drift, render_drift_md
    from copilot.verify.service import org_for

    p = open_project(args.project)
    org = org_for(p, args.live)
    if org.slug in (NO_CRM, NO_CRM_LIVE):
        raise LookupError("drift compares the setup of a CRM org, and this project has none. For other apps "
                          f"run copilot verify {p.slug} again: it compares every item of the plan")  # fmt: skip
    _, reader = open_read_client(org.slug)
    report = drift(p, org, reader)
    md = render_drift_md(report)
    (p.path / "verify" / f"drift.{org.slug}.md").write_text(md, encoding="utf-8")
    _utf8_output()
    print(md)
    return 3 if report.changes or report.not_compared else 0


def cmd_changes_preview(args: argparse.Namespace) -> int:
    from copilot.changes.apply import ApplyRefusedError, preview
    from copilot.changes.build import render_preview
    from copilot.projects.workspace import open_project

    try:
        cs = preview(open_project(args.project))
    except ApplyRefusedError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(render_preview(cs))
    return 1 if cs.errors else 0


def cmd_changes_list(args: argparse.Namespace) -> int:
    from copilot.changes.apply import list_changesets
    from copilot.projects.workspace import open_project

    for cs in list_changesets(open_project(args.project)):
        done = sum(o.status == "applied" for o in cs.operations)
        print(
            f"{cs.id}  plan v{cs.plan_version}  {cs.status:20} {done}/{len(cs.operations)} applied  org={cs.org}"
        )
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    from copilot.changes.apply import (
        ApplyRefusedError,
        apply,
        changesets_dir,
        describe_rollback,
    )
    from copilot.changes.build import render_preview
    from copilot.projects.workspace import open_project

    _require_human()
    p = open_project(args.project)

    def offer_rollback(cs) -> bool:
        applied = sum(o.status == "applied" for o in cs.operations)
        return _typed("ROLLBACK")(
            f"{render_preview(cs)}\nStopped at a failure after {applied} applied operation(s).\n"
            f"{describe_rollback(cs, hard=False)}\n"
            "Type ROLLBACK to undo them like this, or anything else to keep them: "
        )

    try:
        cs = apply(p, _typed(p.slug), offer_rollback, _Unlock(f"Applying {p.slug} to Zoho."))
    except ApplyRefusedError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if not cs.operations:
        print(
            "Nothing to apply: the org already matches the approved plan (or only handoff items remain)."
        )
        return 0
    if cs.status == "preview":
        print("Not applied.")
        return 1
    print(render_preview(cs))
    print(f"Saved: {changesets_dir(p) / cs.id}")
    return 0 if cs.status == "applied" else 1


def cmd_rollback(args: argparse.Namespace) -> int:
    from copilot.changes.apply import ApplyRefusedError, rollback
    from copilot.changes.build import render_preview
    from copilot.projects.workspace import open_project

    _require_human()

    def confirm(what: str) -> bool:
        if not args.hard:
            return _shown(what)
        return _typed("DELETE")(f"{what}\nType DELETE to go ahead, anything else to cancel: ")

    try:
        cs = rollback(
            open_project(args.project),
            confirm,
            _Unlock("Enter your passphrase to do the rollback listed above."),
            args.changeset,
            hard=args.hard,
        )
    except ApplyRefusedError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(render_preview(cs))
    return 0 if cs.status == "rolled_back" else 1


def _print_run(run) -> None:
    if run.setup_problem:
        print(f"SETUP: {run.setup_problem}")
    for c in run.cases:
        print(f"{'PASS' if c.passed else 'FAIL'}  {c.name}")
        for prob in c.problems:
            print(f"      - {prob}")
    print(
        f"{run.passed} passed, {run.failed} failed ({run.function}, code {run.code_sha}, auth {run.auth})"
    )


def cmd_deluge_test(args: argparse.Namespace) -> int:
    from copilot.deluge.testloop import TestLoopRefusedError, run_tests
    from copilot.projects.workspace import open_project

    _require_human()
    unlock = _Unlock(f"Enter your passphrase to run '{args.name}' in Zoho.")
    try:
        run = run_tests(open_project(args.project), args.name, _confirm_test_run(args.name), unlock)
    except TestLoopRefusedError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    _print_run(run)
    return 0 if run.all_passed else 1


def cmd_deluge_loop(args: argparse.Namespace) -> int:
    from copilot.deluge.push import PushRefusedError, push_function
    from copilot.deluge.testloop import TestLoopRefusedError, fix_loop
    from copilot.projects.workspace import open_project

    _require_human()
    p = open_project(args.project)
    unlock = _Unlock(f"Running '{args.name}' in Zoho, and pushing the fixes you confirm.")

    def confirm_push(diff: str) -> bool:
        return _typed(args.name)(
            f"\nThe agent saved a fix:\n{diff}\n"
            f"Type {args.name} to push this update and re-run the tests: "
        )

    def push(code: str) -> dict:
        # already confirmed above, for exactly this code
        out = push_function(p, args.name, lambda _prompt: True, unlock, expected_code=code)
        print(
            "pushed"
            if out.get("pushed")
            else f"push failed: {out.get('code')}: {out.get('message')}"
        )
        return out

    print(f"Running tests for {args.name}. On failure, ask the agent to fix it (get_test_results + save_deluge); "
          f"this loop waits up to {args.wait} s for the saved fix. Ctrl+C to stop.")  # fmt: skip
    try:
        run = fix_loop(
            p,
            args.name,
            confirm_push,
            push,
            _print_run,
            _confirm_test_run(args.name),
            unlock,
            args.max,
            args.wait,
        )
    except (TestLoopRefusedError, PushRefusedError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0 if run.all_passed else 1


def cmd_deluge_set_url(args: argparse.Namespace) -> int:
    from copilot.deluge.testloop import save_api_key_url
    from copilot.projects.workspace import open_project
    from copilot.zoho.write import require_writable

    _require_human()
    p = open_project(args.project)
    if not p.info.org:
        raise ValueError("project has no linked org")
    org = OrgRegistry().get(p.info.org)
    require_writable(org)
    url = console.read_secret(f"Paste the API-key URL of {args.name} (input hidden): ")
    key = _Unlock("The URL can run this function, so it is stored encrypted with your key.")()
    save_api_key_url(org, args.name, url, key)
    print("Stored in the OS keychain, encrypted.")
    return 0


def cmd_deluge_metrics(args: argparse.Namespace) -> int:
    from copilot.deluge.testloop import function_metrics
    from copilot.projects.workspace import open_project

    print(json.dumps(function_metrics(open_project(args.project)), indent=2))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    from copilot.audit.log import AuditLog

    for e in AuditLog().entries(org=args.org, limit=args.limit):
        print(
            f"{e['ts'][:19]} {e['actor']:10} {e['org']:16} {e['action']:16} {e['target']:24} {e['result']}"
        )
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from copilot.mcp_server.server import run

    run()
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from copilot.demo.run import run_demo

    return run_demo(Path(args.out) if args.out else None)


def cmd_doctor(args: argparse.Namespace) -> int:
    """Check the local setup without touching Zoho."""
    import keyring as _keyring

    from copilot import __version__
    from copilot.orgs.registry import home_dir
    from copilot.projects.workspace import WorkspaceNotConfiguredError, workspace_root

    ok = True

    def line(good: bool, label: str, detail: str, fix: str = "") -> None:
        nonlocal ok
        ok &= good
        print(
            f"{'OK ' if good else '-- '} {label:22} {detail}"
            + (f"\n     fix: {fix}" if not good and fix else "")
        )

    print(f"zoho-implementer-copilot {__version__} (Python {sys.version.split()[0]})")
    line(sys.version_info >= (3, 12), "python", sys.version.split()[0], "install Python 3.12+")
    backend = type(_keyring.get_keyring()).__name__
    line("fail" not in backend.lower() and "null" not in backend.lower(), "keychain", backend,
         "install a keyring backend (Windows/macOS have one built in)")  # fmt: skip
    line(True, "data folder", str(home_dir()))
    try:
        creds = secrets.load_client()
        line(
            True,
            "zoho api client",
            f"configured (secrets for: {', '.join(sorted(creds.secrets)) or 'none'})",
        )
    except secrets.MissingSecretError:
        line(False, "zoho api client", "not configured", "copilot client set --dc us")
    try:
        public = keys.public_key()
        line(public is not None, "approval key", f"fingerprint {keys.fingerprint(public)}" if public else "none",
             "copilot keys init (in your own terminal)")  # fmt: skip
    except keys.KeysError as exc:
        line(False, "approval key", str(exc), "copilot keys init --replace")
    orgs = OrgRegistry().list()
    line(bool(orgs), "connected orgs", ", ".join(f"{o.slug} ({o.environment})" for o in orgs) or "none",
         "copilot connect --name 'My Dev Org' --env developer")  # fmt: skip
    try:
        line(True, "projects folder", str(workspace_root()))
    except WorkspaceNotConfiguredError:
        line(False, "projects folder", "not set", "copilot workspace set C:/path/to/ZohoProjects")
    try:
        from copilot.mcp_server.server import server as _server  # noqa: F401

        line(True, "mcp server", "loads")
    except Exception as exc:  # noqa: BLE001
        line(False, "mcp server", f"failed to load: {exc}")
    print("\nNo Zoho account yet? Try: copilot demo")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    from copilot import __version__

    p = argparse.ArgumentParser(prog="copilot", description="Zoho Implementer Copilot")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="check the local setup (no Zoho calls)").set_defaults(
        func=cmd_doctor
    )
    dm = sub.add_parser("demo", help="run the whole workflow offline against a built-in fake Zoho")
    dm.add_argument("--out", help="folder for the demo's output files (default: a temp folder)")
    dm.set_defaults(func=cmd_demo)

    ks = sub.add_parser("keys", help="your approval key (signs approvals, unlocks write access)")
    ks_sub = ks.add_subparsers(dest="keys_cmd", required=True)
    ki = ks_sub.add_parser("init", help="create the key and choose its passphrase")
    ki.add_argument(
        "--replace", action="store_true", help="start over: cancels approvals and write access"
    )
    ki.set_defaults(func=cmd_keys_init)
    ks_sub.add_parser("status", help="show the public key fingerprint").set_defaults(
        func=cmd_keys_status
    )

    client = sub.add_parser("client", help="manage the Zoho API client credentials")
    client_sub = client.add_subparsers(dest="client_cmd", required=True)
    cs = client_sub.add_parser("set", help="store client id/secret in the OS keychain")
    cs.add_argument("--dc", nargs="+", default=["us"], choices=sorted(DATA_CENTRES))
    cs.set_defaults(func=cmd_client_set)

    c = sub.add_parser("connect", help="connect a Zoho org via OAuth")
    c.add_argument("--name", required=True, help="display name, e.g. 'My Dev Org'")
    c.add_argument("--slug", help="short id (default: derived from name)")
    c.add_argument("--env", required=True, choices=["developer", "sandbox", "test", "production"])
    c.add_argument("--port", type=int, default=oauth.DEFAULT_PORT)
    c.add_argument(
        "--read-only",
        action="store_true",
        help="required for --env production: read the org's setup, never records, never write",
    )
    c.add_argument(
        "--allow-writes",
        action="store_true",
        help="add write access as a second, encrypted token (developer/sandbox/test only)",
    )
    c.add_argument(
        "--allow-test-records",
        action="store_true",
        help="record access for the test loop (needs --test-modules)",
    )
    c.add_argument(
        "--test-modules", help="comma-separated modules the test loop may create fake records in"
    )
    c.add_argument(
        "--no-execute-scope",
        action="store_true",
        help="don't request the (undocumented) function execute scope",
    )
    c.set_defaults(func=cmd_connect)

    orgs = sub.add_parser("orgs", help="list or remove connected orgs")
    orgs_sub = orgs.add_subparsers(dest="orgs_cmd", required=True)
    orgs_sub.add_parser("list").set_defaults(func=cmd_orgs_list)
    rm = orgs_sub.add_parser("remove")
    rm.add_argument("slug")
    rm.add_argument("--revoke", action="store_true", help="also revoke the token at Zoho")
    rm.set_defaults(func=cmd_orgs_remove)

    s = sub.add_parser("snapshot", help="dump org metadata to JSON (no records)")
    s.add_argument("slug")
    s.add_argument("--out", default="snapshots")
    s.set_defaults(func=cmd_snapshot)

    ws = sub.add_parser("workspace", help="where client projects live")
    ws_sub = ws.add_subparsers(dest="ws_cmd", required=True)
    wss = ws_sub.add_parser("set")
    wss.add_argument("path")
    wss.set_defaults(func=cmd_workspace_set)

    pr = sub.add_parser("project", help="client projects")
    pr_sub = pr.add_subparsers(dest="project_cmd", required=True)
    pn = pr_sub.add_parser("new")
    pn.add_argument("client")
    pn.add_argument("project")
    pl_new = pr_sub.add_parser("link", help="set the project's sandbox and/or production org")
    pl_new.add_argument("project")
    pl_new.set_defaults(func=cmd_project_link)
    for cmd in (pn, pl_new):
        cmd.add_argument("--org", help="sandbox/test org: plans are checked and applied here")
        cmd.add_argument("--production-org", help="the client's live org: read-only")
        cmd.add_argument("--app", action="append", help="connected Creator or Books (repeatable)")
    pn.set_defaults(func=cmd_project_new)
    pr_sub.add_parser("list").set_defaults(func=cmd_project_list)
    pi = pr_sub.add_parser("ingest", help="extract requirement units from the files")
    pi.add_argument("project")
    pi.set_defaults(func=cmd_project_ingest)

    st = sub.add_parser("status", help="where a project stands and what to do next")
    st.add_argument("project", nargs="?", help="without it: all projects")
    st.set_defaults(func=cmd_status)

    pl = sub.add_parser("plan", help="review, approve, diff and export plans")
    pl_sub = pl.add_subparsers(dest="plan_cmd", required=True)
    ps = pl_sub.add_parser("show")
    ps.add_argument("project")
    ps.add_argument("--version", type=int)
    ps.set_defaults(func=cmd_plan_show)
    pa = pl_sub.add_parser("approve", help="human approval (signed with your passphrase)")
    pa.add_argument("project")
    pa.add_argument("--version", type=int)
    pa.add_argument("--note")
    pa.set_defaults(func=cmd_plan_approve)
    pre = pl_sub.add_parser("render", help="rebuild plan.vN.md from plan.vN.json")
    pre.add_argument("project")
    pre.add_argument("--version", type=int)
    pre.set_defaults(func=cmd_plan_render)
    pd = pl_sub.add_parser("diff", help="change request between versions")
    pd.add_argument("project")
    pd.add_argument("--old", type=int, help="default: latest approved version")
    pd.add_argument("--new", type=int, help="default: latest version")
    pd.add_argument("--lang", choices=["ar", "en"], help="default: the language of the plan")
    pd.set_defaults(func=cmd_plan_diff)
    pe = pl_sub.add_parser("export", help="Word files: for the client, and click lists for you")
    pe.add_argument("project")
    pe.add_argument(
        "what",
        nargs="+",
        choices=["signoff", "uat", "steps", "live"],
        help="signoff: the scope to sign. uat: the client's test script. steps: what you do by hand "
        "in Zoho. live: all of it, for a live org without a sandbox to deploy from",
    )
    pe.add_argument("--version", type=int)
    pe.add_argument("--lang", choices=["ar", "en"], help="default: the language of the plan")
    pe.set_defaults(func=cmd_plan_export)

    ch = sub.add_parser("changes", help="preview or list change sets")
    ch_sub = ch.add_subparsers(dest="changes_cmd", required=True)
    cp = ch_sub.add_parser(
        "preview", help="what applying the approved plan would change (read-only)"
    )
    cp.add_argument("project")
    cp.set_defaults(func=cmd_changes_preview)
    cl = ch_sub.add_parser("list")
    cl.add_argument("project")
    cl.set_defaults(func=cmd_changes_list)

    ap = sub.add_parser(
        "apply", help="apply the approved plan to the dev/sandbox org (typed confirm)"
    )
    ap.add_argument("project")
    ap.set_defaults(func=cmd_apply)

    rb = sub.add_parser("rollback", help="undo a change set (soft by default)")
    rb.add_argument("project")
    rb.add_argument("--changeset", help="default: the latest one")
    rb.add_argument(
        "--hard", action="store_true", help="DELETE created fields/workflows (typed DELETE)"
    )
    rb.set_defaults(func=cmd_rollback)

    dl = sub.add_parser("deluge", help="check and push Deluge functions")
    dl_sub = dl.add_subparsers(dest="deluge_cmd", required=True)
    dc = dl_sub.add_parser("check", help="run static checks on a saved function")
    dc.add_argument("project")
    dc.add_argument("name")
    dc.set_defaults(func=cmd_deluge_check)
    dp = dl_sub.add_parser("push", help="save a function in the dev/sandbox org (typed confirm)")
    dp.add_argument("project")
    dp.add_argument("name")
    dp.set_defaults(func=cmd_deluge_push)
    dt = dl_sub.add_parser("test", help="run a function's test cases in the dev/sandbox/test org")
    dt.add_argument("project")
    dt.add_argument("name")
    dt.set_defaults(func=cmd_deluge_test)
    dlp = dl_sub.add_parser("loop", help="test -> agent fixes -> you confirm push -> re-test")
    dlp.add_argument("project")
    dlp.add_argument("name")
    dlp.add_argument("--max", type=int, default=5, help="max test runs")
    dlp.add_argument("--wait", type=float, default=600, help="seconds to wait for a fix")
    dlp.set_defaults(func=cmd_deluge_loop)
    du = dl_sub.add_parser(
        "set-url", help="store a function's API-key URL (fallback if OAuth execute is refused)"
    )
    du.add_argument("project")
    du.add_argument("name")
    du.set_defaults(func=cmd_deluge_set_url)
    dm = dl_sub.add_parser("metrics", help="test runs per function and first-placement pass rate")
    dm.add_argument("project")
    dm.set_defaults(func=cmd_deluge_metrics)

    pf = sub.add_parser("app-profile", help="which Zoho apps can be used, and adding another one")
    pf_sub = pf.add_subparsers(dest="profile_cmd", required=True)
    pf_sub.add_parser("list").set_defaults(func=cmd_profile_list)
    pf_sub.add_parser("template", help="a profile to start from").set_defaults(
        func=cmd_profile_template
    )
    pa = pf_sub.add_parser("add", help="check and add a profile for another app")
    pa.add_argument("file")
    pa.set_defaults(func=cmd_profile_add)
    ca = sub.add_parser("connect-app", help="connect another Zoho app, read-only")
    ca.add_argument("app", help="creator, books, people, desk, ... (copilot app-profile list)")
    ca.add_argument(
        "--test", action="store_true", help="Books: an organization with fake data only"
    )
    ca.add_argument(
        "--allow-writes", action="store_true", help="Books test organizations: fields and functions"
    )
    ca.add_argument("--name", required=True)
    ca.add_argument("--slug")
    ca.add_argument(
        "--stage", choices=["development", "stage"], help="Creator environment; default production"
    )
    ca.add_argument("--port", type=int, default=oauth.DEFAULT_PORT)
    ca.set_defaults(func=cmd_connect_app)
    aa = sub.add_parser("apps", help="connected accounts of other Zoho apps")
    aa_sub = aa.add_subparsers(dest="apps_cmd", required=True)
    aa_sub.add_parser("list").set_defaults(func=cmd_apps_list)
    ar = aa_sub.add_parser("remove")
    ar.add_argument("slug")
    ar.add_argument("--revoke", action="store_true", help="also revoke the token at Zoho")
    ar.set_defaults(func=cmd_apps_remove)
    li = sub.add_parser("links", help="which code connects CRM, Creator, Books and other services")
    li.add_argument("project")
    li.set_defaults(func=cmd_links)
    im = sub.add_parser(
        "impact", help="what depends on something you want to change in CRM or another Zoho app"
    )
    im.add_argument("project")
    im.add_argument(
        "--kind", help="e.g. remove_picklist_value, delete_field, deactivate_workflow, delete_form"
    )
    im.add_argument(
        "--app", help="books, inventory, people, desk, ...: the app that changes, if not CRM"
    )
    im.add_argument("--creator-app", help="the Creator app that changes; --module is then the form")
    for option in ("module", "field", "value", "workflow", "report", "new-name", "new-type"):
        im.add_argument(f"--{option}")
    im.add_argument("--sources", nargs="+", help="requirement unit ids that ask for the change")
    im.set_defaults(func=cmd_impact)

    co = sub.add_parser("check-org", help="does this org answer as Zoho's docs say? (read-only)")
    co.add_argument("slug")
    co.set_defaults(func=cmd_check_org)
    bu = sub.add_parser("build", help="let an agent build in the browser, for apps without an API")
    bu_sub = bu.add_subparsers(dest="build_cmd", required=True)
    for name in ("start", "status", "stop"):
        b = bu_sub.add_parser(name)
        b.add_argument("project")
        b.add_argument("--app", required=True, help="creator, people, desk, ..., or crm")
        b.set_defaults(func=cmd_build)
    sc = sub.add_parser("scope", help="pre-sale scope from the client's documents, without an org")
    sc.add_argument("project")
    sc.add_argument("--rate", type=float, help="your hourly rate; without it no price is shown")
    sc.add_argument("--currency", default="")
    sc.set_defaults(func=cmd_scope)
    ve = sub.add_parser("verify", help="compare the org with the approved plan, per requirement")
    ve.add_argument("project")
    ve.add_argument("--live", action="store_true", help="check the production org instead")
    ve.add_argument("--confirm", metavar="ITEM", help="you checked this handoff item yourself")
    ve.add_argument("--note", help="with --confirm: what you checked")
    ve.set_defaults(func=cmd_verify)
    dr = sub.add_parser("drift", help="what changed in the org since the last verify")
    dr.add_argument("project")
    dr.add_argument("--live", action="store_true", help="check the production org instead")
    dr.set_defaults(func=cmd_drift)

    au = sub.add_parser("audit", help="show the audit log of changes made in Zoho")
    au.add_argument("--org")
    au.add_argument("--limit", type=int, default=50)
    au.set_defaults(func=cmd_audit)

    sub.add_parser("serve", help="run the MCP server (stdio)").set_defaults(func=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (console.NoConsoleError, keys.KeysError, PermissionError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except (
        secrets.MissingSecretError,
        oauth.OAuthError,
        LookupError,
        ValueError,
        FileExistsError,
        ZohoAPIError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
