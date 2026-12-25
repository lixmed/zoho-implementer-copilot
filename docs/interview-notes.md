# Interview Notes

## Phase 0: API coverage check

**Q: Why did you check API coverage before writing any code?**
Because the architecture depends on it. If functions couldn't be deployed via API, the "debug loop" would be copy-paste only. If connections could be created via API, the security model would change. Checking first told me the real split: fields, layouts, workflows and function code are automatable. Connections, validation rules, blueprints and buttons are UI-only. So the "handoff pack" is a core feature, not a fallback.

**Q: Zoho already has an MCP server that can create fields and workflows. Why build this?**
Zoho MCP gives an agent tools to act on an org. This project adds requirements traceability, impact analysis, a signed human approval, and verification around the change. Zoho also records activity through its MCP servers in its own logs. My log is different in one way: each write is tied to the approved plan version, with the values before and after. I call the REST API directly so that every write passes through that approval and log.

**Q: How do you keep customer PII away from the LLM?**
First at the OAuth level: the planner requests only `ZohoCRM.settings.*.READ` and `ZohoCRM.users.READ`, never `ZohoCRM.modules.*`, so it *cannot* read records. Second, user names and emails from `/users` are masked before they reach the model. Record scopes are requested only on the sandbox org, for behavior tests that use fake data.

**Q: What stops the agent from deleting a field in production?**
Production orgs can only be connected read-only, and the write client refuses them. On a sandbox, only `rollback --hard` deletes fields, and it needs a typed `DELETE` plus my passphrase. The tool can't check whether a field holds data, because it deliberately has no permission to read records, so the prompt warns that all data in the field is lost.

**Q: How does your tool relate to Zoho's own MCP servers?**
They do different jobs. Zoho MCP gives an agent tools to act on an org. This project adds requirements traceability, impact analysis, a signed human approval, and verification around the change. Traceability means every plan item links back to the exact sentence in the client's requirements, so there's a coverage matrix showing nothing was missed and nothing was invented. When the client changes their mind, the tool diffs the new plan against the approved version and estimates each change, so scope creep is visible and billable. It also generates the client sign-off doc and the UAT script from the same plan. And because the eval suite scores "requirements not addressed" and "items with no source", traceability doubles as a hallucination check.

**Q: How does the tool handle Zoho's data centres?**
It never hardcodes the API URL. Authorization starts at accounts.zoho.com. The callback says which accounts server the user belongs to, and the token response returns `api_domain`. Both are stored per org profile.

## Change-impact analysis

**Q: What is the hardest question your tool answers?**
"What breaks if we remove this stage?" It builds a graph from workflow rules, field updates, blueprints, layouts and Deluge code, and follows it back from the thing that changes. In the demo, a commission function pays a higher rate during Negotiation, and nothing in its name says so.

**Q: Why not just let the model read the metadata and answer?**
Because you couldn't check it. A model can miss a rule or invent one, and a different run can give a different answer. Here the model only translates the request and explains the result. Code finds the references, sets the severity from a published table, and refuses a plan that leaves a high one unanswered.

**Q: How do you avoid false confidence?**
It never says "safe". Anything that fails to load, or that has a format I don't know, makes the report incomplete. Matches in code are marked as heuristic. And every report lists what isn't checked at all.

**Q: How good is it?**
On 27 small fake orgs, every reference in Zoho's metadata was found. References in code depend on matching text: one built at run time was missed, and two reported ones were about another module. [docs/evals.md](evals.md) has the tables and the failures. I wrote both the engine and the cases, so a real org is the test that counts.

**Q: How do you prove the work was delivered?**
`copilot verify` reads the org again and compares it with the approved plan, requirement by requirement. What has no API stays open until I confirm it with my passphrase. Writing it paid off immediately: it found that my own Builder switched off a new option when the same plan retired another one.

**Q: Can it build across Zoho apps?**
Where Zoho allows it. One plan covers CRM, Books, Creator and People, and one approval covers it all. CRM and Books are built through the API, Books only in organizations I mark as test orgs: custom modules, lookups, functions and workflow rules, which stay switched off. A new Creator app comes as a file to import, with its forms, code and workflows. Everything else becomes exact steps and the Deluge to paste, and `verify` checks what is really there. I'd rather say "no API, here are the steps" than fake it.

**Q: Give me an example of something hard.**
A leave app in Creator. It copies the employees from People every night, and an approved request becomes a leave in People, once, even if somebody saves the record twice. If People refuses, the request says why. The tool writes the app and the code from the plan, and my tests play that app from its file. The open point: the file format isn't documented, so the first real import is still to be tried.

