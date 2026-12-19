# Zoho Creator, Books and People

**Status:** tested only against fakes built from Zoho's docs.

## What can be built where
| App | Read | Build | How |
|---|---|---|---|
| CRM | setup | yes | the Builder, through the API ([builder.md](builder.md)) |
| Books | setup, functions | custom fields and custom functions | the Builder, through the API, **only in organizations you mark as test orgs**. Experimental, see below |
| Creator | apps, forms, fields, reports; scripts from an export | no API | a handoff pack with click-by-click steps and the Deluge to paste |
| People | forms and fields | no API found | a handoff pack, as for Creator |

One plan can hold work for all of them. Every item cites the client's sentence, the server checks the names against the connected apps, and you approve the whole plan once. `copilot apply` builds the CRM and Books parts. `copilot plan export <project> apps` writes the steps for Creator and People. Afterwards, `copilot verify` checks the fields in all four apps, including the ones added by hand. Functions in Creator and People have no API to read them back, so you confirm those yourself.

## What it does
- **Shows the setup to the AI:** Creator apps with their forms, fields and reports. Books custom fields, custom modules, workflows, buttons, schedulers, webhooks and functions.
- **Maps the links** between CRM, Creator, Books and outside services, found in the Deluge code of all three. Each link says whether its names were checked against the connected app (`copilot links`, MCP `get_app_links`).
- **Finds problems in the links:** a Creator form, report or app that doesn't exist, a form field that doesn't exist, a required form field the code leaves empty, and a Books custom field or module that doesn't exist.
- **Adds them to impact reports.** A Books function or Creator script that uses the CRM field or option is a finding like any CRM function. A CRM function that also writes to Books or Creator says so.
- **Checks new Deluge code:** `check_deluge` reports Creator and Books names that don't exist.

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
| Menu paths in the handoff pack | Taken from Zoho's help pages, which change between versions |
| Built-in syncs | The CRM integration in Books, Zoho Flow and similar are settings without a public API, so they aren't seen. Every report says so |

Run `copilot check-org` and `copilot links` on a real account to see where the fakes were wrong.
