# Change-impact analysis

A client writes: *"Please remove the Negotiation stage from deals."* Before anyone touches it, this shows what in the org depends on that stage, including things nobody remembers.

**Status:** CRM changes are tested only against a fake Zoho built from the v8 docs. Creator changes are tested on an invented export, and the reader was tried on published exports. Changes in Books, Inventory, People and other apps are tested with invented setups. None of it has run on a real org yet.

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

**Kinds in CRM:** `hide_field`, `delete_field`, `rename_field`, `change_field_type`, `require_field`, `rename_picklist_value`, `remove_picklist_value`, `deactivate_workflow`.

**Names:** a name counts only if it is the same apart from case, spaces and punctuation, and fits one thing. "Negotiation" doesn't silently become "Negotiation/Review". You get the candidates and a question for the client instead.

## Changes in a Creator app
The same check works for a change that starts in Zoho Creator. It follows names through linked forms, so `input.Customer.Email` in a workflow of Orders counts as a use of Customers.Email, and a field called Status on another form doesn't count.
```powershell
copilot impact acme/crm --creator-app "Service Desk" --kind delete_field --module Orders --field Status --sources mail:1
copilot impact acme/crm --creator-app "Service Desk" --kind delete_form --module Customers --sources mail:1
```
`--module` is the form. For the rows of a subform it is `Orders.Items`. Two more kinds work only here: `delete_form`, and `delete_report` with `--report`. No CRM org is needed.

**First export the app:** in Creator, Settings > Application IDE > Export, and put the `.ds` file into the project's `apps` folder. Creator has no API for reports' content, workflows, scripts and pages, so this file is the only source. Without it the report is **INCOMPLETE** and shows only the lookups that a connection can see.

| Read from | What |
|---|---|
| Exported file | forms, subforms, lookups with what they show and which records they offer, formulas, default options, report columns, conditions, grouping and buttons, workflows, field rules, schedules, approvals, merge fields in mails, functions, pages, permission sets |
| Creator connection (optional) | forms and fields as they are now, and lookups from other Creator apps. If the app has a form or field that the file lacks, the report asks for a new export |
| CRM and Books functions (if linked), other exported Creator apps | code that uses this app through Creator's API |

**The file's layout isn't documented by Zoho.** The reader was written from exports that people have published, and tried on eight of them (up to 16 forms). There, more than 99% of the places in reports, workflows and functions that name a field end up in a finding for some form. That shows little is skipped. Whether each one went to the right form was only checked by reading a sample. A part it doesn't know is named in the report and searched only for the name. It has not been tried on a client's app yet.

What a name in a script belongs to is worked out from the code: `rec = Orders[...]` makes `rec.Status` a field of Orders. If that can't be told, for example for a value handed to a function, the finding is a weak match.

## Changes in Books, Inventory, People and other apps
The same check for a change in any other connected app. A typical case: somebody makes a field required on invoices, and the integration that creates invoices from CRM stops working.
```powershell
copilot impact acme/crm --app books --kind require_field --module Invoices --field "PO Number" --sources mail:1
copilot impact acme/crm --app people --kind delete_form --module Asset --sources mail:1
```
`--app` is a name from `copilot app-profile list`. `--module` is the module or form, as people call it or as code does. `delete_form` also works for a custom module. `deactivate_workflow` isn't available for these apps, because they show at most a workflow's name.

| Read from | What |
|---|---|
| The app's connection | modules, forms and fields. People: which form a lookup points to and which field it shows. Books: options of custom fields, functions |
| CRM and Books functions, exported Creator apps (workflows, functions, pages, and the forms of older exports) | code that uses the module, by task or by URL. A Books custom field counts under its API name, its id and its label |
| This project's own files | functions it wrote for apps that have no API to read them back, as last saved |
| Zoho's API docs | the fields that Books and Inventory come with, because their settings list only custom fields |

- **Not connected:** the names are taken as written, the report is **INCOMPLETE** and says so. The same goes for the options of apps other than Books, which this tool doesn't read.
- **To look at by hand:** Books workflows, webhooks and buttons on the module are listed by name, because the API gives nothing more.

## Integrations of the plan
Every report, also for CRM and Creator, includes what the project's plan has: integrations, commands to another app, reads from one, the rules that start them, and lookups of new forms. The mapping says exactly what is read, filled, searched by and used to keep ids, on both sides, for lines and looked-up records too, so this is not guessed from code. The approved plan counts because it may be running, and the newest plan counts because it may be built next.

## What is read in CRM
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
- **exact:** Zoho's metadata, the exported app or the plan names the field or value.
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

