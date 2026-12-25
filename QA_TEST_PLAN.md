# QA test plan: AI agents

For the QA tester (Abdou). It takes about an hour and a half and needs no API keys and no internet beyond downloading the code. Run every test yourself, write down what you saw, and record it as described at the end. A task counts as tested only once you have actually run its checks.

## Setup

1. Accept the GitHub invitation to `tomascn24-hue/42works-outreach-agents`, then download the code: **Code → Download ZIP** and unzip it, or run `git clone`. Until it is merged into `main`, the latest work is on the branch **`ionos-nim-leads`**: choose it in the branch menu before downloading, or run `git checkout ionos-nim-leads`.
2. Install Python 3.10 or later. On Windows, also run `pip install tzdata`.
3. Open a terminal in the `42works-outreach-agents` folder. If `python` does not start on Windows, use the full path to `python.exe`.

## Test 1: automated test suite

```bash
python -m unittest discover -s tests
```

**Expected:** the last lines say `Ran 240 tests` (or more) and `OK`. Note the number of tests and the time. Anything else is a failure: copy the error text.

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

## Tests 6 to 9: changes of 19 December

42works decided to send from its own IONOS mailboxes, measure opens ourselves, use NVIDIA NIM and build the lead list from company websites. These tests cover the tasks OUT-066 to OUT-074 in the tracker. None of them needs a key.

### Test 6: the new automated tests

```bash
python -m unittest discover -s tests -p "test_smtp_tracking.py" -v
python -m unittest discover -s tests -p "test_lead_sites.py" -v
```

**Expected:** every line ends in `ok`, and the totals say `OK`. Note the number of tests in each.

| Test class in the output | What it checks | Tracker row |
|---|---|---|
| `SmtpMailerTests` | Emails go through the mailbox's own SMTP login, keep their Message-ID and carry the unsubscribe headers | OUT-066 |
| `TrackingTests` (pixel tests) | Each email has its own invisible image; opening it records one open; unknown codes change nothing | OUT-067 |
| `TrackingTests` (bounce tests) | A permanent bounce report blocks the address; a temporary one does not | OUT-068 |
| `ContentRuleTests`, `LiveChecks` | Pricing, guarantees, discounts and promises are blocked; real sending needs a booking link | OUT-069 |
| `SiteTests`, `SiteCleanupTests` | Addresses come only from the company's own site, with a record of the page; sites refusing solicitation are skipped; recruiting, newsletter, support and sales mailboxes are refused | OUT-070 |
| `LlmCheckTests` | The model check command works and shows the provider's error text | OUT-072 |
| `MeetingClaimTests` | "Happy to chat next week" is not counted as a booked meeting | OUT-073 |
| `TrialModelTests` | Real sending refuses the free NVIDIA trial | OUT-074 |

### Test 7: model check command

```bash
python -m outreach --db qa.sqlite3 --offline llm-check
```

**Expected:** a short JSON answer ending in `"json_ok": true`.

### Test 8: banned content, by hand

```bash
python -c "from outreach.guardrails import check_content; import json; s=json.load(open('config/campaign.example.json')); lead={'first_name':'Ana','company':'Acme','unsubscribe_token':'t'}; s['physical_address']='x'; print(check_content('A question for Acme','Hi Ana,\n\nOur pricing is low and we guarantee results.\n-- \nx', lead, s))"
```

**Expected:** the list printed includes `banned content` lines for the guarantee and the pricing. Ignore `unsubscribe link missing`: this quick check uses no real lead. Change the sentence to something ordinary, such as "We build software for growing companies.", and check that no `banned content` line appears.

### Test 9: lead collection from a website (optional, needs internet)

Create a file `sites.csv` with two lines:

```
website,company,segment,timezone
https://<a company site of your choice>,<its name>,test,America/Toronto
```

Then run:

```bash
python -m outreach --db qa.sqlite3 collect-sites sites.csv
```

**Expected:** a summary such as `{"sites": 1, "added": N, "skipped": 0 or 1, "unreadable": 0}`. The file may use `,` or `;` (Excel) as separator. If `unreadable` is above 0, those rows had no website the agent could read. Every address added must end in the company's own domain. Many sites publish no address at all: `added: 0` is then correct. Delete `qa.sqlite3` afterwards, because it may hold real addresses.

### Test 10: unsubscribe page and open pixel (T9)

```bash
python rehearsal.py
```

**Expected:** the last line says `11 of 11 checks passed`. It runs a simulated campaign against the real public server on your computer; no email is sent.

### Test 11: review interface (T6)

```bash
python review_ui.py
```

Sign in with your name and the access code from the terminal. All the data is fictional and is discarded at the end.

1. **Drafts:** approve one, edit one, reject one. Each must disappear from the list with a confirmation message.
2. **Replies:** choose "Record decision" and "Opt out".
3. **Proposals:** approve the change.
4. **Exceptions:** return the lead to the queue, and mark the unconfirmed email as "Not sent".
5. **Pause sending**, then **Resume sending** with a reason.
6. **Activity:** every decision above is listed with your name.

**Expected:** no step shows "Unknown decision" or another error. Press Ctrl+C in the terminal to stop.

## Recording the results

1. **Issue tracker:** **Abdou (M08)** is the tester for all the tasks: D1.3 and D2.1 to D2.7. Run the tests that cover each row, then change **Test status** from `Pending` to `Pass` or `Fail`:

   | Test | Covers |
   |---|---|
   | 1 and 2 | Every row marked Done |
   | 3 | D2.2 "Zero-hallucination gate" |
   | 4 | D2.5 "Reply classification" |
   | 5 | D2.7 "Repository" |
   | 6 to 9 | OUT-066 to OUT-074 (see the table in Test 6) |
   | 10 | OUT-050 and OUT-076 (T9 code; the online part stays open) |
   | 11 | OUT-048 and OUT-049 (T6) |

   Only set `Pass` for a row you have actually checked.
2. **Notes column:** add the date of your test and any problem you found.
3. **Stand-up notes:** tell Tomás Neto what you tested and when, so it goes in the "Testing" row of that day.
4. **Problems:** for anything that fails, open an issue on GitHub with the command you ran, what you expected, and what happened.
