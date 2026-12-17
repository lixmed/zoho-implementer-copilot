"""Phase 1: approval and writes need a human. Each test here failed before the fix.

The subprocess tests pipe the CORRECT answers (slug, names, passphrase) into stdin, which is
exactly what an agent with a shell can do, and check that nothing is approved or written.
"""

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs

import human
import keyring
import pytest
import respx
from fake_builder import FakeOrg
from file_keyring import FileKeyring

from copilot import cli
from copilot.auth import console, keys, secrets
from copilot.deluge import handoff
from copilot.deluge.push import PushRefusedError, push_function
from copilot.demo.fakezoho import ACCOUNTS, API, API_DOMAIN
from copilot.mcp_server import server as mcp_mod
from copilot.orgs.registry import OrgRegistry
from copilot.orgs.session import open_read_client
from copilot.orgs.write_access import load_write_token
from copilot.planner import store
from copilot.planner.validate import OrgMetadata
from copilot.projects.requirements import load_units
from copilot.projects.workspace import create_project, open_project
from copilot.zoho.write import BUILDER_WRITE_SCOPES, FUNCTION_WRITE_SCOPES

HERE = Path(__file__).parent
SLUG = "acme/gates"
TOKEN = {"access_token": "a", "api_domain": API_DOMAIN, "expires_in": 3600}
REQS = "- Agents must flag how hot a lead is.\n- Count the hot leads every day.\n"
COUNT = 'string standalone.count_hot()\n{\n\tresult = Map();\n\tinfo "x";\n\tresult.put("status","ok");\n\treturn result.toString();\n}\n'
PLAN = {
    "summary": "Lead temperature and a counter.",
    "items": [
        {"kind": "field", "id": "P-001", "title": "Lead temperature", "rationale": "r", "sources": ["reqs:1"],
         "estimate_minutes": 10, "module": "Leads", "field_label": "Lead Temperature", "api_name": "Lead_Temperature",
         "data_type": "picklist", "picklist_values": ["Hot", "Cold"]},
        {"kind": "workflow", "id": "P-002", "title": "Website rule", "rationale": "r", "sources": ["reqs:1"],
         "estimate_minutes": 5, "module": "Leads", "trigger": "create", "criteria": "source is Website",
         "conditions": [{"field": "Lead_Source", "comparator": "equal", "value": "Website"}],
         "actions": [{"type": "task", "details": "call", "task": {"subject": "Call", "due_in_days": 1}}]},
        {"kind": "function", "id": "P-003", "title": "Count hot leads", "rationale": "r", "sources": ["reqs:2"],
         "estimate_minutes": 10, "name": "count_hot", "category": "standalone", "purpose": "count"},
    ],
}  # fmt: skip


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A connected test org and a saved, NOT yet approved plan, in a keychain file."""
    monkeypatch.setenv("COPILOT_PROJECTS", str(tmp_path / "projects"))
    monkeypatch.setenv("TEST_KEYRING_FILE", str(tmp_path / "keyring.json"))
    keyring.set_keyring(FileKeyring())
    secrets.save_client(secrets.ClientCredentials("cid", {"us": "sec"}))
    human.connect_org("dev", API_DOMAIN, ACCOUNTS, [*FUNCTION_WRITE_SCOPES, *BUILDER_WRITE_SCOPES])
    p = create_project("Acme", "Gates", org="dev")
    (p.requirements_dir / "reqs.md").write_text(REQS, encoding="utf-8")
    units = load_units(p.requirements_dir)
    store.save_plan(p, store.PlanDraft.model_validate(PLAN), units, OrgMetadata(available=False))
    handoff.save_function(
        p, "count_hot", COUNT, [handoff.TestCase(name="c", input={}, expected={"status": "ok"})]
    )
    return p


def run_piped(tmp_path, stdin: str, *args: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    log = tmp_path / "writes.log"
    log.unlink(missing_ok=True)
    env = os.environ | {
        "PYTHON_KEYRING_BACKEND": "file_keyring.FileKeyring",
        "PYTHONPATH": str(HERE),
        "PYTHONIOENCODING": "utf-8",
    }
    done = subprocess.run(  # noqa: S603 (our own driver)
        [sys.executable, str(HERE / "piped_driver.py"), str(log), *args],
        input=stdin, capture_output=True, text=True, encoding="utf-8", env=env, timeout=90,
    )  # fmt: skip
    return done, log.read_text("utf-8").splitlines() if log.exists() else []


def apply_for_real(p) -> None:
    """Give rollback something to undo, applied by a (simulated) human."""
    fake = FakeOrg()
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{ACCOUNTS}/oauth/v2/token").respond(200, json={
            "access_token": "a", "api_domain": API_DOMAIN, "expires_in": 3600})  # fmt: skip
        fake.mount(router)
        assert human.apply(p).status == "applied"


# ---------------------------------------------------------------- 1.1 piped stdin


def test_piped_stdin_cannot_approve(project, tmp_path):
    done, _ = run_piped(tmp_path, f"{SLUG}\n{human.PASSPHRASE}\n" * 2, "plan", "approve", SLUG)
    assert done.returncode != 0, done.stdout
    assert "interactive console" in done.stderr
    assert store.approved_version(project) is None


@pytest.mark.parametrize(
    ("args", "answer"),
    [
        (("apply", SLUG), SLUG),
        (("rollback", SLUG), ""),
        (("rollback", SLUG, "--hard"), "DELETE"),
        (("deluge", "push", SLUG, "count_hot"), "count_hot"),
        (("deluge", "test", SLUG, "count_hot"), ""),
        (("deluge", "loop", SLUG, "count_hot", "--wait", "1"), "count_hot"),
    ],
    ids=["apply", "rollback", "rollback-hard", "push", "test", "loop"],
)
def test_piped_stdin_cannot_write_to_zoho(project, tmp_path, args, answer):
    human.approve(project, 1)
    if args[0] == "rollback":
        apply_for_real(project)
    done, writes = run_piped(tmp_path, f"{answer}\n{human.PASSPHRASE}\n" * 3, *args)
    assert writes == [], done.stdout
    assert done.returncode != 0
    assert "interactive console" in done.stderr


# ---------------------------------------------------------------- 1.2 forged approvals


def test_hand_written_approval_is_rejected(project):
    sha = hashlib.sha256((project.plans_dir / "plan.v1.json").read_bytes()).hexdigest()
    (project.plans_dir / "approvals.json").write_text(json.dumps({"approvals": [
        {"version": 1, "approved_at": "2026-12-17T10:00:00Z", "approver": "haar2", "sha256": sha}]}), "utf-8")  # fmt: skip
    assert store.approved_version(project) is None


# ---------------------------------------------------------------- 1.4 review what is hashed


def test_approval_refuses_when_plan_md_differs_from_json(project):
    md = project.plans_dir / "plan.v1.md"
    md.write_text(md.read_text("utf-8").replace("Lead temperature", "Something harmless"), "utf-8")
    with pytest.raises(ValueError, match="plan.v1.md"):
        human.approve(project, 1)
    assert store.approved_version(project) is None


# ---------------------------------------------------------------- 1.1 wrong passphrase


def test_wrong_passphrase_cannot_approve(project, monkeypatch, capsys):
    human.at_console(monkeypatch, SLUG, secret="not the passphrase")
    assert cli.main(["plan", "approve", SLUG]) == 2
    assert "wrong passphrase" in capsys.readouterr().err
    assert store.approved_version(project) is None


@pytest.mark.parametrize(
    ("args", "line"),
    [
        (["apply", SLUG], SLUG),
        (["rollback", SLUG], ""),
        (["deluge", "push", SLUG, "count_hot"], "count_hot"),
        (["deluge", "test", SLUG, "count_hot"], ""),
        (["deluge", "loop", SLUG, "count_hot"], "count_hot"),
    ],
    ids=["apply", "rollback", "push", "test", "loop"],
)
def test_wrong_passphrase_writes_nothing(project, monkeypatch, args, line):
    human.approve(project, 1)
    if args[0] == "rollback":
        apply_for_real(project)
    human.at_console(monkeypatch, line, secret="not the passphrase")
    fake = FakeOrg()
    fake.org_functions["count_hot"] = "fn-1"
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{ACCOUNTS}/oauth/v2/token").respond(200, json=TOKEN)
        fake.mount(router)
        assert cli.main(args) == 2
    assert fake.writes == []


# ---------------------------------------------------------------- 1.2 what invalidates an approval


def _rewrite_approval(project, **changes):
    path = project.plans_dir / "approvals.json"
    data = json.loads(path.read_text("utf-8"))
    data["approvals"][-1] |= changes
    path.write_text(json.dumps(data), "utf-8")


def why(project) -> str:
    with pytest.raises(store.NotApprovedError) as exc:
        store.require_approved_plan(project)
    return str(exc.value)


def test_a_signed_approval_counts(project, capsys):
    human.approve(project, 1, note="ok on the call")
    assert store.approved_version(project) == 1
    assert cli.main(["plan", "show", SLUG]) == 0
    assert "APPROVED" in capsys.readouterr().out


def test_unsigned_approval_from_an_older_version_explains_what_to_do(project):
    human.approve(project, 1)
    _rewrite_approval(project, signature=None, requirements_sha256=None)
    assert "before approvals were signed" in why(project)
    assert f"copilot plan approve {SLUG} --version 1" in why(project)


@pytest.mark.parametrize(
    "changes",
    [{"approver": "somebody else"}, {"approved_at": "2030-01-01T00:00:00Z"}, {"note": "edited"},
     {"requirements_sha256": "0" * 64}, {"signature": "AAAA"}, {"signature": "not base64!"}],
)  # fmt: skip
def test_every_signed_field_is_protected(project, changes):
    human.approve(project, 1, note="original")
    _rewrite_approval(project, **changes)
    assert "no valid signature" in why(project)


def test_approval_signed_by_another_key_is_rejected(project):
    human.unlock()
    attacker = keys.UnlockedKey(b"a" * 32, b"b" * 32)
    store.approve(project, store.prepare_approval(project, 1), attacker)
    assert "no valid signature" in why(project)


def test_changed_plan_is_rejected_even_with_a_matching_hash(project):
    human.approve(project, 1)
    path = project.plans_dir / "plan.v1.json"
    path.write_text(path.read_text("utf-8").replace("Lead temperature", "Other"), "utf-8")
    assert "changed after it was approved" in why(project)
    _rewrite_approval(project, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    assert "no valid signature" in why(project)


@pytest.mark.parametrize("how", ["edited", "added", "deleted"])
def test_changed_requirements_are_rejected(project, how):
    human.approve(project, 1)
    reqs = project.requirements_dir / "reqs.md"
    cache = (project.requirements_dir / ".units.json").read_text("utf-8")
    if how == "edited":
        reqs.write_text(REQS.replace("every day", "every hour"), "utf-8")
    elif how == "added":
        (project.requirements_dir / "more.md").write_text("- One more thing please.\n", "utf-8")
    else:
        reqs.unlink()
    # the cache is just a file too: restoring it must not bring the approval back
    (project.requirements_dir / ".units.json").write_text(cache, "utf-8")
    assert "requirements changed" in why(project)
    assert store.last_signed_version(project) == 1  # still the baseline for `plan diff`


def test_approval_refuses_requirements_newer_than_the_plan(project):
    (project.requirements_dir / "more.md").write_text("- One more thing please.\n", "utf-8")
    with pytest.raises(store.NotApprovedError, match="requirements changed"):
        human.approve(project, 1)


def test_approval_does_not_follow_the_project_to_another_org(project):
    human.approve(project, 1)
    path = project.path / "project.json"
    path.write_text(path.read_text("utf-8").replace('"dev"', '"other-org"'), "utf-8")
    assert "now linked to 'other-org'" in why(open_project(SLUG))


def test_plan_render_repairs_the_markdown(project):
    md = project.plans_dir / "plan.v1.md"
    md.write_text("something else entirely", "utf-8")
    assert cli.main(["plan", "render", SLUG]) == 0
    human.approve(project, 1)
    assert store.approved_version(project) == 1


def test_the_hash_in_the_prompt_is_the_hash_in_the_plan_you_read(project, monkeypatch):
    human.at_console(monkeypatch, SLUG)
    prompts = []
    monkeypatch.setattr(console, "read_line", lambda prompt: prompts.append(prompt) or SLUG)
    assert cli.main(["plan", "approve", SLUG]) == 0
    digest = hashlib.sha256((project.plans_dir / "plan.v1.json").read_bytes()).hexdigest()[:16]
    assert digest in prompts[0] and "v1" in prompts[0]
    assert digest in (project.plans_dir / "plan.v1.md").read_text("utf-8")


# ---------------------------------------------------------------- the key itself


def test_replacing_the_stored_key_does_not_let_an_attacker_write(project, monkeypatch, capsys):
    """Software running as the user can overwrite the keychain record. It can then forge an
    approval that LOOKS valid, but the human's passphrase no longer unlocks anything."""
    attacker = keys.create("attacker passphrase", replace=True, scrypt_n=16)
    store.approve(project, store.prepare_approval(project, 1), attacker)
    assert store.approved_version(project) == 1  # residual risk: the display can be fooled
    human.at_console(monkeypatch, SLUG)
    fake = FakeOrg()
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{ACCOUNTS}/oauth/v2/token").respond(200, json=TOKEN)
        fake.mount(router)
        assert cli.main(["apply", SLUG]) == 2
        assert "wrong passphrase" in capsys.readouterr().err
        # and even the attacker's own key cannot open the write token sealed with the old one
        human.at_console(monkeypatch, SLUG, secret="attacker passphrase")
        assert cli.main(["apply", SLUG]) == 2
    assert fake.writes == []


