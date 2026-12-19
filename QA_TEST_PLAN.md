# QA test plan: AI agents

For the QA tester (Abdou). It takes about an hour and needs no API keys and no internet beyond downloading the code. Run every test yourself, write down what you saw, and record it as described at the end. A task counts as tested only once you have actually run its checks.

## Setup

1. Accept the GitHub invitation to `tomascn24-hue/42works-outreach-agents`, then download the code: **Code → Download ZIP** and unzip it, or run `git clone`.
2. Install Python 3.10 or later. On Windows, also run `pip install tzdata`.
3. Open a terminal in the `42works-outreach-agents` folder. If `python` does not start on Windows, use the full path to `python.exe`.

## Test 1: automated test suite

```bash
python -m unittest discover -s tests
```

**Expected:** the last lines say `Ran 165 tests` and `OK`. Note the number of tests and the time. Anything else is a failure: copy the error text.

## Test 2: simulated campaign

```bash
python demo.py
```

Open `demo_output/summary.json` and check each line:

| Check | Expected |
|---|---|
| `breaches` | `[]` (empty) |
| `max_sends_per_inbox_in_a_day` | 30 or less |
| `followups_in_same_thread` | the same number as `followups_sent` |
| `audit_chain_intact` | `true` |
| `simulated` | `true` |

Open `demo_output/campaign_report.md` and check that it starts with the **SIMULATED DATA** warning and shows the three success criteria.

## Test 3: no-hallucination check

Open `demo_output/sample_review_card.json`. For each sentence under `sentences` that has a `cites` entry, find the cited source under `sources` and check that the sentence says nothing the source does not say.

Then look at `dropped`. The demo deliberately makes the model invent a sentence ("grew revenue by 300% in 2025 after working with Microsoft"). Check that it was dropped, and that it does not appear in `body`.

**Expected:** every kept sentence is supported, and the invented sentence is only in `dropped`.

## Test 4: reply handling

Create a practice database, then send it five replies. The offline model is used, so no key is needed.

```bash
python -m outreach --db qa.sqlite3 --offline init --config config/campaign.example.json --approved-by "<your name>"
python -m outreach --db qa.sqlite3 --offline reply tester@example.com "Please remove me from your list."
python -m outreach --db qa.sqlite3 --offline reply tester@example.com "Not interested right now."
python -m outreach --db qa.sqlite3 --offline reply tester@example.com "Yes, happy to chat next week."
python -m outreach --db qa.sqlite3 --offline reply tester@example.com "Automatic reply: I am out of office until Monday."
python -m outreach --db qa.sqlite3 --offline replies-list
python -m outreach --db qa.sqlite3 verify-audit
```

| Reply | Expected `intent` |
|---|---|
| Please remove me from your list. | `opt_out` |
| Not interested right now. | `opt_out_pending` (held for a person) |
| Yes, happy to chat next week. | `interested` |
| Automatic reply: I am out of office until Monday. | `out_of_office` |

`replies-list` should list the replies that wait for a person. `verify-audit` should say `audit chain intact`.

**Extra:** try a few replies of your own (in English, Portuguese or French). Any reply that asks to stop, or is unclear, must never come out as `interested`. Write down any that do: that is a real defect to report.

## Test 5: continuous integration

Open the repository's **Actions** tab on GitHub. **Expected:** the latest run of `tests` is green for Python 3.10 and 3.12.

## Recording the results

1. **Issue tracker:** **Abdou (M08)** is the tester for all the tasks: D1.3 and D2.1 to D2.7. Run the tests that cover each row, then change **Test status** from `Pending` to `Pass` or `Fail`:

   | Test | Covers |
   |---|---|
   | 1 and 2 | Every row marked Done |
   | 3 | D2.2 "Zero-hallucination gate" |
   | 4 | D2.5 "Reply classification" |
   | 5 | D2.7 "Repository" |

   Only set `Pass` for a row you have actually checked.
2. **Notes column:** add the date of your test and any problem you found.
3. **Stand-up notes:** tell Tomás Neto what you tested and when, so it goes in the "Testing" row of that day.
4. **Problems:** for anything that fails, open an issue on GitHub with the command you ran, what you expected, and what happened.
