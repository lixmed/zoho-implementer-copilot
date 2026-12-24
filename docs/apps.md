# Zoho apps besides CRM

**Status:** tested only against fakes built from Zoho's docs.

## What works for which app
| App | Reads | Builds |
|---|---|---|
| CRM | setup | through the API ([builder.md](builder.md)); the rest in the browser |
| Books | setup, functions | custom fields and functions through the API, **only in test organizations** |
| Creator | apps, forms, fields, reports; scripts from an export | in the browser, or by hand |
| People | forms and fields | in the browser, or by hand |
| Desk, Recruit, Inventory, Bigin | modules and fields | in the browser, or by hand |
| Any other Zoho app | what its profile says | in the browser, or by hand |

One plan can hold work for all of them, and you approve it once. `copilot apply` builds the CRM and Books parts. For the others, start a [browser session](browser-build.md) or follow `copilot plan export <project> apps`. Afterwards, `copilot verify` checks the fields in every connected app.

## Integrations between apps
An `integration` item in the plan says: when this happens in one app, create a record in another, with this field mapping. Any app can be the source or the target.

- **Checked on both sides:** both modules or forms exist, every mapped field exists, every required target field is filled, the function runs in the source app, and the connection is declared.
- **The Deluge is generated** from the mapping (`draft_integration`). It handles empty values, logs its steps, and stores the new record's id in the source record, so running it twice doesn't create two records. For CRM it comes as a testable core and a thin wrapper.
- The code then goes the normal way: checks, approval, and build in the source app.
- **By hand:** creating the connection, and what starts the function. Try it with one test record.
- **Not built in:** updating existing records, and syncing both ways. The agent can still write that as a normal function.
- Generated code stores the id only when the source is CRM or Creator. For other sources it leaves a TODO. In Books and Inventory, the name of the variable that holds the record isn't in the docs I found, so check it in the editor.

## Adding another Zoho app
An app is described by a small JSON file: where it lists its modules and fields, the read-only permissions for that, how Deluge addresses it, and where people build in it.
```powershell
copilot app-profile list
copilot app-profile template > myapp.json
copilot app-profile add myapp.json
copilot connect-app myapp --name "Client App"
```
Take the paths and names from the app's API docs. A profile can't widen what the tool may do: only Zoho hosts, only GET, only the paths it names, only permissions that end in `.READ`. You see all of that and type the app's name before it is added. If a path is wrong, the app shows up as not read.

The profiles that come with the tool are in `src/copilot/apps/builtin`. What is unverified in them is printed by `copilot app-profile list`: for example, Inventory's path for custom fields is the one Zoho publishes for Books, and Bigin has no Deluge tasks in the docs.

## What it does
- **Shows the setup to the AI:** Creator apps with their forms, fields and reports. Books custom fields, custom modules, workflows, buttons, schedulers, webhooks and functions.
- **Maps the links** between CRM, Creator, Books and outside services, found in the Deluge code of all three. Each link says whether its names were checked against the connected app (`copilot links`, MCP `get_app_links`).
- **Finds problems in the links:** a Creator form, report or app that doesn't exist, a form field that doesn't exist, a required form field the code leaves empty, and a Books custom field or module that doesn't exist.
- **Adds them to impact reports.** A Books function or Creator script that uses the CRM field or option is a finding like any CRM function. A CRM function that also writes to Books or Creator says so.
- **Checks new Deluge code:** `check_deluge` reports names that don't exist in any connected app.

## Setup
```powershell
copilot connect-app books --name "Client Books"
copilot connect-app creator --name "Client Creator"
copilot connect-app people --name "Client People"
copilot connect-app books --name "Test Books" --test --allow-writes   # may be built in
copilot project link client/project --app client-books --app client-creator
copilot links client/project
```
You see the permissions and the list of organizations or workspaces, and type the one to connect. Use `--stage development` for a Creator development environment.

**Creator scripts have no API.** Export each app (Settings > Application IDE > Export) and put the `.ds` file into the project's `apps` folder. The report says which export date it used, and doesn't see later changes.

## Permissions
| App | Scopes | What the tool reads |
|---|---|---|
| Creator | `ZohoCreator.dashboard.READ`, `ZohoCreator.meta.application.READ`, `ZohoCreator.meta.form.READ` | apps, forms, reports, fields. Never records |
| Books | `ZohoBooks.settings.READ` | custom fields, modules, workflows, buttons, schedulers, webhooks, functions |
| Books, writing (test orgs only) | `ZohoBooks.settings.CREATE`, `.UPDATE`, `.DELETE`, in a second, encrypted token | creates custom fields and functions; switches fields off or deletes on rollback |
| People | `ZOHOPEOPLE.forms.READ` | forms and fields. Lookup values (such as employee names) are dropped |

Books has no narrower scope for this. `ZohoBooks.settings.READ` would also allow reading items, taxes, currencies and users. The client refuses every path that isn't on its list, so those are never requested. It gives no access to customers, invoices or payments. If Zoho grants more than was asked for, the token is revoked.

What reaches the AI is limited too: Books webhooks only by host (their URLs can hold keys), no function code, and the matching lines of code only, with quoted text hidden.

## Building in Books
- **Only test organizations.** Connect with `--test` and type the organization id to say it holds fake data only. Only then does `--allow-writes` ask for a second, separate consent. That token is encrypted with your passphrase and bound to the organization.
- **Fields:** created with their label, type, options and mandatory flag. A soft rollback switches them off (data kept), `--hard` deletes them.
- **Functions:** created with the code you saved, and `is_execute` set to false, so saving never runs them. They are **never attached** to a workflow or button: you do that in Books after checking. A hard rollback deletes them.
- **Not built:** workflows, webhooks, buttons. They stay handoff steps.
- Anything that already exists with the same name is skipped, so running `apply` twice changes nothing.

## What is not certain
| Point | Why |
|---|---|
| Books custom fields, workflows, functions, webhooks, buttons, schedulers | Zoho publishes OpenAPI files for them, but they aren't in the menu of its API docs. The answer for one function is only described as "object". The code is read from `script`, the name used when creating one. If it's missing, the function counts as not checked |
| Books module names | Zoho names `invoice`, `contact`, `bill` and `expense` for fields. The others (`salesorder`, `estimate`, ...) follow the same pattern, but are unverified. A wrong one shows up as not read |
| Creator export format | The tool finds the scripts that use CRM by their braces. A form definition inside the same block can cause a false match |
| Books writes | The request shapes are from the same unlisted spec files. The answer for a new function is described only as "object", so its id is looked for under the names Books uses in lists. If none is found, the step counts as failed |
| People | The forms API pages ask for `ZOHOPEOPLE.form.READ`, the scopes page lists `ZOHOPEOPLE.forms.READ`. The second is requested. People has its own host per data centre (`people.zoho.com` is documented; others are assumed by pattern) |
| Hosts outside the US | Apps with their own host (People, Desk, Recruit) follow the pattern `desk.zoho.eu`. Mostly only the US host is documented |
| Menu paths in the handoff pack | Taken from Zoho's help pages, which change between versions |
| Built-in syncs | The CRM integration in Books, Zoho Flow and similar are settings without a public API, so they aren't seen. Every report says so |

Run `copilot check-org` and `copilot links` on a real account to see where the fakes were wrong.
