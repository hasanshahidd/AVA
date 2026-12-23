# CAIVA Data Guard (Chrome and Edge)

Stops secrets and customer data from being sent to AI websites. When someone pastes, drops or sends text with a card
number, CNIC, IBAN, password or key on ChatGPT, Claude, Gemini, Copilot, DeepSeek or any other site on CAIVA's AI
website list, the extension warns or blocks **before** the text reaches the site, by the rules the admin sets in CAIVA
(AI Governance > Data Protection > Browser).

- **Block**: the paste or send is stopped. The dialog offers *Mask and paste* / *Mask* (if allowed) or *Cancel*.
- **Warn**: the dialog offers *Mask*, *Send anyway* / *Paste anyway* (if allowed) and *Cancel*.
- **Too large to check**: a paste or message above 1 MB is not scanned; the strictest rule in the policy decides
  (any kind on block -> blocked, else any on warn -> a warning). Texts up to 1 MB are checked in their first 200,000
  and last 20,000 characters, so the tab never freezes (about 0.2 s at most).
- **Mask** replaces each value with a tag (`<CARD>`, `<CNIC>`, `<IBAN>`, `<NTN>`, `<PASSPORT>`, `<SSN>`, `<EMAIL>`,
  `<SECRET>`). On a paste the masked text is pasted at the cursor; on a send the message box is rewritten and the person
  presses Send again. The extension never sends a message by itself.

Manifest V3, plain JavaScript, no build step, no libraries, no remote code.

## Privacy: no text leaves the PC

- All detection runs inside the browser (`detect.js`). The text is never stored, logged or sent anywhere.
- Each decision is reported to CAIVA as an event with only: time, site host name, the kinds found with counts
  (`{"card": 1, "cnic": 1}`), the action (`blocked`, `warned`, `masked`, `sent_anyway`), the trigger (`paste`, `send`,
  `drop`), and the device name / user e-mail if the admin set them, the browser and the extension version. The service
  worker builds each event from fixed words and numbers only (`cleanEvent`), so a value cannot get into one.
- The dialog shows kinds and counts ("This message has 1 card number and 1 CNIC"), never the value itself. It lives in
  a closed shadow root, so the page cannot read or restyle it.
- When the extension is not set up, or the policy is off, it does nothing at all: no listeners on any page.
- On sites not on the policy's list (or on its `skip_sites`, checked first, subdomains included) the content script
  asks the service worker for the policy, gets nothing back and stops.
- The key stays with the service worker: `storage.local` is set to trusted contexts only (where Chrome supports it),
  and the content script never reads storage; it gets the policy by message, and only for its own site.

## What it detects (same rules as the CAIVA server)

| Kind | Rule |
|---|---|
| `secret` | private-key blocks; AWS `AKIA`/`ASIA`, GitHub `ghp_`/`github_pat_`, Slack `xox*`, OpenAI/Anthropic `sk-`, Google `AIza`, Stripe live keys; JWTs; Bearer tokens; `user:pass@` in URLs and database connection strings; `password=` / `secret:` / `api_key=` pairs |
| `card` | 13-19 digits (spaces or dashes allowed) passing the Luhn check; a bare 13-digit millisecond time stamp is not a card |
| `cnic` | `35202-1234567-1`; 13 digits without dashes only with "CNIC" / "ID card" / شناختی within 30 characters |
| `iban` | ISO 13616 with the mod-97 check, Pakistani `PK..` IBANs included, with or without spaces |
| `ntn` | `1234567-8` only with "NTN" / "tax" / "FBR" within 40 characters |
| `passport` | `AB1234567` only with "passport" within 40 characters (never `KB...` update numbers) |
| `ssn` | US SSN `123-45-6789` style, Presidio's rules for numbers never issued |
| `email` | e-mail addresses (off by default) |

The patterns are copied from `backend/grc/ai_gateway/detectors.py` + `rails/config.yml`,
`backend/grc/modules/ai_observability/leaks.py` and `backend/grc/modules/data_protection/detect.py`.
`test/vectors.json` holds texts the server's detectors were run on; the node tests check the extension finds the
same kinds and counts.

### Differences from the server

