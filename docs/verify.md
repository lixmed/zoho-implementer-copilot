# Proof of delivery and drift

Both commands only read. Tested on a fake Zoho only.

## `copilot verify client/project`
Compares the org with the approved plan and writes a report per requirement (`verify/verify.vN.md`), with the evidence. `--live` checks the production org instead, for example after the sandbox was deployed. It also compares the linked live accounts of the other apps, and expects their ids in the code. Without a CRM org, only the other apps are compared.

| Status | Meaning |
|---|---|
| **test passed** | the function in the org has the saved code, and that code passed its tests in this org |
| **verified in the org** | read from the org and equal to the plan |
| **needs manual confirmation** | no API, not readable, custom work in a ticket, or waiting on the client |
| **confirmed by hand** | you checked it and signed for it |
| **different** | it exists, but not as approved. The report says what differs |
| **missing** | it isn't there |
| **open question**, **out of scope** | nothing was built for it, on purpose |

A requirement is only as done as its least finished part.

**Handoff items are never marked as done by the tool.** Check them in Zoho, then:
```powershell
copilot verify client/project --confirm P-007 --note "rule is active, tried it with -1"
```
This asks for your passphrase and signs the confirmation. It stops counting if the item changes in a later plan, and an edited confirmation is ignored. An automatic result can't be overruled this way.

**What is compared:** fields (type, label, options, lookup, place on the layout, required), options added, renamed or retired, modules (labels), workflow rules (module, trigger, conditions, actions, on or off), function code. **Not compared:** due date and priority of a task, field length, permissions.

**In the other apps:** forms and modules with their fields, lists, functions, and what starts them.
- **Creator** shows forms and fields through its API. Functions, workflows, schedules, buttons and locked fields are compared with an export of the app in the project's `apps` folder. Without one they need your confirmation.
- **Books** shows that a rule exists and whether it is switched on, but not its conditions or what it runs. So a rule is never "verified": try it once and sign for it.

The exit code is 0 if nothing is missing or different and everything could be read, otherwise 3.

## `copilot drift client/project`
Shows what changed in the org since the last `verify`: added, removed and changed fields, layouts, rules, field updates, blueprints and functions. For each change it names the plan items, requirements and impact findings it touches. If the project's impact analyses were made on the same org, they are repeated, and new or vanished findings are listed.

- The saved state (`verify/state.<org>.json`) holds setup only. Function code is stored as a hash, so drift can say that code changed, but not what.
- Fields and layouts are compared for the modules in the plan and the impact analyses. Rules, blueprints and functions are compared for the whole org.
- An area that couldn't be read is listed under "Not compared". It never counts as "no change".
- The exit code is 0 for no difference and 3 for changes or unread areas, so it can run on a schedule.
