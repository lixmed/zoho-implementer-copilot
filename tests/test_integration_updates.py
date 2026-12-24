"""Integrations that update records: find the right one, never duplicate, never loop."""

from pathlib import Path

import pytest
from mini_deluge import FakeModules, Text, run
from test_any_app import errors, item, project, save, suite  # noqa: F401

from copilot.apps import integrate, profiles
from copilot.mcp_server import server as mcp
from copilot.planner.schema import IntegrationItem

FROM, TO = "Deals", "Projects"


def link(**change) -> IntegrationItem:
    """CRM to CRM: the only pair whose both ends the small runner can play."""
    base = {
        "source_app": "crm", "source_where": FROM, "event": "the deal changes", "target_app": "crm", "target_where": TO,
        "function": "sync_deal", "connection": "c", "action": "update_or_create", "store_id_in": "Project_Id",
        "mapping": [{"target": "Name", "source": "Deal_Name"}, {"target": "Email", "source": "Mail"}],
    }  # fmt: skip
    return IntegrationItem(**item("integration", "P-001", 1, **base | change))


class NoOrg:
    apps = ()
    available = False


def sync(it, zoho, record_id="1"):
    return run(integrate.generate(it, NoOrg())[f"{it.function}_core"], zoho, record_id=Text(record_id))  # fmt: skip


def deal(**change):
    return {"id": Text("1"), "Deal_Name": Text("Villa 4"), "Mail": Text("a@b.com")} | {
        k: Text(v) if isinstance(v, str) else v for k, v in change.items()
    }


# ---------------------------------------------------------------- what the code does


def test_updates_the_linked_record_and_only_its_mapped_fields():
    z = FakeModules(Deals=[deal(Project_Id="7")], Projects=[{"id": "7", "Name": "Old", "Owner": "Sara"}])  # fmt: skip
    assert sync(link(), z)[0] == "updated"
    assert z.modules[TO]["7"] == {"id": "7", "Name": "Villa 4", "Email": "a@b.com", "Owner": "Sara"}
    assert not z.did("create")


def test_an_empty_source_field_does_not_erase_the_target():
    z = FakeModules(Deals=[deal(Project_Id="7", Mail=None)], Projects=[{"id": "7", "Email": "keep@b.com"}])  # fmt: skip
    sync(link(), z)
    assert z.modules[TO]["7"]["Email"] == "keep@b.com"


def test_creates_once_then_updates():
    z = FakeModules(Deals=[deal()], Projects=[])
    assert sync(link(), z)[0] == "created"
    z.modules[FROM]["1"]["Deal_Name"] = Text("Villa 5")
    assert sync(link(), z)[0] == "updated"
    assert len(z.modules[TO]) == 1 and len(z.did("create")) == 1


def test_update_alone_never_creates():
    z = FakeModules(Deals=[deal()], Projects=[])
    assert sync(link(action="update"), z)[0] == "no match"
    assert not z.did("create") and not z.did("update", TO)


def test_a_record_that_was_there_before_is_found_and_linked():
    z = FakeModules(Deals=[deal()], Projects=[{"id": "7", "Email": "A@B.com"}])
    assert sync(link(match_by="Email"), z)[0] == "updated"
    assert z.modules[FROM]["1"]["Project_Id"] == "7" and not z.did("create")


def test_several_matches_change_nothing():
    z = FakeModules(Deals=[deal()], Projects=[{"id": "7", "Email": "a@b.com"}, {"id": "8", "Email": "a@b.com"}])  # fmt: skip
    assert sync(link(match_by="Email"), z)[0] == "several matches"
    assert not z.did("create") and not z.did("update", TO)


def test_a_failed_search_is_not_taken_for_no_match():
    z = FakeModules(Deals=[deal()], Projects=[])
    z.fail = "search"
    status, _ = sync(link(match_by="Email"), z)
    assert status == "search failed" and not z.did("create")


@pytest.mark.parametrize("value", ["a)or(id:equals:5", "a,b", "a|b", "Acme (Cairo), Inc."])
def test_brackets_and_commas_in_a_name_are_escaped(value):
    """They mean something in a CRM search. Its docs say how to write them."""
    z = FakeModules(Deals=[deal(Mail=value)], Projects=[{"id": "5", "Email": "x"}, {"id": "6", "Email": value}])  # fmt: skip
    assert sync(link(match_by="Email"), z)[0] == "updated"
    assert [c[2] for c in z.did("update", TO)] == ["6"]


@pytest.mark.parametrize("value", ['x" || ID != 0', "a\\b"])
def test_a_value_that_could_change_the_search_is_not_searched(value):
    z = FakeModules(Deals=[deal(Mail=value)], Projects=[])
    status, _ = sync(link(match_by="Email"), z)
    assert status == "match value not usable"
    assert not z.calls or not (z.did("search") or z.did("create"))