**Q: How do you support a Zoho app you have never seen?**
As data, not code. A profile says where the app lists its fields, which read-only permissions that needs, and how Deluge addresses it. The reader, the link checks, the planner and the integration generator all work from it. A profile can't widen access: only GET, only Zoho hosts, only the paths it names.

**Q: How do you build where Zoho has no API?**
An agent does it in the browser, in a development environment, after I start a signed session for the approved plan. It has to read saved code back, and the tool compares it. I'm open about the weak spot: the agent uses my login, so the rules in the browser are instructions, not enforcement. That is why publishing stays with me and `verify` reads the result from Zoho.

**Q: Clients link CRM with Creator and Books. Does it understand that?**
It reads Creator's and Books' setup, read-only, and finds the links in the Deluge code of all three apps. A CRM function writing to a Creator form gets checked against that form's real fields, including required ones. Creator has no API for its scripts, so it reads the app's exported file instead, and says how old that file is. Built-in syncs have no API at all, and every report says that it didn't see them.

**Q: Someone takes over a client from a colleague. What do they get?**
`copilot overview` writes one page: which function, script or webhook passes data to which app, what starts it, what is planned, and which names in the code are wrong. It says what it can't know, too. For example, Zoho lists the workflows in Books, but not which function each one runs, so the page names the possible ones instead of picking one.

**Q: What usually goes wrong when a tested integration goes live?**
The id of the Books organization is written in the code. You test against a test organization, deploy the sandbox, and the live CRM keeps writing to the test one. My tool finds such ids, writes the live version of the code, and lists what to replace after the deploy. `verify --live` then expects the live id.

**Q: Does it need Zoho CRM?**
No. A project can be only Books and Creator, for example. That took some work, because everything was first built around a CRM org.

## Phase 8: Packaging and demo

**Q: How would I try your project without a Zoho account?**
`uv tool install git+https://github.com/...` then `copilot demo`. The demo runs the real code (ingestion, validation, approval, exports, Deluge checks, Builder apply and rollback, change request) against a stateful fake Zoho that ships in the package, through an in-process HTTP transport. It runs in a throwaway folder with an in-memory keychain, and a test proves it puts the real environment back afterwards.

**Q: Why not just record a video?**
A video shows it worked once on my machine. A command shows it works on yours, and the same fake backs the test suite, so the demo can't silently rot. (A short screen recording of the demo is still a nice README touch.)

**Q: How did you make sure the one-command install actually works?**
I installed it from GitHub into an isolated tool folder and ran `copilot --version` and `copilot demo` from there, not from my dev checkout. `copilot doctor` checks a user's setup (Python, keychain backend, API client, orgs, workspace, MCP server) without calling Zoho.

## Phase 5: Deluge test loop

**Q: How do you test Deluge automatically when automation functions only run from workflows?**
I changed how the code is shaped. The agent writes all logic in a standalone `<name>_core(record_id)` function that I can call over the API, and the automation function is a one-line wrapper that calls it. A test creates a fake record (with automation switched off for that insert), runs the core on it, reads back only the fields the test checks, compares, and always deletes the record. No workflow wiring is needed to get real execution in the org.

**Q: What does the "loop" automate, and what stays human?**
It automates everything except the decision to write. Tests run, and failures go to the agent as structured problems ("record.Lead_Source = None, expected 'Referral'"). The agent saves a fix, the loop notices the code changed, shows me the diff, and re-pushes only when I type the function name. Then it re-runs. I detect the fix by comparing code hashes, not file timestamps. My first version used timestamps and missed a fix saved while tests were still running; a test caught that race.

**Q: The execute API's scope isn't documented. What did you do?**
I didn't pretend it was. The tool requests the likely scope behind a flag, and if Zoho refuses it, it falls back to the function's API-key URL. You paste that once, and it's stored encrypted in the keychain and only accepted if it's that function's execute URL on that org's own API host. The unverified parts are listed in the docs, waiting for the sandbox run.

**Q: What metric comes out of this?**
Per function: how many test runs and code versions it took, and whether the first placement passed. Rolled up, that's the "functions passing on first placement" rate, which goes straight into the evaluation suite.

## Phase 4: Builder

**Q: How do you apply a plan to Zoho safely?**
The approved plan and the live org metadata are turned into a *change set*: an ordered list of operations, each with its exact API request and what it takes to undo it. You see that list, with API credits, before anything happens, and you type the project slug and your passphrase to apply. Operations run in dependency order: fields before the layouts that place them, actions before the workflow rules that reference them. Ids that don't exist yet are placeholders, resolved as each step returns.