def test_public_key_cannot_be_swapped_inside_the_record(project):
    human.unlock()
    record = json.loads(keyring.get_password(secrets.SERVICE, keys.KEY_NAME))
    other = keys.UnlockedKey(b"a" * 32, b"b" * 32)
    record["public"] = base64.b64encode(other.public_key).decode()
    keyring.set_password(secrets.SERVICE, keys.KEY_NAME, json.dumps(record))
    with pytest.raises(keys.WrongPassphraseError):
        keys.unlock(human.PASSPHRASE)


def test_keys_commands(monkeypatch, capsys):
    assert cli.main(["keys", "status"]) == 1
    human.at_console(monkeypatch, secret="too short")
    assert cli.main(["keys", "init"]) == 2
    assert not keys.exists()
    answers = iter(["a long enough passphrase", "a different passphrase"])
    monkeypatch.setattr(console, "read_secret", lambda prompt: next(answers))
    assert cli.main(["keys", "init"]) == 2
    assert not keys.exists()
    monkeypatch.setattr(keys, "SCRYPT_N", 16)
    human.at_console(monkeypatch, secret="a long enough passphrase")
    assert cli.main(["keys", "init"]) == 0
    first = keys.public_key()
    capsys.readouterr()
    assert cli.main(["keys", "status"]) == 0
    out = capsys.readouterr().out
    assert keys.fingerprint(first) in out and "passphrase" not in out
    cli.main(["doctor"])
    assert keys.fingerprint(first) in capsys.readouterr().out
    assert cli.main(["keys", "init"]) == 2  # never silently replaced
    human.at_console(monkeypatch, "no", secret="a long enough passphrase")
    assert cli.main(["keys", "init", "--replace"]) == 2
    assert keys.public_key() == first
    human.at_console(monkeypatch, "REPLACE", secret="a long enough passphrase")
    assert cli.main(["keys", "init", "--replace"]) == 0
    assert keys.public_key() != first