def test_an_empty_match_value_creates_nothing():
    z = FakeModules(Deals=[deal(Mail=None)], Projects=[])
    assert sync(link(match_by="Email"), z)[0] == "match value not usable"
    assert not z.did("create")


def test_a_failure_is_logged_and_kept_on_the_record():
    z = FakeModules(Deals=[deal(Project_Id="404")], Projects=[])
    status, log = sync(link(result_in="Sync_Result", last_sent_in="Sync_Hash"), z)
    assert status == "error" and any("INVALID_DATA" in str(x) for x in log)
    source = z.modules[FROM]["1"]
    assert source["Sync_Result"] == "error"
    assert not source["Sync_Hash"]  # it was not sent, so the next run must try again
    assert not z.did("create")  # a deleted target is reported, not made again


def test_nothing_is_sent_when_nothing_changed():
    z = FakeModules(Deals=[deal()], Projects=[])
    it = link(last_sent_in="Sync_Hash")
    assert sync(it, z)[0] == "created"
    z.calls.clear()
    assert sync(it, z)[0] == "nothing changed" and z.calls == []


def test_the_source_record_is_written_as_rarely_as_possible():
    z = FakeModules(Deals=[deal()], Projects=[])
    sync(link(last_sent_in="Sync_Hash", result_in="Sync_Result"), z)
    assert len(z.did("update", FROM)) == 2  # the mark before sending, everything else after
    assert z.modules[FROM]["1"]["Project_Id"] and z.modules[FROM]["1"]["Sync_Result"] == "created"


def both_ways(**change):
    there = link(mapping=[{"target": "Name", "source": "Deal_Name"}, {"target": "Deal_Id", "source": "id"}], **change)  # fmt: skip
    back = link(source_where=TO, target_where=FROM, function="sync_back", store_id_in="Deal_Id",
                mapping=[{"target": "Deal_Name", "source": "Name"}, {"target": "Project_Id", "source": "id"}], **change)  # fmt: skip
    return there, back.model_copy(update={"id": "P-002"})


def play(there, back, always_fires):
    """Both functions start each other, like two workflows on edit would."""
    z, depth = FakeModules(Deals=[deal()], Projects=[]), [0]

    def fire(module, record_id, options):
        quiet = options is not None and options.get("trigger") == []
        if quiet and not always_fires:
            return
        depth[0] += 1
        assert depth[0] < 20, "the two apps start each other forever"
        sync(there if module == FROM else back, z, record_id)

    z.on_write = fire
    sync(there, z)
    return z


def test_crm_writes_do_not_start_workflows():
    z = play(*both_ways(), always_fires=False)
    assert len(z.did("create")) == 1 and not z.did("create", FROM)


def test_two_apps_that_start_each_other_come_to_rest():
    """Even when the target app can't be told to keep its workflows quiet."""
    z = play(*both_ways(last_sent_in="Sync_Hash"), always_fires=True)
    assert len(z.modules[FROM]) == 1 and len(z.modules[TO]) == 1
    z.modules[FROM]["1"]["Deal_Name"] = Text("Renamed")
    sync(both_ways(last_sent_in="Sync_Hash")[0], z)
    assert z.modules[TO]["901"]["Name"] == "Renamed"


def test_the_runner_notices_a_real_loop():
    with pytest.raises(AssertionError):
        play(*both_ways(), always_fires=True)


# ---------------------------------------------------------------- the calls per app


@pytest.mark.parametrize(
    ("app", "where", "extra", "calls"),
    [
        ("creator", "viewings/Viewing", {"target_report": "All_Viewings"},
         ['zoho.creator.updateRecord("ORGANIZATION_ID", "viewings", "All_Viewings", target_id.toLong(), values, Map(), "c")']),
        ("books", "contact", {}, ['zoho.books.updateRecord("contacts", "ORGANIZATION_ID", target_id, values, "c")']),
        ("inventory", "item", {}, ['zoho.inventory.updateRecord("Items", "ORGANIZATION_ID", target_id, values, "c")']),
        ("people", "Onboarding", {}, ['values.put("recordid", target_id);', 'zoho.people.update("Onboarding", values, "c")']),
        ("recruit", "Candidates", {}, ['zoho.recruit.updateRecord("Candidates", target_id.toLong(), values, false, "c")']),
        ("desk", "tickets", {}, ['zoho.desk.update("ORGANIZATION_ID", "tickets", target_id.toLong(), values, "c")']),
        ("crm", "Leads", {}, ['quiet.put("trigger", List());', 'zoho.crm.updateRecord("Leads", target_id.toLong(), values, quiet, "c")']),
    ],
)  # fmt: skip
def test_the_update_call_of_each_app(app, where, extra, calls):
    text = "".join(integrate.generate(link(target_app=app, target_where=where, **extra), NoOrg()).values())  # fmt: skip
    for call in calls:
        assert call in text