For a change in a Creator app:

| Reference | hide field | delete field | rename field | change field type | require field | rename picklist value | remove picklist value | delete form | delete report | Minutes |
|---|---|---|---|---|---|---|---|---|---|---|
| Lookup or subform in another form | – | – | – | – | – | – | – | high | – | 30–90 |
| Lookup that shows the field | low | high | – | medium | – | – | – | high | – | 5–15 |
| Lookup that filters by the field | medium | high | low | high | – | medium | high | high | – | 5–15 |
| Two-way lookup | – | high | – | high | – | – | – | – | – | 15–45 |
| Formula field | low | high | low | high | – | medium | high | high | – | 10–30 |
| Default value of the field | – | – | – | – | – | medium | high | – | – | 2–5 |
| Report on the form | – | – | – | – | – | – | – | high | – | 15–45 |
| Report condition | medium | high | low | high | – | medium | high | high | – | 10–20 |
| Report column | low | medium | low | low | – | – | – | medium | – | 5–10 |
| Report grouping, sorting or filter | low | medium | low | medium | – | – | – | medium | – | 5–10 |
| Workflow of the form | – | – | – | – | – | – | – | medium | – | 10–30 |
| Workflow trigger | medium | high | low | high | – | – | – | high | – | 10–20 |
| Workflow condition | medium | high | low | high | – | medium | high | high | – | 10–20 |
| Workflow step that uses the field | medium | high | low | high | – | medium | high | high | – | 5–15 |
| Field rule that hides or locks the field | – | – | – | – | high | – | – | – | – | 5–15 |
| Option next to the field | – | – | – | – | – | low | medium | – | – | 5–15 |
| Script | medium | high | low | high | – | medium | high | high | high | 30–90 |
| Script (weak match) | low | low | low | low | – | low | medium | low | medium | 10–30 |
| Script that uses the field | – | – | – | – | – | low | low | – | – | 10–20 |
| Script that adds records without the field | – | – | – | – | high | – | – | – | – | 15–45 |
| Page | medium | medium | low | medium | – | low | medium | medium | medium | 15–45 |
| Code that uses it through the API | medium | high | low | high | – | medium | high | high | high | 30–90 |
| Code that uses the form through the API | low | low | low | low | – | low | low | – | low | 10–20 |
| Code that adds records through the API without the field | – | – | – | – | high | – | – | – | – | 30–60 |
| Permission set | low | low | low | low | – | – | – | low | low | 2–5 |
| Part of the export this tool doesn't know | low | medium | low | medium | low | low | medium | medium | medium | 10–30 |

| When a workflow is deactivated | Severity | Minutes |
|---|---|---|
| Button in a report | medium | 5–10 |
| Function it runs | medium | 10–30 |
| Reads what the workflow writes | medium | 10–30 |

For a change in Books, Inventory, People or another app:

| Reference | hide field | delete field | rename field | change field type | require field | rename picklist value | remove picklist value | delete form | Minutes |
|---|---|---|---|---|---|---|---|---|---|
| Function inside the app | medium | high | low | high | – | medium | high | high | 30–90 |
| Function that uses the field | – | – | – | – | – | low | low | – | 10–20 |
| Code in another app that uses it | medium | high | low | high | – | medium | high | high | 30–90 |
| Code in another app that uses the module | low | low | low | low | – | low | low | – | 10–20 |
| Code that finds the field by its label | – | – | high | – | – | – | – | – | 15–45 |
| Code that adds records without the field | – | – | – | – | high | – | – | – | 30–60 |
| Lookup in another form | – | – | – | – | – | – | – | high | 30–90 |
| Lookup that shows the field | low | high | – | medium | – | – | – | – | 5–15 |

For what the plan has, in whichever app the change is. A command to another app and a read from one count as integrations:

| Reference | hide field | delete field | rename field | change field type | require field | rename picklist value | remove picklist value | delete form | delete report | Minutes |
|---|---|---|---|---|---|---|---|---|---|---|
| Integration in the plan | medium | high | low | high | – | – | – | high | high | 15–45 |
| Integration that creates records without the field | – | – | – | – | high | – | – | – | – | 10–30 |
| Integration that writes the option | – | – | – | – | – | medium | high | – | – | 5–15 |
| Integration that copies the option | – | – | – | – | – | medium | low | – | – | 5–15 |
| Integration that may start with it | low | medium | low | medium | – | medium | medium | – | – | 10–20 |
| Rule in the plan | medium | high | low | high | – | medium | high | high | – | 10–20 |
| Lookup in the plan | low | high | low | medium | – | – | – | high | – | 10–20 |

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
