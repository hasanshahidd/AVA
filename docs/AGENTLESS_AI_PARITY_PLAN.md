# Agentless AI = agent AI: parity plan (2026-12-17)

Owner rule: the agent and agentless may read differently, but every AI field the agent gives, agentless gives too,
same shape, same completeness. LOCAL ONLY on `ai-gov-gaps-2026-12-16` until the owner tests and says go. Then the
same changes are handed to the "GRC UI & VUL & discovery" session for universal CAIVA (CAIVA first, then universal).

## Done and verified (local, uncommitted)

| # | Fix | Proof |
|---|-----|-------|
| 1 | A scan was thrown away when two machines share a hostname (CIS connection name clash, then the DB session was dead). Name gets the IP; registration runs in its own savepoint. | Reproduced on HP-PC (clash with the WSL VM "HP-PC"); test added |
| 2 | Every Windows stdin read (AI keys, software reads) failed: `&` unquoted, cmd.exe split the command. | Reproduced locally through cmd; keys reader now runs over WinRM |
| 3 | AI chat sessions failed on Windows: listing script over the ~8 KB command line. Now sent through stdin. | 1,190 session files listed on HP-PC over WinRM |
| 4 | Owner rule: a PC its agent connected (`origin_source = agent`) is never logged into by agentless. Connections row shows "Connected by agent · Asset #N", no Connect; server answers 409 before saving a login; discovery runs skip it. | Screen + 409 checked on HP-PC |
| 5 | Connect box did not open for an in-inventory row matched as "review". | Opened on HP-PC |

Patch for universal: `scratchpad/parity/agentless_windows_fixes.patch`.

## Still different (to build)

| # | Gap | Agent does | Agentless today | Build |
|---|-----|-----------|-----------------|-------|
| A | AI keys in project files | Bounded sweep of every user home and every fixed drive root for `.env` / code files (`ai_keys_rules.json` "sweep": max files, depth, seconds, skip dirs) | Only environment variables + the AI tools' own config files | Same sweep as a read-only script: PowerShell (Windows) and POSIX sh (Linux/macOS), same rules file, same limits, same fingerprint-only output |
| B | AI tools from IDE extensions (e.g. Claude Code in VS Code) | Reads `ide_ext` from VS Code / Cursor / JetBrains extension folders | Not read | List extension folders per home, match `ide_ext` |
| C | AI tools from installed programs (e.g. Microsoft Copilot) | Matches the installed-programs list (`match` / `needles`) | Not matched in the AI reader | Match the program list the same scan already reads |
| D | Python AI library user (Linux) | Users who have it | `[]` | Record the home the dist-info was found in |
| E | Ollama model folder (`root_label`) | Set | Missing | Return the root label with each model |
| F | Program path on AI network rows | Full path | Missing | Read `/proc/<pid>/exe` (Linux), process path (Windows already has it) |

Not gaps: Msty (was running when the agent read yesterday, not running now).

## Verify (each gap, then all together)

1. Unit tests per reader (script text + parser), the existing AI / discovery suites green.
2. Same machine, same minute, live agent readers vs agentless readers, field by field:
   WSL Ubuntu test host (root and non-root login) and this Windows PC (agentless to a file only: it is agent-connected).
3. Screen: a not-agent host connected agentless shows the same AI tab / AI Observability rows as the agent.

## Order

A (keys sweep) → B + C (tools) → D + E + F (Linux fields) → full side-by-side on both machines → hand the
final patch to the universal session.

## Status 2026-12-17 evening (local only, nothing committed or deployed)
All gaps above are built. Tests: test_ai_agentless, test_ai_net_usage, test_ai_keys_agentless all pass.
The rest of the backend suite fails the same tests on the untouched branch head (6 files that do not load,
19 tests in pentest/ITSM/licence/scan-tool areas), so none of it comes from this work.

- **Linux (WSL test box):** agent vs agentless are the same field by field for codex, cursor, ollama (with its
  model) and py-openai; GPU the same; keys 3 = 3. Network: agentless now looks names up on the box itself, as the
  agent does (20 s cap); a live side-by-side of one connection was not caught, because test connections close in seconds.
- **Windows (this PC over WinRM, 192.168.1.3):** 14 AI items, the agent has 16. Same on 12, including all 9
  Python libraries and Claude/Claude Code with their MCP servers. Differences:
  codex running (it was open when the agent last reported); cursor/ollama version (comes from the
  software list, which the AI-only test run does not load); copilot/msty (from the software list too).
  Keys: agentless found all 60 of the agent's, plus 27 more in folders the agent's time-limited search did not reach.
- **Office Wi-Fi discovery (192.168.1.0/24):** 6 devices; this PC is "Ambiguous match" only because the local
  WSL test asset has the same name (HP-PC). Agentless never logs in to an agent-connected PC (409, tested).
- **Next:** owner removes the agent from this PC, then agentless-only check; then live check (owner go); then hand over.

## Agentless-only test 2026-12-18 (local)
Local agent record #359 deleted; Wi-Fi scan found this PC as new asset #368; Connect with saved login "test" read it.
Gap found and fixed: agentless had no per-user install reader. Ported the agent's aiWinInstallsPS + MatchInstall
(`_PS_INST`, `_install_rows`, `_match_install`); now Cursor 3.33.34, Ollama 0.40.21, Claude, ChatGPT, Copilot carry
versions and users like the agent. Msty: not installed on this PC any more (agent list was stale).
Left: Copilot (Store app) shows no user over WinRM; live check (owner go); hand over.
