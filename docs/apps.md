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

One plan can hold work for all of them, and you approve it once. `copilot apply` builds the CRM and Books parts. For the others, start a [browser session](browser-build.md) or follow the [click list](planner.md#click-lists-for-you). Afterwards, `copilot verify` checks the fields in every connected app.

## How the apps work together, on one page
```powershell
copilot overview client/project
```
Writes `apps/overview.md`, with a picture, and `exports/overview.docx`. For whoever takes over a client, or has to explain the setup:

- **Connections:** which function, Creator script or webhook passes something to another app, what it creates, updates or reads there, through which connection, and what starts it. Lookups between two Creator apps are listed too.
- **To fix:** names in the code that don't exist in the other app.
- **Planned:** the integrations of the project's plan, and how far each one is.
- **What is in each app:** its own fields and modules, workflows, functions, and in Creator the forms with what they look up.
- **What it can't show,** and why.

What starts a connection is only as exact as Zoho's data:

| Code in | What the page can say |
|---|---|
| CRM | the workflow rules, blueprints and other functions that run it. For a button or a schedule only that it is one |
| Books | only the module. Zoho lists workflows and buttons, but not which function each one runs, so the page names the possible ones |
| Creator | the form and event, the button, the schedule or the page, from the exported file |
| Other apps | what the plan says, for functions of this project |

It only reads. The exit code is 3 if a name is wrong or something couldn't be read. The AI gets the same through `get_app_links`.

## A client without Zoho CRM
Create the project without `--org`, and link the apps. The plan, the approval, building in Books, the lists, `verify` and `status` work as usual. `copilot drift` only exists for CRM.

## Test accounts and live accounts
Link both. The plan is checked against the test account and built there. The live one is only read, by `copilot verify client/project --live`.
```powershell
copilot connect-app books --name "Test Books" --test --allow-writes
copilot connect-app books --name "Client Books"
copilot project link client/project --app test-books --app client-books
```
- **The id of a Books organization is part of the code.** Deploying a sandbox or publishing a Creator app takes the code along as it is, so it would keep writing to the test organization. `copilot plan export client/project live` therefore writes the code with the live id into `handoff/live`, and its list says which functions to replace, and when.
- **Without a linked live account** the list warns that the code still has the test id.
- **A test run that could write to a live account** asks you every time, and so does code whose organization can't be seen.

## Integrations between apps
An `integration` item in the plan says: when this happens in one app, create or update a record in another, with this field mapping. Any app can be the source or the target.

- **Checked on both sides:** both modules or forms exist, every mapped field exists, every required target field is filled, the function runs in the source app, and the connection is declared. For CRM, "required" includes what every layout of the module requires. For Books and Inventory, whose settings list only custom fields, the other names and requirements come from their API docs.
- **Values that can't work are refused:** the id of one app in a field of another, a text where a number is needed, a file, or a fixed value that is not an option.
- **The Deluge is generated** from the mapping (`draft_integration`). It handles empty values, logs its steps, and stores the new record's id in the source record, so running it twice doesn't create two records. For CRM it comes as a testable core and a thin wrapper.
- The code then goes the normal way: checks, approval, and build in the source app.
- **By hand:** creating the connection, and what starts the function. Try it with one test record.
- **Not built in:** updating invoices and other records with lines, deleting, automatic retries, and moving existing data in bulk.
- Generated code stores the id only when the source is CRM or Creator. For other sources it leaves a TODO. In Books and Inventory, the name of the variable that holds the record isn't in the docs I found, so check it in the editor.

### Finding the customer, the items and other linked records
An id of one app means nothing in another. Add `find`, and the code looks the record up:
```json
{"target": "customer_id", "source": "Account_Name.name",
 "find": {"where": "contact", "by": "contact_name"}}
```
- **Exactly one record must have the value.** If there is none, if there are several, or if the search failed, nothing is sent. With `result_in` set, the source record says why: `customer_id: no match (Acme Ltd)`.
- **`if_missing: "create"`** creates the record, with `new_fields` for its other fields. This happens last, so no customer is created for an order that can't be sent.
- **A CRM lookup holds only an id and a name.** Its other fields work too, such as `Contact_Name.Email` or `Product_Name.Product_Code`: the code then reads that record.
- **Customers and vendors** with the same name are kept apart in Books and Inventory.
- **If Zoho's own sync between CRM and Books is on,** Books keeps the CRM id of synced customers. Map `Account_Name.id` and find it by `zcrm_account_id`.

### Order lines
`lines` copies the lines of a quote, an order or a Creator subform. Each line can use `find` too:
```json
"lines": {"source": "Quoted_Items", "target": "line_items", "mapping": [
  {"target": "item_id", "source": "Product_Name.name", "find": {"where": "item", "by": "name"}},
  {"target": "quantity", "source": "Quantity"},
  {"target": "rate", "source": "List_Price"}]}
```
- **All or nothing:** if one item is not found, no invoice is created. An order without lines is not sent either.
- **A deal has no lines with quantities.** Leave `source` out for a single line that is filled from the deal itself, for example with its amount.
- **Only for new records.** Custom fields of a line are not supported.
- CRM lines are read and written with Zoho's V8 tasks, because the older ones use other field names than the CRM setup.

| Target | `find` and `match_by` search | Lines |
|---|---|---|
| CRM | any text or number field | yes |
| Creator | the same, through a report | yes |
| Books | contacts by name, company, email, phone or CRM id; items by name | yes |
| Inventory | contacts the same, without the CRM id; items by name or SKU | yes |
| People, Desk, Recruit | any text or number field | no |
| Bigin | no Deluge tasks in the docs | no |

### Updating records
Set `action` to `update` or `update_or_create`. Creating stays the default.

| Setting | What it does |
|---|---|
| `store_id_in` | The source field with the other record's id. This is how the record is found |
| `match_by` | Finds a record that existed before, by one field such as the email. It must match exactly |
| `result_in` | A text field of the source that shows the outcome: `updated`, `created`, `no match`, `several matches`, `search failed`, `match value not usable` or `error`. It works for new records too |
| `last_sent_in` | A source field with a fingerprint of what was sent. If nothing changed, nothing is sent |
| `target_report` | Creator only: Zoho updates its records through a report |

- **It changes nothing when unsure:** several records match, the search failed, the search returned a full page, or the value contains characters that could change the search, such as quotes. Brackets and commas are escaped for CRM, the way its docs say.
- **A deleted target record is an error.** It isn't made again.
- **Empty source fields are skipped,** so they never erase the target. This also means that clearing a field is not passed on.
- **Loops:** the plan is refused if two of its integrations could start each other forever, or if three or more form a circle. CRM and Recruit can be told not to start workflows, and the generated code does that. For the others, use `last_sent_in`. Workflows that are already in the apps aren't seen, so check them.
- **Both ways:** each side must map its record id into the other's `store_id_in`. If both records change at once, the last change wins.
- **Books and Inventory records with lines** (invoices, estimates, orders, bills, payments) are refused. The Books docs require the full list of lines when updating an invoice, and delete the lines left out. That needs its own function.

CRM, Creator, Desk, Recruit and People records can be updated. In Books and Inventory only records without lines can, such as contacts and items.

### What is tested
The generated code is run in the tests against small in-memory copies of CRM, Books and Inventory, for example a quote that becomes an invoice, and two integrations that start each other. The calls for the other apps are only compared with Zoho's docs. **None of it has run in a real account.** What the docs leave open:
- whether a subform may be named when one CRM record is read with V8. If the lines don't come back, the outcome is `no lines` and nothing is sent
- the date format of the target Creator or People app. `dd-MMM-yyyy` is assumed, and the plan says so
- what Desk and People answer when a search finds nothing. Anything but a list counts as `search failed`

`copilot app-profile list` prints the rest.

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
- **Maps the links** between CRM, Creator, Books and outside services, found in the Deluge code of all three ([overview](#how-the-apps-work-together-on-one-page), MCP `get_app_links`). Each link says whether its names were checked against the connected app.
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
copilot overview client/project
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
| Creator export format | Zoho doesn't document it. Scripts are found by their brackets: in workflows, functions and pages, and in the forms of older exports. Code in a layout this tool doesn't know is still searched, but named only by its lines |
| Books writes | The request shapes are from the same unlisted spec files. The answer for a new function is described only as "object", so its id is looked for under the names Books uses in lists. If none is found, the step counts as failed |
| People | The forms API pages ask for `ZOHOPEOPLE.form.READ`, the scopes page lists `ZOHOPEOPLE.forms.READ`. The second is requested. People has its own host per data centre (`people.zoho.com` is documented; others are assumed by pattern) |
| Hosts outside the US | Apps with their own host (People, Desk, Recruit) follow the pattern `desk.zoho.eu`. Mostly only the US host is documented |
| Menu paths in the handoff pack | Taken from Zoho's help pages, which change between versions |
| Built-in syncs | The CRM integration in Books, Zoho Flow and similar are settings without a public API, so they aren't seen. Every report says so |

Run `copilot check-org` and `copilot overview` on a real account to see where the fakes were wrong.
