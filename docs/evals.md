# Evaluation

What was measured, how, and what went wrong. Everything here uses fake orgs and invented text.

| Part | Status |
|---|---|
| Impact engine (no model) | measured below, and on every CI run |
| Steps with a model | **not run yet**. It costs money and needs the owner's API account |
| Anything on a real org | not measured |

## 1. The impact engine
27 small fake orgs where the dependencies are known, each read through the real code path. The right answers were written by hand from what the org would really do, including references that text search can't find.

- **Recall:** of the real dependencies, how many were found. This matters most, because a missed one breaks the client's CRM.
- **Precision:** of the reported ones, how many are real.

### Development set
| Edge type | Based on | References | Recall | Precision | Precision without "low" findings |
|---|---|---|---|---|---|
| trigger | metadata | 3 | 100% | 100% | 100% |
| condition | metadata | 4 | 100% | 100% | 100% |
| sets | metadata | 2 | 100% | 100% | 100% |
| state | metadata | 2 | 100% | 100% | 100% |
| controls | metadata | 1 | 100% | 100% | 100% |
| bp_condition | metadata | 2 | 100% | 100% | 100% |
| bp_input | metadata | 1 | 100% | 100% | 100% |
| layout | metadata | 2 | 100% | 100% | – |
| stops | metadata | 3 | 100% | 100% | 100% |
| **all metadata** | metadata | 20 | 100% | 100% | 100% |
| code | text | 5 | 80% | 80% | 80% |
| creates | text | 2 | 100% | 100% | 100% |
| formula | text | 1 | 100% | 100% | 100% |
| text | text | 1 | 100% | 100% | 100% |
| downstream | text | 1 | 100% | 100% | 100% |
| **all text** | text | 10 | 90% | 90% | 89% |

Missed:
- `dynamic_field_name: sneaky`. The code builds the field name at run time. No text search can find this.

Wrongly reported:
- `same_label_in_two_modules: lead_fn`. Leads has a Stage with a Negotiation option too. Only Deals changes.

### Held-out set
Written after the engine was finished and run once. Nothing in the engine was changed because of it. These are the first-run numbers.

| Edge type | Based on | References | Recall | Precision | Precision without "low" findings |
|---|---|---|---|---|---|
| condition | metadata | 4 | 100% | 100% | 100% |
| sets | metadata | 3 | 100% | 100% | 100% |
| **all metadata** | metadata | 7 | 100% | 100% | 100% |
| code | text | 9 | 100% | 90% | 89% |
| formula | text | 1 | 100% | 100% | 100% |
| **all text** | text | 10 | 100% | 91% | 90% |

Missed: nothing.

Wrongly reported:
- `two_modules_in_one_function: mixed`. Reads a lead's Stage and writes a deal's amount. Deals.Stage is not used.

### What this means
- **References in Zoho's metadata were all found.** These fixtures follow Zoho's documentation. A real org can have shapes the documentation doesn't show.
- **Code is different.** A field name that is put together at run time can't be found by searching text. Every report with matches in code says so.
- **Wrong reports** come from code that uses the same word for something else. They are marked `heuristic`, and the report shows the line so a person can decide.
- One find needs a caveat: for a value kept in an org variable, the engine only reports "uses the field, check which values it expects" at low severity. That counts as found here.

**Limits:** the sets are small, and the same author wrote the engine and the cases, so the held-out set isn't independent. Good numbers here don't prove the same on a real org.

Run it yourself: `uv run python -m evals.engine`. CI fails if a metadata reference is missed, if code matching gets worse, or if these tables are out of date.

## 2. Steps with a model (opt-in)
| Step | Question | How it is graded |
|---|---|---|
| `intent` | Does a client's sentence become the right change? 24 sentences, 7 of which should lead to a question instead | exact match with the hand-written answer |
| `plan` | Are requirements really satisfied, not only cited? Does it invent items? 4 gold plans | rules per requirement: the right kind of item, on the right module, with the right content |
| `raw` | **Baseline:** the same model finds the dependencies itself from all the raw metadata, without the engine | names compared with the known dependencies |
| `engine` | The same question, with the engine's report | the same |

`raw` against `engine` shows whether the engine helps at all. If the baseline is as good, this page has to say so.

Every case runs three times and the report gives the mean with the lowest and highest run. 10 of the 24 sentences, 2 of the 4 plans and half of the orgs are held out: don't look at their results while changing a prompt.

**Results: none yet.**

**Estimated cost** of the full run with `claude-opus-5-5`: about **$13** (82 questions, three times each). This is a rough guess made without API access. The runner counts the input exactly before it asks you.

```powershell
uv run --group evals python -m evals.model estimate
uv run --group evals python -m evals.model run --max-usd 20
```
Sign in first with `ant auth login`, or set `ANTHROPIC_API_KEY`. `run` shows the estimate, waits for you to type `yes`, and stops before a call that could go over the limit. It refuses to run in CI. `--steps intent` runs only the cheapest part.

Known weaknesses of these evals: the graders are patterns, so an unusual but good plan can be marked wrong. Read the failures, not only the numbers.
