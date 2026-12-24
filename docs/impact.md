# Change-impact analysis

A client writes: *"Please remove the Negotiation stage from deals."* Before anyone touches it, this shows what in the org depends on that stage, including things nobody remembers.

**Status:** tested only against a fake Zoho built from the v8 docs. Not yet run on a real org.

## Who does what
- **The model** turns the sentence into a `ChangeIntent` and explains the result. It can't add, remove or re-rank findings: they are computed and saved by code before the model sees them.
- **The code** reads the org, builds a graph of what refers to what, and follows it. The same org data and the same change give the same findings, with the same ids.
- **You** decide. A plan can't be saved or approved until every high-severity finding is handled by an item, question or ticket, or is an accepted risk with a reason.

## Use it
In Claude Code, use the `impact_review` prompt. Or on the command line, which only reads:
```powershell
copilot impact acme/crm --kind remove_picklist_value --module Deals --field Stage --value Negotiation --sources mail:1
copilot impact acme/crm
```
The second form repeats the project's analyses against the org as it is now. If the project has a production org, that one is read. Reports are saved as `impact/impact.vN.md` and `.json`.

**Kinds:** `hide_field`, `delete_field`, `rename_field`, `change_field_type`, `require_field`, `rename_picklist_value`, `remove_picklist_value`, `deactivate_workflow`.

**Names:** a name counts only if it is the same apart from case, spaces and punctuation, and fits one thing. "Negotiation" doesn't silently become "Negotiation/Review". You get the candidates and a question for the client instead.

## What is read
| Source | Used for | Cost |
|---|---|---|
| Fields, options and layouts of the changed module | the target, layouts, formulas | 3-4 calls |
| Workflow rules with conditions and actions | triggers, conditions, what each rule runs | 1 call per module that has rules, plus the list. One call per rule if Zoho's list lacks the details |
| Field update actions | which field and value they write | usually 1 call |
| Blueprints | process field, states, conditions, inputs, actions | 2 calls per blueprint |
| Deluge functions | code that names the field or value | 1 call per function |
| Usage report | how often the affected rules ran in the last 89 days | 1 call per affected rule |

An org with hundreds of functions needs hundreds of calls, which takes a while and uses API credits.

**Permissions:** settings only, no records. Field update actions need `ZohoCRM.settings.automation_actions.READ`, which older connections lack. Connect the org again to add it. Until then the report is incomplete and says why.

## How sure is it?
- **exact:** Zoho's metadata names the field or value.
- **heuristic:** text was matched, as in all Deluge code. Code can build a value at run time, so this can miss references and can also be wrong.

If an area fails to load, can't be read completely, or has a format the tool doesn't know, the report is marked **INCOMPLETE** and names it. Every report also ends with a list of what is never checked, such as validation rules, reports, templates and approval processes. With no findings it says "No references found in the areas checked", and nothing stronger.

## Severity and time
Both come from this table. The severity says what happens if nobody deals with the reference. The minutes are the author's rough estimates, not measurements, and the total is a range, not a quote.

| Reference | hide field | delete field | rename field | change field type | require field | rename picklist value | remove picklist value | Minutes |
|---|---|---|---|---|---|---|---|---|
| Workflow trigger | medium | high | low | high | – | medium | high | 10–20 |
| Workflow condition | medium | high | low | high | – | medium | high | 10–20 |
| Field update action | medium | high | low | high | – | medium | high | 5–15 |
| Field update action that clears the field | – | – | – | – | high | – | – | 5–15 |
| Blueprint state | – | – | – | – | – | medium | high | 20–60 |
| Blueprint built on the field | high | high | low | high | – | – | – | 60–180 |
| Blueprint condition | medium | high | low | high | – | medium | high | 10–20 |
| Blueprint transition input | medium | high | low | high | low | – | – | 10–20 |
| Formula field | low | high | low | high | – | – | – | 10–30 |
| Deluge function | medium | high | low | high | – | medium | high | 30–90 |
| Deluge function (weak match) | low | low | low | low | – | low | medium | 10–30 |
| Deluge function that uses the field | – | – | – | – | – | low | low | 10–20 |
| Deluge function that creates records without the field | – | – | – | – | high | – | – | 30–60 |
| Deluge function that creates records | – | – | – | – | low | – | – | 10–20 |
| Merge field in a workflow action | medium | medium | medium | low | – | – | – | 5–10 |
| Layout | low | low | low | low | low | low | low | 5–10 |

| When a workflow rule is deactivated | Severity | Minutes |
|---|---|---|
| Action that stops | medium | 10–20 |
| Function that nothing else starts | high | 15–45 |
| Automation that reacts to what the rule writes | medium | 10–30 |

Two things change a severity:
- A rule or blueprint that is inactive is **low**. So is a field update that only inactive automation runs, if everything could be read and Zoho doesn't say that something else uses it.
- A name in code that only works with other modules is a weak match.

Recent usage is shown but doesn't change the severity: a rule that runs once a year can still matter.

## Privacy
Function code is read into memory, searched on your machine, and thrown away. Reports and the model get only the matching lines, with comments removed and every quoted text replaced by "…" unless it is a module, field or option name. Names of variables and functions stay readable.

## Known limits
- A report is an ordinary file. The plan shows which report it was checked against, but someone who can edit files on your machine can edit a report too. Run `copilot impact` yourself before you approve something important.
- It finds references, not behaviour. It doesn't simulate what a rule would do.
- Zoho's blueprint samples call Deals `Potentials`. Modules are matched by id first, then by name.