- An unquoted `password: value` counts only when the value looks like a password: a letter and a digit, or three kinds
  of character, not a placeholder, not a dotted name such as `self.password`. The server's recognizer takes any 4+
  characters, so "password: required" is a secret there and not here. A password of letters only
  ("password: Pakistan") is not caught by the extension.
- US SSN follows Presidio (the production server). The server's regex fallback, used only when Presidio is not
  installed, has no SSN pattern.
- `\d` is ASCII digits only; Python's `\d` also takes Arabic-Indic digits (٣٥٢٠٢).
- Masked text uses `<CARD>` and `<SECRET>`; the gateway stores `<CREDIT_CARD>` and `***`.

## Install for testing (Load unpacked)

1. Open `chrome://extensions` (Edge: `edge://extensions`), turn on **Developer mode**.
2. **Load unpacked** and pick this folder (`browser-extension/caiva-data-guard`), or unzip the file from
   CAIVA > Data Protection > Browser > *Download extension*.
3. Open the extension's **Options** (or the toolbar button > Setup): enter the server address (for example
   `https://caiva.example.com/api`) and a browser key (`cdp_...`) made on Data Protection > Browser > Keys.
   **Test connection** fetches the policy without saving; **Save** stores it and fetches the policy.
4. The toolbar button shows the status: connected / not set up, protection on or off, policy version, last sync,
   events sent today and waiting to send.

The server address must be `https://` (plain `http://` is accepted only for `localhost`).

## Bank rollout (GPO / Intune)

Two things are pushed by policy: the extension itself (force-installed) and its settings (managed storage, read by
`schema.json`). With managed settings the options page is read-only and the key is not shown.

### 1. Package and host the extension

The extension ID comes from the packing key, so pack once and keep the key:

1. `chrome://extensions` > **Pack extension** > pick this folder. You get `caiva-data-guard.crx` and
   `caiva-data-guard.pem`. Keep the `.pem` safe (it signs every later version); the ID shown after loading the `.crx`
   is the `<id>` used below.
2. Put the `.crx` and an update manifest on an internal HTTPS server:

```xml
<?xml version='1.0' encoding='UTF-8'?>
<gupdate xmlns='http://www.google.com/update2/response' protocol='2.0'>
  <app appid='<id>'>
    <updatecheck codebase='https://intranet.bank.pk/caiva/caiva-data-guard.crx' version='1.0.0' />
  </app>
</gupdate>
```