**Q: What happens if step 4 of 7 fails?**
It stops. Steps 5 to 7 are marked not-run, the state is saved, and I'm offered a rollback of steps 1 to 3. I chose stop-and-ask over auto-rollback because a rollback can fail too, and a human should see the situation first.

**Q: Why is rollback "soft"?**
Deleting a Zoho field deletes every value in it, and my tool deliberately has no permission to read records, so it can't know whether someone already typed data in. Soft rollback hides fields (moves them to Unused Items), restores picklists and layout positions from the snapshot, and deactivates workflow rules. Everything stays recoverable. Hard delete exists, but only behind a second typed confirmation that spells out the data loss.

**Q: Isn't it risky to let an LLM build workflows?**
The LLM never builds them directly. It writes a plan, and the plan only becomes API calls if it has *structured* conditions and actions whose request formats I verified from Zoho's docs. Free-text criteria, email notifications (they need a template) and webhooks stay manual handoff steps, and the validator tells the agent exactly why. Every write is audited, and the whole thing is idempotent: running apply twice skips what's already there.

**Q: How do you know your Zoho payloads are right without a paid org?**
Every request shape comes from a v8 doc sample, and I list the few that are inferred. The tests run against a stateful fake Zoho: creating a field really makes it appear in later reads, layout patches move fields, and rules switch on and off. So apply → diff → rollback is tested end to end. The final check is the company sandbox.

## Testing against real Zoho (what the docs didn't tell me)

**Q: What did you learn testing against a real org?**
Three things the docs didn't say. First, Zoho's token endpoint intermittently rejected my PKCE verifiers with a generic HTML error page. The verifiers were valid per the RFC, but they contained `.` and `~`. Switching to base64url characters fixed it. I only found that by making the error message show Zoho's actual page text. Second, a free trial org reports itself as *production*, so my environment safety check refused it, correctly. Instead of weakening the check, I added a `test` environment that's only accepted if Zoho says the license is unpaid *and* the user types the org id. Third, the documented "create function" API returned INVALID_REQUEST on that org even with a request matching the doc sample, while reads on the same path worked. So API push is best-effort, and the paste-from-handoff path is the reliable one. That's exactly why the design never depended on it.

**Q: How did you debug without making a mess in the client's org?**
It was my own trial org with fake data. Every write attempt, including the failed ones, is in the append-only audit log. When the create API failed, I tried one controlled variant (code as a file instead of inline), audited, and then stopped instead of hammering a production API.

## Phase 3: Deluge generation

**Q: How do you make generated Deluge use real functions and real field names?**
Two sources of truth, both outside the model. First, a function brief built from the org's live metadata plus the fields the plan creates. The model gets the exact api_names and nothing else. Second, live lookups in Zoho's official docs for every task it uses, scoped to the app, because Deluge differs between CRM, Books and Creator. Then static checks verify the code against those same names before anything leaves the laptop.

**Q: Why search docs live instead of building a vector database?**
The user's call, and it fits: Deluge docs change and differ per app, and a stale index produces confidently wrong code. I didn't want a search API key or to send queries out, so the tool downloads Zoho's public per-app task index and ranks it locally. The query never leaves the machine, only public doc pages are fetched, and fetches are restricted to an allowlist of zoho.com paths (redirects included).

**Q: What do your static checks catch?**
Wrong declaration or return type for the category, unbalanced brackets, hard-coded tokens and keys, `invokeurl` without a connection or with an undeclared one, modules and fields that don't exist, hard-coded record ids (they break when you move from sandbox to production), missing null checks, and missing logging. Errors block saving and pushing. Zoho's compiler is still the final judge, and its line and position come back to the agent.

**Q: The tool writes to Zoho now. What stops it doing damage?**
Six gates: there's no push tool in MCP, so a human runs the CLI. The plan must carry my signature and be unchanged since. The org must be developer or sandbox. Write scopes are opt-in and limited to creating and updating functions. Static checks must be clean. And I type the function name and my passphrase, which unlocks the write token. The write client is a separate class that refuses production, and every call lands in an append-only SQLite audit log with before and after. The function is saved but never attached to a workflow, so it can't run on records until someone approves that separately.

**Q: Why not store the code in the audit log?**
The code is already versioned in the project's handoff folder. The audit log records what happened (who, when, which org, plan version, code length, Zoho's response). Keeping it small and free of payloads makes it easy to share with a client's admin.

## Phase 2: Planner with traceability

