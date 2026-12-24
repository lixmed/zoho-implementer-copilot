# ADR 0008: Human approval is a signature, and write access is locked with it

**Status:** accepted (2026-12-17)

## Context
The README said the agent can't approve or write. That was true of the MCP tools, but not of an agent with a shell, which is how this tool is normally used (Claude Code):

- `echo "client/project" | copilot plan approve client/project` approved a plan. `apply`, `rollback --hard` and `deluge push` had the same weakness, and `rollback` and `deluge test` asked nothing at all.
- `approvals.json` was a plain file with an unkeyed SHA-256, so anything that can write files could add an approval.
- One refresh token served both reading and writing, so the "read-only" MCP server held a token that could write.
- People read `plan.vN.md`, but only `plan.vN.json` was hashed.

## Decision
1. **One passphrase, known only to the human, unlocks one key record.** scrypt (N=2^17, r=8, p=1) turns the passphrase into a key that decrypts (AES-256-GCM) an Ed25519 signing key and a vault key. The public key and the scrypt settings are authenticated with it.
2. **An approval is an Ed25519 signature** over the project, plan version, plan JSON hash, requirements hash, approver, time and note. The requirements are re-read from the source files. Unsigned approvals from older versions don't count.
3. **Two tokens per org, from two separate consents.** The read token has READ scopes only, and a connection is refused if Zoho grants more. The write token is encrypted with the vault key and bound to the org's id, host, environment and scopes, so editing `orgs.json` can't redirect it. Function API-key URLs can run code, so they are encrypted the same way.
4. **The passphrase is asked for on every command that writes:** `apply`, `rollback`, `deluge push`, `deluge test`, `deluge loop`, and also `deluge set-url` and revoking write access. One unlock lasts for one command. The loop still confirms every push, and pushes exactly the code it showed.
5. **Questions are asked at the console device,** never through stdin, and fail closed without one.
6. **What you read is what gets signed.** `plan approve` re-renders the Markdown from the JSON and refuses if the file differs. The plan's hash is printed at the top of the Markdown and in the approval prompt.
7. **There is no bypass.** No flag, environment variable or file unlocks the key. The demo and the tests create their own throwaway keys through the same functions.

The passphrase is what carries the security. The console check is not: a program can open a pseudo-terminal and type into it. It just can't type a passphrase it doesn't know.

## Alternatives
| Option | Why not now |
|---|---|
| **Windows Hello / Touch ID** | Nicer to use and harder to capture than a typed passphrase. Needs separate native code per OS, and nothing for Linux. The best next step: it could protect the same key record. |
| **FIDO2 security key** | The strongest of these: the key never leaves the hardware and each use needs a touch. Needs hardware most users of this tool don't have. |
| **A separate OS user (or machine) for approvals** | The only option here that also stops a hostile process running as you from changing the installed code. Heavy for a one-person local tool. Recommended if the stakes are high. |
| **A TTY check alone** | Not a security control. See above. |
| **HMAC with a key in the keychain** | Any process running as the user can read the keychain, so it could forge approvals. |

## Consequences
- Existing orgs must be reconnected, and existing approvals given again. The messages say how.
- A forgotten passphrase can't be recovered. `copilot keys init --replace` starts over, cancelling approvals and write access.
- Change sets are signed too (added in the next phase), because a rollback does what `changeset.json` says.
- A new requirements file (for example a change request) cancels the current approval until a plan is approved again. `plan diff` still compares with the last signed version.
- What this does not protect against is listed in [security-model.md](../security-model.md#residual-risk).
