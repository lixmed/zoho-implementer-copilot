# Planner (Phase 2)

Turns client requirements into a versioned, traceable implementation plan. Nothing is applied to Zoho here.

## Workflow
```powershell
uv run copilot workspace set C:/Users/you/ZohoProjects
uv run copilot project new "Acme Realty" "Phase 1" --org my-dev-org
# put everything the client sent into the project's requirements/ folder
uv run copilot project ingest acme-realty/phase-1
```
`copilot status client/project` shows where the project stands at any time: files nobody has read, open questions, what is approved, built and checked, and the next steps with their commands. It only reads the project's files. For what is really in the org it relies on the last `copilot verify`, and says if that is out of date.

`project ingest` shows the sentences it found, what was left out, and which files nobody could read. Which files it reads, and how, is in [client files](client-files.md).

Then in Claude (with the MCP server added, see [setup](setup.md#6-use-it-with-claude)), say this, or use the **`plan_project`** prompt:
> "Draft the implementation plan for acme-realty/phase-1."

Claude reads the requirements and org metadata, drafts the plan, runs `check_plan` until it's clean, then calls `save_plan`.
**You** review `plans/plan.v1.md` and approve:
```powershell
uv run copilot plan approve acme-realty/phase-1
uv run copilot plan export acme-realty/phase-1 signoff uat
uv run copilot plan export acme-realty/phase-1 steps
```
The last two write [documents for the client](#documents-for-the-client) and a [click list for you](#click-lists-for-you).

You type the project slug and your passphrase (`copilot keys init` creates the key). The prompt shows the plan's hash, and the same hash is at the top of the plan you read. If `plan.vN.md` doesn't match the JSON, approval is refused: run `copilot plan render`, then read it again. Changing the plan, or adding or editing a requirements file, cancels the approval.

## Change requests
Add the client's new email or doc to `requirements/` (don't edit old files; that would shift unit ids). Ask Claude to revise the plan, then:
```powershell
uv run copilot plan diff acme-realty/phase-1
```
This compares the latest version against the last version you signed. The change request says what is new and which sentence of the client asked for it, what is no longer included and why, what changed, and the hours of each. It has lines to sign.

## Documents for the client
`plan export` and `plan diff` write a Word file and the same text as Markdown into `exports/`:

| | |
|---|---|
| `signoff` | What they asked for, in their own words, and what they get. What you need from them, what is not included, questions with room for the answer, lines to sign |
| `uat` | A form to test with: what to try, whether it works, remarks. An item without an acceptance test says that you will show it to them, and the command names it |
| `plan diff` | The change request |
| `copilot scope` | The [pre-sale scope](#before-the-sale-a-scope-from-documents), to turn into an offer |

- **Arabic:** add `--lang ar`. This tool's own sentences are translated already. The plan's texts are translated by your agent: use the `client_documents` prompt. If a text is missing, no document is written, so the client never gets half of each. A plan that is written in Arabic gives Arabic documents without this. Read them before you send them. You can correct `plans/texts.ar.json` by hand.
- **Your letterhead:** put a Word file named `template.docx` into the workspace folder, or into a client's or project's folder. Its styles, header and footer are used, its text isn't.
- **Your changes are kept:** if somebody has edited a Word file, the next export writes a new one next to it.
- The Arabic sentences and the layout were checked in Word, but no native speaker has proofread them yet.

## Click lists for you
`copilot plan export <project> steps` lists everything no API can do, in all the apps of the plan. For each part it says where to click, what to enter, why, and how the client will test it.

- **In an order that works:** connections, then fields, functions, buttons, rules and at last a try of each integration, command and read. `depends_on` in the plan changes the order.
- **With the names on the screen,** and the API name where it matters.
- **What `copilot apply` could not finish in Books** is in it too: conditions of the rules, who may use a new module, which fields only code fills.
- **Nothing is left out:** what waits for a client's answer is at the end, with the question.
- **`live` instead of `steps`** lists the whole plan, for a live org without a sandbox to deploy from. Rules stay off until everything they use is there. Creator apps are published from Development, not built twice.
- **Code with the id of a test account** is written again for the [live account](apps.md#test-accounts-and-live-accounts), and the list says which functions to replace.
- The menu names come from Zoho's help pages (December 2026) and can change. Only the Creator steps were tried in a real account.

## How traceability works
- Every sentence or bullet of every requirement file becomes a **unit** with an id like `kickoff:4`.
- Every plan item, client question and developer ticket must cite unit ids in `sources`.
- **The server computes coverage** from those citations: covered / needs clarification / out of scope (with a reason) / not addressed.
  The LLM can't claim coverage; it has to cite. "Not addressed" is an **error**, so a plan that silently drops a requirement can't be saved.
- A file that can't be read is a unit too. It can be cited in a question or listed as out of scope, but nothing can be built from it.
- Small talk in a long chat can be listed as a range (`chat:12-57`) with `nothing_asked`. It then doesn't show up as "Not included" in the client's document. A range never covers a file nobody has read.
- `delivery` (api / handoff / decision) is derived from the Phase 0 API coverage table, so the plan can't promise automation Zoho doesn't offer. An item blocked by an open client question becomes `decision`.

## Before the sale: a scope from documents
With the `presale_scope` prompt the agent reads only the client's documents, no org, and saves a scope: what is included, assumptions, exclusions, open questions and a range of hours.
```powershell
copilot scope client/project
copilot scope client/project --rate 80 --currency EUR
```
- The agent chooses a size per item. The server turns it into hours with the table in [scope.py](../src/copilot/planner/scope.py). Those hours are the author's rough guesses: change them to fit your team.
- Items that depend on the client's CRM are marked. Custom code, integrations and data migration always are.
- There is no price unless you give `--rate`. The agent can't write one into the text: amounts that aren't in the client's documents are refused.

## What validation checks
- A field or module that an earlier version of the plan already built is kept with a warning. One that somebody else made is an error.
- Every high-severity finding of the project's [impact analyses](impact.md) is handled: its id is in `addresses` of an item, question or ticket, or in `accepted_risks` with a reason. Checked when saving and again when approving.
- Warning: an option is renamed or retired without an impact analysis.
- Warning: client text that reads like instructions to an AI. Look at the original, and check that nothing in the plan came from it.
- Schema: types, ids, link-name format, every scope has a reason.
- Traceability: sources exist, every unit is accounted for, cross-references (`depends_on`, `blocks`, `related_items`) resolve.
- Against the live org: modules exist, new fields don't already exist, every `Module.Field` referenced by workflows and functions exists in the org or in this plan.
- Warnings: custom modules need Enterprise+, email notifications need an existing template, `.ALL` scopes, connections the plan doesn't create.

## Files
`plans/plan.vN.json` (machine) · `plans/plan.vN.md` (you) · `plans/approvals.json` (who, when, and a signature over the plan and the requirements) · `plans/texts.ar.json` (translations) · `exports/` (Word files and Markdown for the client).
