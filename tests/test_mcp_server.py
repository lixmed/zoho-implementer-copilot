import asyncio

import pytest

from copilot.mcp_server.server import INSTRUCTIONS, server

# Tools that may write, and only to the LOCAL workspace (never to Zoho)
LOCAL_WRITE_TOOLS = {
    "save_plan",
    "save_deluge",
    "analyze_impact",
    "save_scope",
    "record_build_step",
    "save_client_texts",
}


def _tools():
    return asyncio.run(server.list_tools())


def test_tools_are_read_only_except_local_plan_saving():
    tools = _tools()
    assert len(tools) >= 19
    for t in tools:
        assert t.annotations is not None, t.name
        assert not t.annotations.destructive_hint, t.name
        if t.name in LOCAL_WRITE_TOOLS:
            assert not t.annotations.open_world_hint, f"{t.name} must not reach external systems"
        else:
            assert t.annotations.read_only_hint, t.name


def test_no_zoho_write_delete_or_approve_tools():
    names = {t.name for t in _tools()}
    forbidden = ("create", "update", "delete", "apply", "approve", "push", "attach", "deploy")
    assert not any(n.startswith(forbidden) for n in names)
    assert {"list_orgs", "get_fields", "get_requirements", "check_plan", "save_plan"} <= names


ARGS = {"project": "acme/site", "name": "post_lead", "app": "creator", "language": "ar"}


def _guide(**args) -> str:
    result = asyncio.run(server.call_tool("get_guide", args))
    return result.content[0].text


def test_plain_words_get_the_same_steps_as_the_prompts():
    """Not every app that runs MCP servers offers their prompts to the person typing."""
    prompts = asyncio.run(server.list_prompts())
    assert len(prompts) == 6
    for p in prompts:
        wanted = {a.name: ARGS[a.name] for a in p.arguments}
        told = asyncio.run(server.get_prompt(p.name, wanted)).messages[0].content.text
        assert _guide(task=p.name, **wanted) == told
        assert "acme/site" in told


def test_the_agent_is_told_to_ask_for_the_steps_first():
    guide = next(t for t in _tools() if t.name == "get_guide")
    assert "get_guide" in INSTRUCTIONS
    assert len(INSTRUCTIONS) < 4096  # Claude Code cuts off the rest
    assert all(p.name in guide.description for p in asyncio.run(server.list_prompts()))


@pytest.mark.parametrize(("task", "missing"), [
    ("write_deluge", "name"), ("build_in_browser", "app"), ("client_documents", "language"),
])  # fmt: skip
def test_a_guide_says_what_else_it_needs(task, missing):
    assert f"also needs `{missing}`" in _guide(task=task, project="acme/site")