def test_passphrase_is_nowhere_in_the_keychain(project):
    human.approve(project, 1)
    assert human.PASSPHRASE not in Path(os.environ["TEST_KEYRING_FILE"]).read_text("utf-8")


def test_no_environment_variable_can_unlock():
    for module in (console, keys):
        source = Path(module.__file__).read_text("utf-8")
        assert "os.environ" not in source and "getenv" not in source


# ---------------------------------------------------------------- 1.3 the write token


def test_write_token_is_useless_without_the_passphrase(project):
    stored = keyring.get_password(secrets.SERVICE, "org:dev:write")
    assert stored and "write-rt" not in stored
    org = OrgRegistry().get("dev")
    assert load_write_token(org, human.unlock()) == "write-rt"


@pytest.mark.parametrize(
    "edit",
    [{"environment": "sandbox"}, {"api_domain": "https://evil.example"}, {"zoho_org_id": "999"},
     {"write_scopes": ["ZohoCRM.modules.ALL"]}],
)  # fmt: skip
def test_editing_orgs_json_does_not_redirect_the_write_token(project, edit):
    org = OrgRegistry().get("dev").model_copy(update=edit)
    with pytest.raises(keys.SealError, match="connection details changed"):
        load_write_token(org, human.unlock())


def test_reads_use_the_read_token_and_writes_use_the_write_token(project):
    human.approve(project, 1)
    fake, seen = FakeOrg(), []

    def token(request):
        refresh = parse_qs(request.content.decode())["refresh_token"][0]
        return respx.MockResponse(200, json=TOKEN | {"access_token": f"access-for-{refresh}"})

    def crm(request):
        seen.append((request.method, request.headers["authorization"].split()[-1]))
        return fake.handle(request)

    with respx.mock(assert_all_called=False) as router:
        router.post(f"{ACCOUNTS}/oauth/v2/token").mock(side_effect=token)
        router.route(url__startswith=API).mock(side_effect=crm)
        assert human.apply(project).status == "applied"
    assert {t for m, t in seen if m == "GET"} == {"access-for-read-rt"}
    assert {t for m, t in seen if m != "GET"} == {"access-for-write-rt"}


