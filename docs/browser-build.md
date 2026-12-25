# Building in the browser

Creator, People, Desk and most other Zoho apps have no REST API for adding fields or functions. CRM has none for validation rules, buttons and blueprints. For those, an AI agent can do the steps in a browser you are signed in to, the way a person would.

**Status:** the session itself is tested only against fakes. The Creator steps and the code scripts below were tried in a real Creator account (December 2026, Development, by an agent in the browser): a form with fields, two functions that ran and created records, and a form workflow whose script ran when a record was added. All the saved code read back with the same fingerprint. Schedules, approvals, blueprints and calling a function from a workflow were not tried. The menu paths for the other apps come from Zoho's help pages and haven't been tried.

## How it goes
1. You approve the plan as usual.
2. You start a session: `copilot build start client/project --app creator`. It shows which items will be built and where, and needs the project name and your passphrase. It ends after 4 hours, or with `copilot build stop`.
3. In Claude, use the `build_in_browser` prompt. The agent gets the steps, the approved code and the rules, does one item at a time, and reports each.
4. `copilot verify` reads the fields back from Zoho. The agent's report is shown as evidence, but it never counts as proof.
5. You check it and **publish it yourself**.

## How the code gets in
Typing into Creator's script editor doesn't work: autocomplete adds its own text at line breaks. So `get_build_session` gives two small scripts with each piece of code:
- **`place_script`** waits until the editor is ready, puts in the approved code, and counts the error marks. It refuses if the editor already holds other code. It doesn't save.
- **`read_script`** returns the fingerprint of the code on the page. After saving and reloading, the tool compares it with the approved code.

Code that starts with a header (`void name(...)`) becomes a Creator function. Code without one becomes the Deluge script of a form workflow, and the steps say so. For other apps the agent has no such scripts yet.

**A new Creator app** starts as a [file you import](apps.md#a-new-creator-app-that-works-with-people). The agent then compares it with the plan and corrects what differs. In an app that exists, it builds the forms, the scripts that hide and lock fields, and the workflows.

## Limits
- **Never in a live account.** Creator must be connected with `--stage development`, other apps with `--test`, and CRM must be a sandbox or test org.
- **Not Books.** `copilot apply` builds there through the API.
- **Only approved items.** The session is signed and tied to the plan. Another plan, a changed requirement or changed code ends it.
- **Code is compared.** The agent has to read the saved code back, and the tool compares it with the approved code. To prove a Creator function in `verify`, export the app and put the new `.ds` file into the project's `apps` folder.
- **Left to you:** signing in, importing an app, approving connections, users and permissions, publishing, deleting.

## What this can't guarantee
The agent uses your login, so the browser would let it do anything you can. The rules tell it not to publish, delete or touch records, and this tool gives it no other steps, but nothing enforces that inside the browser. Watch it, use a browser profile that is signed in to nothing else, and prefer an account that can't publish.