def test_from_creator_the_record_is_written_directly():
    it = link(source_app="creator", source_where="viewings/Viewing", action="update", result_in="Result",
              mapping=[{"target": "Name", "source": "Property"}])  # fmt: skip

    class Input:
        Project_Id, Property, Result = Text("7"), Text("Villa"), None

    z = FakeModules(Projects=[{"id": "7"}])
    status, _ = run(integrate.generate(it, NoOrg())["sync_deal"], z, input=Input)
    assert status == "updated" and Input.Result == "updated"


# ---------------------------------------------------------------- the checks on a plan


UPDATES = {"action": "update_or_create", "event": "the deal changes"}


def test_a_good_update_plan_passes_and_its_code_too(project):  # noqa: F811
    result = save_plan(project, **UPDATES)
    assert result["saved"], result["errors"]
    code = mcp.draft_integration(project.slug, "P-001")["data"]["code"]
    for name, text in code.items():
        assert mcp.check_deluge(project.slug, name, text)["ok"], name
    shown = Path(result["plan_md"]).read_text("utf-8")
    assert (
        "update or create Zoho Desk `tickets`" in shown
    )  # the approver sees that it changes records


def save_plan(p, **change):
    from test_any_app import plan

    return save(p, plan(**change))


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"store_id_in": None}, "needs store_id_in or match_by"),
        ({"match_by": "nope"}, "match_by 'nope' must be filled from a source field"),
        ({"match_by": "description"}, "match_by 'description' must be filled from a source field"),
        ({"last_sent_in": "Nope"}, "last_sent_in: 'Nope' does not exist"),
        ({"result_in": "Nope"}, "result_in: 'Nope' does not exist"),
        ({"target_app": "creator", "target_where": "viewings/Viewing"}, "needs target_report"),
        ({"target_app": "creator", "target_where": "viewings/Viewing", "target_report": "Nope"}, "has no report 'Nope'"),
        ({"target_app": "books", "target_where": "invoice"}, "line_items"),
        ({"match_by": "cf_deal_id"}, "can't be searched by 'cf_deal_id'"),
        ({"target_app": "crm", "target_where": "Deals"}, "would start itself"),
    ],
)  # fmt: skip
def test_unsafe_updates_are_refused(project, change, words):  # noqa: F811
    assert words in errors(project, **UPDATES | change)


def problems(*links, level="error"):
    return " | ".join(m for i in links for lv, m in integrate.check(i, list(links), NoOrg()) if lv == level)  # fmt: skip


def test_two_way_pairs_must_know_each_other_and_be_able_to_stop():
    there, back = both_ways()
    assert "start each other" not in problems(there, back)  # CRM can be told to stay quiet
    assert "duplicate" not in problems(there, back)
    assert "the last change wins" in problems(there, back, level="warning")

    unlinked = there.model_copy(update={"mapping": there.mapping[:1]})
    assert "duplicate" in problems(unlinked, back)


def test_loud_pairs_need_last_sent_in():
    a = link(source_app="creator", source_where="x/A", target_app="books", target_where="contact")
    b = link(source_app="books", source_where="contact", target_app="creator", target_where="x/A",
             action="update", target_report="R", store_id_in="cf_x").model_copy(update={"id": "P-002"})  # fmt: skip
    assert "start each other" in problems(a, b)
    a = a.model_copy(update={"last_sent_in": "Hash"})
    assert "start each other" not in problems(a, b)


def test_a_circle_through_three_apps_is_refused():
    ends = [("creator", "x/A"), ("books", "contact"), ("desk", "tickets")]
    ring = []
    for n, (s, t) in enumerate(zip(ends, ends[1:] + ends[:1], strict=True)):
        ring.append(link(source_app=s[0], source_where=s[1], target_app=t[0], target_where=t[1],
                         target_report="R", last_sent_in="H").model_copy(update={"id": f"P-00{n + 1}"}))  # fmt: skip
    assert "circle" in problems(*ring)
    ends[2] = ("crm", "Deals")
    ring[1] = ring[1].model_copy(update={"target_app": "crm", "target_where": "Deals"})
    ring[2] = ring[2].model_copy(update={"source_app": "crm", "source_where": "Deals"})
    assert "circle" not in problems(*ring)


def test_what_the_docs_leave_open_is_said_in_the_plan():
    it = link(target_app="desk", target_where="contacts", match_by="Email")
    assert "what a search without a match answers" in problems(it, level="warning")
    for p in profiles.built_in().values():
        if p.deluge and p.deluge.update_call:
            assert p.deluge.updated, p.app
