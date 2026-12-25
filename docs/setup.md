# Setup

## 1. Install (one command)
Needs [uv](https://docs.astral.sh/uv/). Python 3.12 is fetched automatically if missing.
```powershell
uv tool install git+https://github.com/lixmed/zoho-implementer-copilot
copilot doctor
```
To try it without a Zoho account: `copilot demo`.

Upgrade later with `uv tool upgrade zoho-implementer-copilot`.

For development (run from a clone):
```powershell
git clone https://github.com/lixmed/zoho-implementer-copilot; cd zoho-implementer-copilot
uv sync
uv run pytest
```

## 2. Register a Zoho API client (once)
1. Open https://api-console.zoho.com (the console for your data centre, e.g. `api-console.zoho.eu`) → **Add Client** → **Server-based Applications**.
2. Homepage URL: `http://127.0.0.1:8765`
3. Authorized Redirect URI: `http://127.0.0.1:8765/callback` (verified to work)
4. Copy the Client ID and Client Secret. Don't paste them anywhere except the next step.

## 3. Store the credentials in the OS keychain
```powershell
copilot client set --dc us
```
Use your data centre: `us`, `eu`, `in`, `au`, `jp`, `ca`, `sa`, `uk`, `ae`, `sg` or `cn`.

## 4. Create your approval key (once)
Do this yourself, in PowerShell or Windows Terminal (not Git Bash, and not through an AI agent):
```powershell
copilot keys init
```
You choose a passphrase. It signs your approvals and unlocks write access, and it can't be recovered. Use several random words, and don't share it with an agent. `copilot keys status` shows the key's fingerprint.

You can skip this if you only want to read an org and draft plans.

## 5. Connect an org
| Org | Command |
|---|---|
| Your own free/trial org | `copilot connect --name "My Test Org" --env test` (you'll type the org id to confirm it's yours) |
| A sandbox | `copilot connect --name "Company Sandbox" --env sandbox` |
| A developer org | `copilot connect --name "Dev Org" --env developer` |
| A client's live org, reading only | `copilot connect --name "Client Live" --env production --read-only` |

Zoho asks for read-only access. That token is all the MCP server ever uses.

Add `--allow-writes` for Deluge push and the Builder. Zoho then asks **a second time**, and that token is stored encrypted with your passphrase. Add `--allow-test-records --test-modules Leads,Deals` for the test loop.

**Live (production) orgs** are only ever read, so `--read-only` is required and the two flags above are refused. Get the client's permission first. You see the org's name, its id and the permissions, and type the org id to confirm. If Zoho grants anything that wasn't asked for, the token is revoked and nothing is saved. Give the live org and its sandbox different names.

Orgs connected before signed approvals existed must be connected again. The old token, which could both read and write, is revoked when you do.

## 6. Use it with Claude
In a terminal, from the folder your client projects are in:
```powershell
claude mcp add zoho-copilot -- copilot serve
```
In the Claude desktop app (Code tab) there is often no `claude` command. The app [reads the same settings](https://code.claude.com/docs/en/desktop#shared-configuration), so put this into a file `.mcp.json` in that folder, with the full path of the program (`(Get-Command copilot).Source` shows it):
```json
{"mcpServers": {"zoho-copilot": {"command": "C:/Users/you/.local/bin/copilot.exe", "args": ["serve"]}}}
```
Then open the folder in a new session. Claude Code asks once whether it may use a server from such a file.

On Windows, run `copilot workspace set`, `connect`, `connect-app` and `orgs remove` in your own PowerShell or in the app's Terminal panel, not through Claude. What Claude's own commands write into `AppData` can end up in a private copy that only the app sees, and then Claude and your PowerShell work with different settings.

Say what you want in plain words:
- *"Plan acme-realty/phase-1."* or *"The client sent a new mail for acme-realty/phase-1. What changes?"*
- *"Write the functions of acme-realty/phase-1."*
- *"What breaks if we remove the Negotiation stage from deals?"*

The server gives Claude the steps for each of these (`get_guide`). The prompts `plan_project`, `write_deluge`, `build_in_browser`, `impact_review`, `presale_scope` and `client_documents` hold the same steps, for programs that offer prompts.

For extra protection, add the [deny rules](security-model.md#extra-protection-claude-code-deny-rules) to your Claude Code settings.

## Everyday commands
The ones marked * ask for your passphrase, so you run them yourself.
```powershell
copilot workspace set C:/Users/you/ZohoProjects
copilot project new "Client" "Project" --org my-sandbox --production-org client-live
copilot project link client/project --production-org client-live   # for an existing project
copilot project new "Client" "Project"       # a client without Zoho CRM: link the other apps
copilot project ingest client/project
copilot impact client/project                # repeat the impact analyses, read-only
copilot plan approve client/project          # *
copilot changes preview client/project
copilot apply client/project                 # *
copilot rollback client/project              # *
copilot verify client/project                # is it in the org as approved? read-only
copilot drift client/project                 # what changed since then? read-only
copilot check-org my-org                     # does this org answer as Zoho's docs say? read-only
copilot connect-app books --name "Client Books"   # also creator; read-only, see apps.md
copilot overview client/project              # how the apps work together, on one page
copilot app-profile list                     # which Zoho apps can be connected
copilot build start client/project --app creator  # * let an agent build in the browser
copilot deluge loop client/project my_function  # *
copilot audit
```

## Disconnect
```powershell
copilot orgs remove my-org --revoke
```