**Q: How do you stop the LLM from hallucinating scope or quietly dropping requirements?**
I don't let it grade itself. Every requirement sentence gets an id, and every plan item must cite the ids it comes from. The *server* computes coverage from those citations. If any sentence is neither cited, asked about, nor explicitly marked out of scope with a reason, the plan can't be saved. Items that cite nothing fail schema validation, so invented scope has nowhere to hide.

**Q: How do you stop it inventing field names?**
Validation checks every `Module.Field` reference against the org's live metadata plus the fields the plan itself creates. A workflow on a field that doesn't exist is an error, and the agent sees it and has to fix it before saving.

**Q: Who decides what can be automated?**
Not the LLM. Each item's delivery mode (API / handoff / decision) is derived from the Phase 0 API research table in code. If Zoho has no API for validation rules, the plan can't claim one will be created automatically.

**Q: Why can't the agent approve its own plan?**
My first answer was "there's no approve tool in the MCP server", and it was wrong. Claude Code has a shell, so it could run `echo "client/project" | copilot plan approve client/project` and approve its own plan. I wrote that as a failing test, and the same trick worked on every command that writes. Now an approval is an Ed25519 signature over the plan and the requirements, and the signing key is encrypted with a passphrase only I know. The same passphrase encrypts the token that can write, and the MCP server only has a separate read-only token.

**Q: What did you find when you reviewed your own safety features?**
That several did less than they said. Cancelling a hard rollback ran a soft one. Rollback trusted a plain JSON file, so editing one id in it made it delete a different field. Lists stopped at 200 entries, so in a big org an existing function looked missing and would have been created again. And "test records don't trigger workflows" was true, but a function under test could still send a real email. Each one started as a failing test.

**Q: How do you handle prompt injection from client documents?**
I label outside text as data and show the human anything that reads like an instruction, but I don't rely on either, because both can be bypassed. The design assumes the model can be fooled: through the MCP server it can only write drafts to my disk, and nothing reaches Zoho without my signature.

**Q: Is it unbreakable now?**
No. Malware running as my own user could change the installed code or read my keystrokes. I list that as residual risk, with the options that would close it: Windows Hello, a hardware key, or a separate OS user. I also don't claim the console check is a security control, because a program can fake a terminal. What it can't fake is the passphrase.

**Q: How do change requests work?**
Plans are versioned, and the agent keeps item ids stable when revising. A diff against the last *approved* version shows exactly what was added, removed and changed, and the effort delta, which becomes a client-facing change request. Scope creep becomes visible and billable.

**Q: Why let Claude Code do the reasoning instead of calling the API from your server?**
Cost and time to value: it works today with no API key. The important part, the rules, lives in the server, so it doesn't matter which agent drafts. For repeatable evals I'll add my own API loop later; it will hit the same validation.

## Phase 1: OAuth, keychain, read-only MCP tools

**Q: Why MCP?**
MCP is a standard way to expose tools to any AI client. I write the Zoho access layer once, and Claude Code, Claude Desktop, or my own agent loop later can all use it. More importantly, the safety rules live in the server, not in a prompt. A prompt can be ignored; a server that has no write method cannot write.

**Q: How do you keep client tokens safe?**
Refresh tokens never expire in Zoho until revoked, so they're effectively passwords. They go only into the OS keychain (Windows Credential Manager / macOS Keychain), never into a file, an env var or a log. There are two per org: a read-only one, and one that can write, which is also encrypted with my passphrase. Access tokens live in memory for an hour. The org registry on disk has names and data centres only. Credential objects even override `__repr__`, so a stray print or traceback doesn't leak them.

**Q: What stops someone stealing the OAuth code?**
Three things. PKCE: the code is useless without the verifier, which never leaves the process. `state`: a random value compared in constant time, which blocks CSRF. And an allowlist: the callback tells us which Zoho accounts server to use, and I check it's a real Zoho data centre before sending the client secret there. Otherwise a tampered redirect could send my secret to an attacker's host.

**Q: How is "read-only" enforced, not just promised?**
Structurally. The client class only has a `get` method. Every MCP tool is annotated read-only, and a unit test fails if anyone adds a tool named create/update/delete. The OAuth scopes are read-only too, so even buggy code would get `OAUTH_SCOPE_MISMATCH` from Zoho. That's three independent layers.

**Q: Why allowlists for PII instead of removing email/phone?**
A blocklist fails open: if Zoho adds a new `personal_mobile` field next year, it leaks. An allowlist fails closed: anything I didn't explicitly approve is dropped.

**Q: What if someone connects production by mistake?**
The tool detects the environment from the `api_domain` Zoho returns (sandbox/developer subdomains). If it doesn't match what the user declared, it revokes the token immediately and saves nothing. Production is blocked entirely until the production safeguards phase.