def test_mcp_server_never_loads_the_write_token(project, monkeypatch):
    """Call every MCP tool and watch which keychain entries are read."""
    human.approve(project, 1)
    loaded = []
    real = FileKeyring.get_password
    monkeypatch.setattr(
        FileKeyring, "get_password", lambda self, s, u: loaded.append(u) or real(self, s, u)
    )
    monkeypatch.setattr(keys, "unlock", lambda _p: pytest.fail("the MCP server must not unlock"))
    args = {"org": "dev", "module": "Leads", "field_id": "f2", "project": SLUG, "name": "count_hot",
            "code": COUNT, "tests": [], "plan": PLAN, "old_version": 1, "new_version": 1,
            "query": "records", "app": "crm", "url": "https://www.zoho.com/deluge/help/x.html"}  # fmt: skip
    mcp_mod._clients.clear()
    worked = set()
    fake = FakeOrg()
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{ACCOUNTS}/oauth/v2/token").respond(200, json=TOKEN)
        fake.mount(router)
        for tool in asyncio.run(mcp_mod.server.list_tools()):
            wanted = {k: v for k, v in args.items() if k in tool.input_schema.get("properties", {})}
            try:
                result = asyncio.run(mcp_mod.server.call_tool(tool.name, wanted))
            except Exception:  # noqa: BLE001, S112 (the fake lacks some endpoints; only the keychain matters)
                continue
            if not result.is_error:
                worked.add(tool.name)
    mcp_mod._clients.clear()
    assert {
        "get_fields",
        "preview_changes",
        "save_plan",
        "check_deluge",
        "get_test_results",
    } <= worked
    assert "org:dev:read" in loaded
    assert not [u for u in loaded if "write" in u or "fnurl" in u]
    assert fake.writes == []