(Or publish it to the Chrome Web Store / Edge Add-ons as an unlisted item and use the store's update URL.)
Chrome and Edge install off-store extensions by policy only on managed (domain-joined or MDM-enrolled) Windows PCs.

### 2. Force-install

| Browser | Registry key (REG_SZ value `1`) | Value |
|---|---|---|
| Chrome | `HKLM\Software\Policies\Google\Chrome\ExtensionInstallForcelist` | `<id>;https://intranet.bank.pk/caiva/update.xml` |
| Edge | `HKLM\Software\Policies\Microsoft\Edge\ExtensionInstallForcelist` | `<id>;https://intranet.bank.pk/caiva/update.xml` |

GPO: Computer Configuration > Administrative Templates > Google Chrome (or Microsoft Edge) > Extensions >
*Configure the list of force-installed apps and extensions*. Intune: Settings catalog > Google Chrome / Microsoft Edge >
Extensions > the same setting.

### 3. Settings (managed storage)

String values under the extension's `policy` key; names as in `schema.json`:

| Browser | Registry key |
|---|---|
| Chrome | `HKLM\Software\Policies\Google\Chrome\3rdparty\extensions\<id>\policy` |
| Edge | `HKLM\Software\Policies\Microsoft\Edge\3rdparty\extensions\<id>\policy` |

| Value | Example |
|---|---|
| `server_url` | `https://caiva.example.com/api` |
| `key` | `cdp_<bank>.<...>` (from Data Protection > Browser > Keys) |
| `device_name` (optional) | the PC name |
| `user_email` (optional) | the user's e-mail |

The same values under `HKCU\...` set them per user (useful for `user_email`); machine values win where both exist.
CAIVA > Data Protection > Browser > Setup shows the ready policy JSON for Chrome and Edge.

PowerShell (run as SYSTEM, e.g. an Intune platform script or a GPO startup script):

```powershell
$id  = '<id>'
foreach ($root in 'HKLM:\Software\Policies\Google\Chrome', 'HKLM:\Software\Policies\Microsoft\Edge') {
  $p = "$root\3rdparty\extensions\$id\policy"
  New-Item -Path $p -Force | Out-Null
  Set-ItemProperty -Path $p -Name server_url  -Value 'https://caiva.example.com/api'
  Set-ItemProperty -Path $p -Name key         -Value '<paste key>'
  Set-ItemProperty -Path $p -Name device_name -Value $env:COMPUTERNAME
}
```

macOS / Linux use the same names in a JSON policy file, for example
`/etc/opt/chrome/policies/managed/caiva.json`:

```json
{ "3rdparty": { "extensions": { "<id>": { "server_url": "https://caiva.example.com/api", "key": "<paste key>" } } } }
```

Check on a PC: `chrome://policy` (or `edge://policy`) lists the extension's policy; the toolbar button shows
"Set by: Organisation policy".

## How it works

| File | Role |
|---|---|
| `manifest.json` | MV3; permissions `storage`, `alarms`; host access to all sites (the server's list decides where it acts) |
| `schema.json` | managed-storage schema: `server_url`, `key`, `device_name`, `user_email` |
| `background.js` | service worker: config (managed first, else options page), `GET /data-protection/browser/policy` on start and every `refresh_minutes` (alarm), cache in `storage.local`; event queue (max 500, batches of 100) sent to `POST /data-protection/browser/events` with backoff 1, 2, 4 ... 60 minutes. All state is in storage, so the worker can be stopped at any time |
| `detect.js` | the detectors: `findAll(text) -> [{kind, start, end}]`, `mask(text, hits)` |
| `policy.js` | checks the policy answer, site matching, `decide(policy, hits) -> block / warn / allow` |
| `content.js` | capture-phase listeners on AI sites: `paste`, `drop` of text, `keydown` Enter (not Shift+Enter, not during IME composition), form `submit`, click on a send button; the composer's text is scanned at send time as the backstop |
| `dialog.js` | the dialog: closed shadow root, `aria-modal`, focus trap, Esc = cancel, Enter = the focused button (the primary first) |
| `options.*`, `popup.*` | setup page with *Test connection*; status popup |

Policy fetch: a network error or a refused key (401/403) keeps the last good policy, so protection keeps working with
the last rules; the popup shows "Key refused: ask IT for a new key". A policy that is off removes it. Events from a
page whose host is not a valid host name, IP, `localhost` or one-word intranet name are not queued; the server answers
`{stored, skipped}` for a batch. "Send anyway" lets exactly one send of that text through, within 30 seconds.

## Tests

```
cd browser-extension/caiva-data-guard
node --test
```

`test/detect.test.js` (detectors, false-positive guards, masking), `test/policy.test.js` (policy checks, site
matching, decisions), `test/background.test.js` (service worker with a fake `chrome`: config order, 401, queue,
backoff, no text in events), `test/vectors.test.js` (the shared server vectors).

## Known limits

- **Files are not scanned**: an uploaded or dropped file (PDF, Excel, image) goes through; only text is checked.
- Text typed and sent is checked at send time; a site that sends on every keystroke (none of the main AI chats do)
  would not be covered.
- Send buttons are found by a send-like signal only: a `send` / `submit` label (aria-label, title, data-testid, id,
  text), a form's submit button, or the last usable button of the box that holds the composer. A site that sends
  from another control is covered by the Enter check and the form submit only.
- In a text between 220,000 characters and 1 MB, the middle part is not checked.
- Editors inside **closed** shadow roots cannot be read; open shadow roots are handled.
- Only the top frame is watched (AI chats run their composer there).
- A person can turn the extension off in an unmanaged browser; force-install by policy to prevent it.
- Secrets written as prose ("the password is my dog's name"), split across messages, or encoded are not detected;
  names are not detected in the browser (gateway / observability only).
- Masking keeps the text around a value; a value written in an unusual format (card digits split by dots) is not seen.
- The key is kept in `chrome.storage.local` when entered on the options page; use managed policy on bank PCs.
