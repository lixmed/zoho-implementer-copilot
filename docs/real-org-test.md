# Testing on a real Zoho org

Almost everything here has only been tested against a fake Zoho. This is the order to test it for real, from harmless to risky. Stop at the first surprise and note the exact message.

## Before you start
- **Use an org you may use.** If it belongs to a company, ask its owner first, and say that functions, fields and workflow rules will be created and removed.
- **Prefer a sandbox** (Setup > Data Administration > Sandbox). The write tests need one, or a test org without real data. Never run part C on a live org.
- **Nobody needs your password, token or secret**, including an AI assistant. You sign in on Zoho's own page, and you type your passphrase in your own terminal.

Run everything in PowerShell, in the project folder. If you have never set it up, do steps 1 to 4 of [setup.md](setup.md) first.

## A. Connect (reads only)
```powershell
python -m uv run copilot keys init
```
A sandbox:
```powershell
python -m uv run copilot connect --name "Paid Sandbox" --slug paid --env sandbox
```
Or a live org, for reading only:
```powershell
python -m uv run copilot connect --name "Paid Live" --slug paid-live --env production --read-only
```
Check: does the prompt say that Zoho reported the permissions, or that it didn't?

## B. Check the formats (reads only)
```powershell
python -m uv run copilot check-org paid
```
This is the most useful step. It reads one example of everything the tool could only take from Zoho's docs. The output has no names, values or code from the org, so you can paste it. For `nothing to check`, create one by hand in Zoho (a workflow rule with a field update, a blueprint, a Deluge function) and run it again.

Then an impact analysis:
```powershell
python -m uv run copilot project new "Test" "Real" --org paid
```
Put a file `mail.md` with the line `Please remove the Negotiation stage from deals.` into the `requirements` folder it prints.
```powershell
python -m uv run copilot impact test/real --kind remove_picklist_value --module Deals --field Stage --value "Negotiation/Review" --sources mail:1
```
Check: compare it with what you know about the org. Is anything missing? Does "Checked" say `checked` everywhere?

Creator and Books, if the client uses them (read-only):
```powershell
python -m uv run copilot connect-app books --name "Paid Books"
```
```powershell
python -m uv run copilot connect-app creator --name "Paid Creator"
```
```powershell
python -m uv run copilot project link test/real --app paid-books --app paid-creator
```
Export a Creator app that uses CRM (Settings > Application IDE > Export) and put the `.ds` file into the project's `apps` folder. With the same file you can try a change in that app. It only reads:
```powershell
python -m uv run copilot impact test/real --creator-app "<app name>" --kind delete_form --module <form> --sources mail:1
```
Compare the report with what you know about the app: what is missing, and what is wrong?
```powershell
python -m uv run copilot overview test/real
```
Check: are all connections you know of there, and is "What starts it" right? If "What this can't show" names Books functions, their format differs from Zoho's file.

People (read-only):
```powershell
python -m uv run copilot connect-app people --name "Paid People"
```

## C. Writing (sandbox or test org only)
For Books, use a Books organization with fake data only:
```powershell
python -m uv run copilot connect-app books --name "Test Books" --slug test-books --test --allow-writes
```
Plan one Books field and one Books function together with the CRM items, then `apply`, `verify`, `rollback` as below. Check in Books that the function is not attached to anything.

Connect again with write access. Zoho asks twice:
```powershell
python -m uv run copilot connect --name "Paid Sandbox" --slug paid --env sandbox --allow-writes --allow-test-records --test-modules Leads,Deals
```
In Claude Code, ask for a small plan with the `plan_project` prompt: one new field, one option, one workflow rule with a task, one Deluge function. Read it, then:

```powershell
python -m uv run copilot plan approve test/real
```
```powershell
python -m uv run copilot changes preview test/real
```
```powershell
python -m uv run copilot apply test/real
```
```powershell
python -m uv run copilot verify test/real
```
Check in Zoho: is everything there, and does `verify` agree?

The function (write it first with the `write_deluge` prompt):
```powershell
python -m uv run copilot deluge push test/real my_function
```
```powershell
python -m uv run copilot deluge loop test/real my_function
```
Creating a function failed on the free tier. Create one by hand first, as an administrator, because Zoho's docs ask for that.

Change something by hand in Zoho, for example the label of the new field:
```powershell
python -m uv run copilot drift test/real
```
Undo:
```powershell
python -m uv run copilot rollback test/real
```
```powershell
python -m uv run copilot drift test/real
```

Browser build, in a Creator app with a Development environment. Plan one field, then:
```powershell
python -m uv run copilot connect-app creator --name "Creator Dev" --slug creator-dev --stage development
```
```powershell
python -m uv run copilot build start test/real --app creator
```
Then use the `build_in_browser` prompt in Claude, and check with `verify`. Don't publish the test.

## D. Clean up
```powershell
python -m uv run copilot orgs remove paid --revoke
```
Check in Zoho (My Account > Sessions > Connected Apps) that the access is gone.

## What to note
| Question | Where |
|---|---|
| Did Zoho report the granted permissions? | A |
| Every line of `check-org` that isn't `ok` | B |
| References the impact analysis missed, and wrong ones | B |
| Does revoking the write access leave the read access alive? | C, D |
| Are new options on every layout after `apply`? Are retired ones unused, and only those? | C |
| Does a rule's function action get the right arguments? | C |
| The exact error, if creating a function fails | C |