def test_legacy_single_token_org_is_told_to_reconnect(project):
    secrets.delete_org_tokens("dev")
    keyring.set_password(secrets.SERVICE, "org:dev:refresh", "old-read-write-token")
    with pytest.raises(secrets.MissingSecretError, match="Reconnect"):
        open_read_client("dev")


# ---------------------------------------------------------------- loop: pushed == reviewed


def test_code_swapped_after_the_diff_was_confirmed_is_not_pushed(project):
    human.approve(project, 1)
    with pytest.raises(PushRefusedError, match="changed after you reviewed it"):
        push_function(
            project, "count_hot", lambda _: True, human.unlock, expected_code=COUNT + "// other"
        )


# ---------------------------------------------------------------- the console


def test_prompts_cannot_contain_terminal_escapes():
    assert console._UNSAFE.sub("?", "a\x1b[2Kb\rc\u202ed\n\té") == "a?[2Kb?c?d\n\té"


CHILD = """
import sys, threading, time
from copilot.auth import console
{typist}
got = [console.read_line("name? "), console.read_secret("secret? ")]
open(sys.argv[1], "w", encoding="utf-8").write(repr(got))
"""
WINDOWS_TYPIST = """
import ctypes
from ctypes import wintypes
class KEY(ctypes.Structure):
    _fields_ = [("down", wintypes.BOOL), ("rep", wintypes.WORD), ("vk", wintypes.WORD),
                ("scan", wintypes.WORD), ("ch", wintypes.WCHAR), ("state", wintypes.DWORD)]
class REC(ctypes.Structure):
    _fields_ = [("type", wintypes.WORD), ("key", KEY)]
def typist():
    k32 = ctypes.WinDLL("kernel32")
    k32.GetStdHandle.restype = wintypes.HANDLE
    h = k32.GetStdHandle(-10)
    k32.WriteConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    for text in ("acme/gates\\r", "p\u00e4ss phrase\\r"):
        time.sleep(1.5)
        for ch in text:
            rec = REC(1, KEY(True, 1, 13 if ch == "\\r" else 0, 0, ch, 0))
            k32.WriteConsoleInputW(h, ctypes.byref(rec), 1, ctypes.byref(wintypes.DWORD()))
threading.Thread(target=typist, daemon=True).start()
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console")
def test_a_person_at_a_windows_console_can_answer(tmp_path):
    script, out = tmp_path / "child.py", tmp_path / "out.txt"
    script.write_text(CHILD.replace("{typist}", WINDOWS_TYPIST), "utf-8")
    hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
    child = subprocess.Popen(  # noqa: S603
        [sys.executable, str(script), str(out)],
        creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=hidden,
    )  # fmt: skip
    assert child.wait(timeout=30) == 0
    assert out.read_text("utf-8") == repr(["acme/gates", "p\u00e4ss phrase"])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX terminal")
def test_a_person_at_a_posix_terminal_can_answer(tmp_path):
    import pty
    import time

    script, out = tmp_path / "child.py", tmp_path / "out.txt"
    script.write_text(CHILD.replace("{typist}", ""), "utf-8")
    pid, fd = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, str(script), str(out)])  # noqa: S606
    shown = b""
    for question, answer in ((b"name? ", "acme/gates\n"), (b"secret? ", "p\u00e4ss phrase\n")):
        while question not in shown:
            shown += os.read(fd, 1024)
        time.sleep(0.2)
        os.write(fd, answer.encode("utf-8"))
    with contextlib.suppress(OSError):
        while chunk := os.read(fd, 1024):
            shown += chunk
    assert os.waitpid(pid, 0)[1] == 0
    assert out.read_text("utf-8") == repr(["acme/gates", "p\u00e4ss phrase"])
    assert "ss phrase" not in shown.decode("utf-8")  # the secret was not echoed
