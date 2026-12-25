# Zoho Implementer Copilot

[![ci](https://github.com/lixmed/zoho-implementer-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/lixmed/zoho-implementer-copilot/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.12%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)

**"Please remove the Negotiation stage." What breaks? This local AI copilot for Zoho partners finds what depends on it, turns the request into a plan, and applies it to a sandbox only after a human signs.**

A small request can break a live CRM: a workflow that waits for that stage, a blueprint step, a commission rate buried in a Deluge function. This tool reads the org's setup (never its records), lists what it finds with evidence, and says what it could not check. A plan that ignores a serious finding can't be saved.

The same goes for new work. Clients send requirements as emails, Word docs and meeting notes. An implementer turns them into fields, layouts, workflows, Deluge functions, connections and developer tickets, usually by hand and usually with gaps. This tool does that work *with* the implementer: an AI agent plans and writes the code, and a local server enforces the rules that keep client orgs safe.

```powershell
uv tool install git+https://github.com/lixmed/zoho-implementer-copilot
copilot demo
```
`copilot demo` runs the whole workflow in under ten seconds against a built-in fake Zoho, so **no Zoho account is needed**.

---

## What it does

```mermaid
flowchart LR
    R["Whatever the client sent<br/>mails, Word, Excel, PDF,<br/>WhatsApp chats"] --> P["Plan<br/>every item cites the<br/>client's sentence"]
    O[("Client org<br/>metadata only")] --> P
    P --> A{"You approve<br/>(signed with your passphrase)"}
    A --> D["Deluge<br/>live docs + static checks"]
    A --> B["Builder<br/>fields, layouts, workflows"]
    D --> T["Test loop<br/>in the sandbox"]
    B --> S[("Sandbox<br/>preview, apply, rollback")]
    T --> S
    A --> H["Handoff pack<br/>sign-off, UAT,<br/>click-by-click steps"]
    P -.client changes their mind.-> C["Change request<br/>diff + effort delta"]
```

1. **See what a change would break.** Asked to remove, rename or hide something, it follows references through workflow rules, field updates, blueprints, layouts, formulas and Deluge code. In a Creator app it follows them across linked forms, subforms, reports, workflows, scripts and pages, from the app's export. A change in Books, Inventory, People or another app is followed into the code and integrations that use it. Code finds them and sets the severity from a published table. The AI only explains them. → [impact analysis](docs/impact.md)
2. **Read what clients really send.** Mails with attachments (also Outlook's), Word, Excel, PowerPoint, PDF, WhatsApp exports and meeting transcripts, in English and Arabic. A photo, a voice message or a scan can't be read, so it is named, and the plan has to say what happens with it. → [client files](docs/client-files.md)
3. **Plan with traceability.** Requirements are split into addressable sentences, and every plan item must cite the ones it comes from. The server *computes* coverage, and a plan that silently drops a requirement can't be saved. → [planner](docs/planner.md)
4. **Validate against the real org.** Field and module names are checked against live metadata, so a workflow on a made-up field is an error, not a surprise in production.
5. **Write Deluge with live docs.** The agent looks up the exact syntax in Zoho's official docs for each app, ranked locally so queries never leave the machine. Static checks block hard-coded secrets, missing connections and unknown fields. → [deluge](docs/deluge.md)
6. **Apply as a change set.** It previews every API call and its credits, applies after you confirm and enter your passphrase, stops at the first failure, and rolls back softly (hide or deactivate, never delete data). → [builder](docs/builder.md)
7. **Prove it.** `copilot verify` compares the org with the approved plan and gives each requirement a status with evidence. Handoff items stay open until you sign for them. `copilot drift` shows what changed since, and which requirements it touches. → [verify](docs/verify.md)
8. **Test in the sandbox.** Automation logic is written as a testable core function. Fake test records are created, checked and always cleaned up. The agent fixes failures, and you confirm each re-push. → [test loop](docs/test-loop.md)
9. **See how the apps work together.** `copilot overview` puts it on one page: which function or script passes data to which app, what starts it, what is planned, which names in the code are wrong, and what no API shows. → [overview](docs/apps.md#how-the-apps-work-together-on-one-page)
10. **Build inside other Zoho apps.** For example a new Creator app that copies the employees from People every night and books approved leaves there. Or a custom module in Books with lookups, whose rules create invoices, update customers and void what has ended. The Creator app comes as a file to import, Books is built through its API with every rule switched off. → [new Creator app](docs/apps.md#a-new-creator-app-that-works-with-people), [Books module](docs/apps.md#a-custom-module-in-books)
11. **Work across Zoho apps.** One plan can cover CRM, Books, Creator, People, Desk, Recruit, Inventory, Bigin, and any other Zoho app you describe in a small file. Integrations between them create or update records, look up the customer and the items, and copy the lines of an order. They are checked on both sides, and their Deluge is generated. Where Zoho has no API for building, an AI agent can do the approved steps in your browser, in a development or test account, after you start a session. You publish. It also works for clients without Zoho CRM. → [apps](docs/apps.md), [browser builds](docs/browser-build.md)
12. **Hand off the rest.** What Zoho has no API for (connections, validation rules, blueprints…) becomes a click list: where to click, what to enter, in an order that works. A second one covers going live, with the ids of the live accounts already in the code. → [click lists](docs/planner.md#click-lists-for-you)
13. **Write to the client.** The scope to sign, a test script and change requests come as Word files, in English or Arabic, with your letterhead. They quote the client's own sentences and say what each one gets. → [documents](docs/planner.md#documents-for-the-client)

## Safety model: rules in the server, not in the prompt

| Risk | What stops it |
|---|---|
| The AI reads customer data | Planning requests **no record permissions at all**: metadata only. Users are masked with an allowlist. Contact details in requirements are masked, people in a chat become "person 1", and the rows of a customer list are not shown. |
| The AI changes the org on its own | There are **no write, approve, push or apply tools over MCP**, and the MCP server only has a read-only token. Approving and writing are CLI commands that need **a passphrase only you know**, typed at a real console. An agent with a shell can't pipe its way through. [What this doesn't protect against](docs/security-model.md#residual-risk). |
| Forged approval, or a plan edited afterwards | An approval is a digital signature over the plan and the client's requirements. If either changes, it no longer counts. |
| Writing to production | A live org can only be connected read-only. Writes are refused outside developer, sandbox or test orgs. The environment is detected from Zoho's own response, and a mismatch revokes the token. |
| Losing data on undo | Soft rollback by default. You see every step first. A hard delete names each deletion and needs a typed `DELETE`, and cancelling changes nothing. |
| Text in a client's document that is aimed at the AI | It is passed on as labelled data, and you are shown text that reads like instructions. That is a hint, not a guarantee. The real protection is that the AI has nothing to approve or write with. |
| Stolen tokens | Refresh tokens live only in the OS keychain. The one that can write is separate, and encrypted with your passphrase. PKCE plus a state check, and the Zoho data-centre host is checked against an allowlist before any secret is sent. |
| No paper trail | Append-only SQLite audit log (UPDATE and DELETE blocked by triggers) with before/after for every write. |

Full write-up: [docs/security-model.md](docs/security-model.md)

## Architecture

```mermaid
flowchart TB
    subgraph Agent["AI agent (Claude Code / any MCP client)"]
        LLM["drafts plans, writes Deluge,<br/>fixes failing tests"]
    end
    subgraph Local["Local MCP server (this repo, runs on your machine)"]
        direction LR
        RT["Read tools<br/>metadata only"]
        PT["Planner tools<br/>validate, save (local files)"]
        DT["Deluge tools<br/>docs, checks, save"]
    end
    subgraph CLI["CLI: human-only actions"]
        direction LR
        AP["approve"] --- PU["push"] --- AY["apply / rollback"] --- TL["test loop"]
    end
    KC[("OS keychain")]
    AU[("Audit log")]
    Z["Zoho APIs<br/>(per org, per data centre)"]
    LLM <--> Local
    Local -- "GET only" --> Z
    CLI -- "write client: refuses production, audited" --> Z
    CLI --> AU
    Local --- KC
    CLI --- KC
```

## Engineering decisions
Each one is an ADR with the options considered:
[agent client](docs/decisions/0001-agent-client.md) ·
[OAuth flow](docs/decisions/0002-oauth-flow.md) ·
[tooling & secrets](docs/decisions/0003-tooling-and-secrets.md) ·
[planner](docs/decisions/0004-planner-design.md) ·
[Deluge generation](docs/decisions/0005-deluge-generation.md) ·
[builder](docs/decisions/0006-builder.md) ·
[test loop](docs/decisions/0007-test-loop.md) ·
[signed human approval](docs/decisions/0008-signed-human-approval.md)

The API research that shaped all of it: [docs/zoho-api-coverage.md](docs/zoho-api-coverage.md).

## Verified against a real Zoho org, and what's pending

| Area | Status |
|---|---|
| OAuth with PKCE, localhost redirect, all data centres | ✅ real org. Found and fixed a Zoho quirk: PKCE verifiers containing `.` or `~` intermittently fail. |
| Free/trial org detection (reports itself as "production") | ✅ real org. Accepted as `test` only if unpaid and you type its id. |
| All 11 metadata read tools | ✅ real org |
| Other Zoho apps: reading, overview, integrations, Books building, browser builds | ⏳ tested against fakes built from Zoho's docs. Creator functions and form workflows were also built and run in a real account, in the browser |
| New Creator apps as a file, custom modules and workflow rules in Books, commands to People and Books | ⏳ played from start to finish on fakes. No generated app file has been imported into a real Creator yet |
| Change-impact analysis, delivery check, drift | ⏳ tested against a fake built from Zoho's docs. [How to test it for real](docs/real-org-test.md) |
| Deluge function create via API | ⏳ the free tier has no custom functions; waiting for a paid sandbox |
| Read-only connection to a production org | ⏳ tested against a fake |
| Separate read and write consents, signed approvals | ⏳ tested against a fake; the two-consent connect has not been run on a real org |
| Builder writes, test loop execution | ⏳ tested against a stateful fake built from Zoho's doc samples; inferred details listed in the docs |

## Quick start (real org)
```powershell
uv tool install git+https://github.com/lixmed/zoho-implementer-copilot
copilot doctor
copilot client set --dc us
copilot connect --name "My Dev Org" --env developer
```
`copilot status` shows where every client project stands, and the next step for each.

Then add it to Claude Code (in the desktop app, [without that command](docs/setup.md#6-use-it-with-claude)):
```powershell
claude mcp add zoho-copilot -- copilot serve
```
and say in plain words what you want: *"Plan acme-realty/phase-1."*

Step-by-step guide: [docs/setup.md](docs/setup.md). Testing for free: [docs/testing.md](docs/testing.md).

## Status
| Phase | | |
|---|---|---|
| 0 | Zoho API coverage research | ✅ |
| 1 | OAuth, keychain, read-only MCP tools | ✅ |
| 2 | Planner: traceability, change requests, sign-off and UAT | ✅ |
| 3 | Deluge generation: live docs, static checks, gated push | ✅ (push: fake only) |
| 4 | Builder: change sets, soft rollback | ✅ (fake only) |
| 5 | Deluge test loop | ✅ (fake only) |
| 8 | One-command install, offline demo, docs | ✅ |
| – | Change-impact analysis in CRM | ✅ (fake only) |
| – | Change-impact analysis in Creator apps with several forms | ✅ (invented app; the reader was also tried on published exports) |
| – | Change-impact analysis in Books, Inventory, People and other apps, and for planned integrations | ✅ (fake only) |
| 6 | Evaluation: [engine numbers](docs/evals.md) in CI, model evals opt-in | engine ✅, model evals not run yet |
| – | Proof of delivery, drift, pre-sale scope | ✅ (fake only) |
| – | Overview of all apps, projects without CRM, live ids in the code | ✅ (fake only) |
| – | New Creator apps, Books custom modules with rules, commands and reads between apps | ✅ (fake only) |
| 7 | Read-only production connections ✅, credit budgets | partly |

**Tests:** 1100+ tests including a full end-to-end "story" (connect → plan → approve → Deluge → test loop → apply → rollback → change request → revoke). They run on Windows and Linux in CI.

**Stack:** Python 3.12 · MCP Python SDK 2.x · httpx · pydantic · keyring · SQLite · pytest + respx · ruff · uv · GitHub Actions.

## License
MIT
