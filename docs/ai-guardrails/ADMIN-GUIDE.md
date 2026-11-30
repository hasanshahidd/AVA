# AI guardrails — guide for bank administrators

CAIVA uses AI to help with some tasks: suggesting how important an asset is, explaining how a weakness could be
used, matching findings to controls, suggesting fixes, answering questions in ComplyChat and writing report text.
**AI guardrails** are the safety checks around those AI features. They decide what may be sent to the AI, check
what comes back, stop the AI from changing your data on its own, and keep a record of every AI call.

You find them in **Administration → AI Guardrails**.

![The Administration menu with AI Guardrails](img/01-admin-popover.png)

## The Settings page

![Settings](img/02-settings-1440.png)

**The strip at the top** sums it up: how many guardrails there are, how many are on, how many are locked, and the
last 30 days of AI calls (all, blocked, with hidden parts). Click **on**, **off** or **locked** to show only those
guardrails in the table (click **guardrails** to show all again). Click an AI-call number to open exactly the records
it counts, the same as on the Activity page. **About the engines** shows which open-source engines are installed.

**The table** lists the 12 guardrails in four groups, one line each. Each group band says how many of its guardrails
are on ("4 of 4 on").

| Group | Guardrail | What it does |
|---|---|---|
| Before the AI sees it | Hide personal data | Replaces names, e-mail addresses, phone numbers, national ID (CNIC) and card numbers before the text leaves CAIVA. You can also hide IP addresses and internal host names. |
| | Hide passwords and keys | Replaces passwords, API keys, tokens, private keys and database connection strings. |
| | Stop prompt attacks | Stops text that tries to trick the AI ("ignore your instructions", "reveal your system prompt"), also when it is hidden inside scan results or advisories. |
| | Stay on security topics | Flags questions to ComplyChat that are not about security, risk or compliance. |
| After the AI answers | Check facts against CAIVA data | A CVE number or IP address in the answer must exist in your findings or assets (or in the question). |
| | Check the answer's shape | When a feature expects structured data, the answer must be valid. |
| | Stop leaks in answers | The answer must not contain passwords, keys, personal data or CAIVA's own instructions. |
| | Label how sure the answer is | Every answer gets a High / Medium / Low label, shown in Activity. |
| What the AI may do | AI only suggests | The AI never changes data by itself. |
| | A person approves changes | Anything the AI proposes (for example a control match in CTEM) waits until a person accepts it. |
| | Allowed AI tools only | The AI may only use the tools on the list. |
| Record and limits | Record every AI call and keep within limits | Records every AI call; you can set a limit on AI calls per day, tokens per month and cost per month. |

On each line you choose:

- **On / Off**: the switch on the left.
- **Mode**, what it does when it finds something: **Block** (stop the AI call, or throw the answer away),
  **Hide** (replace the found text, then continue), **Warn** (continue, but show a warning in Activity) or
  **Log only** (continue and just record it).
- **Applies to**: all AI features, or only some (click it to choose).

**Click a guardrail** to see it in the panel on the right: what it does, which AI features it applies to (tick
**All AI features** or pick them one by one), its options (for example *Also hide IP addresses and internal host
names*, *Also ask the AI to double-check*, the allowed tools list, or the daily and monthly limits with what has been
used so far) and the engine it runs on.

When something is blocked, the feature does what it does when AI is not available. For example the asset
importance suggestion falls back to CAIVA's built-in rules. Nothing breaks.

### Locked guardrails

Seven guardrails are **locked on** for every organisation: Hide personal data, Hide passwords and keys, Stop prompt
attacks, Check facts, AI only suggests, A person approves changes, and Record every AI call. They show a small lock
(hover it: *Locked on: only an Administrator can change this*). Only a user with the **Administrator** role can change
them. For other users their controls are greyed out; if they try anyway, CAIVA refuses and says why.

![A locked guardrail for a non-Administrator](img/12-locked-non-admin.png)

### Save, Cancel, Reset

The buttons are on the right of the strip. The strip also says how many changes are not saved yet.

- **Save** stores your changes. They apply to new AI calls within 30 seconds.
- **Cancel** throws away changes you have not saved.
- **Reset to defaults** puts everything back to the safe defaults (click twice to confirm).

Every save is written to **Audit Logs** with what changed, who changed it and when.

### Test a prompt

Click **Test a prompt** on the strip to try any text without using the AI. Pick the AI feature, type a prompt or
click an example (**Personal data**, **Prompt attack**, **Off-topic**; the examples use made-up text), and click
**Run**. The test uses the settings on screen, even if you have not saved them yet, so you can try a change first.
Each test is recorded in Activity.

The result shows the **Overall result** (Passed, Hidden, Warned or Blocked), the text **Before** and **After** the
checks with every hidden part marked (for example `<EMAIL_ADDRESS>`), and one line for each guardrail that acted.

![Test a prompt](img/05-test-a-prompt.png)

Paste an AI answer in the second box to see the answer checks too (facts, leaks, shape, confidence label):

![Answer checks](img/06-test-answer-checks.png)

## The Activity page

![Activity](img/07-activity-1440.png)

Activity shows every AI call in the last 7, 30 or 90 days: the strip at the top counts how many were blocked, had
parts hidden, got a warning or passed, and the tokens and cost; below it, which guardrails acted, which AI features
were used and the calls per day; then the records themselves.

**Every number can be clicked.** It opens the exact records it counts, with the same total. From there,
**Open in register** shows them in the Records list at the bottom of the page, and the browser **Back** button
returns you to exactly where you were.

![Clicking "Blocked" opens the blocked calls](img/08-drill-blocked.png)

Each record says when, who, which AI feature, the result, what each guardrail did, tokens and cost. **The
records never contain the text that was sent to the AI or its answer** — only what the guardrails did.

## Good practice for a bank

1. Keep the seven locked guardrails on with their default modes.
2. Set limits under **Record every AI call and keep within limits** that fit your budget.
3. Look at Activity once a week: many **Blocked** prompt attacks can mean someone is testing the system; many
   **fact check** warnings mean an AI answer should be read with care.
4. Use **Test a prompt** before you change a setting.
5. Leave **Also ask the AI to double-check** off unless you need it: it makes one extra AI call per request.
