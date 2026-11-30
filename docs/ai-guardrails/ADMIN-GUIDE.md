# AI guardrails — guide for bank administrators

CAIVA uses AI to help with some tasks: suggesting how important an asset is, explaining how a weakness could be
used, matching findings to controls, suggesting fixes, answering questions in ComplyChat and writing report text.
**AI guardrails** are the safety checks around those AI features. They decide what may be sent to the AI, check
what comes back, stop the AI from changing your data on its own, and keep a record of every AI call.

You find them in **Administration → AI Guardrails**.

![The Administration menu with AI Guardrails](img/01-admin-popover.png)

## The Settings page

![Settings](img/02-settings-1440.png)

The 12 guardrails are in four boxes:

| Box | Guardrail | What it does |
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

For each guardrail you choose:

- **On / Off** — the switch on the left.
- **What it does when it finds something**: **Block** (stop the AI call, or throw the answer away),
  **Hide** (replace the found text, then continue), **Warn** (continue, but show a warning in Activity) or
  **Log only** (continue and just record it).
- **Applies to** — all AI features, or only the ones you tick.

When something is blocked, the feature does what it does when AI is not available — for example the asset
importance suggestion falls back to CAIVA's built-in rules. Nothing breaks.

### Locked guardrails

Seven guardrails are **locked for banks**: Hide personal data, Hide passwords and keys, Stop prompt attacks,
Check facts, AI only suggests, A person approves changes, and Record every AI call. They are on by default.
Only a user with the **Administrator** role can change them. Other users see a lock and the controls are greyed out;
if they try anyway, CAIVA refuses and says why.

![A locked guardrail for a non-Administrator](img/12-locked-non-admin.png)

### Save, Cancel, Reset

- **Save** stores your changes. They apply to new AI calls within 30 seconds.
- **Cancel** throws away changes you have not saved.
- **Reset to defaults** puts everything back to the safe defaults (click twice to confirm).

Every save is written to **Audit Logs** with what changed, who changed it and when.

### Test a prompt

At the bottom of Settings you can try any text without using the AI. CAIVA shows exactly what the AI would
receive and what each guardrail did. The test uses the settings on screen, even if you have not saved them yet,
so you can try a change first.

![Test a prompt](img/05-test-a-prompt.png)

Paste an AI answer in the second box to see the answer checks (facts, leaks, shape, confidence label):

![Answer checks](img/06-test-answer-checks.png)

## The Activity page

![Activity](img/07-activity-1440.png)

Activity shows every AI call in the last 7, 30 or 90 days: how many were blocked, had parts hidden, got a warning
or passed; which AI features were used; which guardrails acted; calls per day; tokens and cost.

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
