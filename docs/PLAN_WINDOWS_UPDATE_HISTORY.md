# Plan: real names for every Windows patch (Windows Update history)

Status: PLAN, waiting for owner OK. Nothing deployed. Everything is checked locally first.

## The problem
The Installed patches list comes from `Get-HotFix`. It gives only the KB number, "Update" / "Security Update", and a date.
Microsoft publishes nothing for some KBs (no security-guide entry, no support article), so those show no details.
On HP-PC that is 3 of 7: KB5135565, KB5135000, KB5132688.

## What Windows itself knows (checked on this PC, read-only, no admin)
| Source | What it gives | Example from this PC |
|---|---|---|
| Windows Update history (`Microsoft.Update.Session` → `QueryHistory`) | title, date, succeeded/failed, support link | KB5135000 = "2026-11 Critical Update"; KB5137282 = "2026-12 .NET Framework Security Update" (one failed attempt, then installed) |
| Same history: updates Get-HotFix never lists | Defender platform and definitions, Malicious Software Removal Tool, .NET, drivers | KB4052623, KB890830, KB2267602, an audio driver update |
| Component store (CBS registry, read-only) | what kind of package a KB is | KB5143579 = cumulative update; KB5137299 = .NET rollup; KB5135000 = standalone |

Limits, said plainly:
- KB5135565 and KB5132688 appear in **neither** local source, and in no public Microsoft source.
  They will show what we know: "Security Update, installed 2026-12-11; Windows records no name for it".
- The history's "description" text is generic boilerplate, so we will not show it. The title is the useful part.

## One shape, both paths (owner rule: agent = agentless)
Both paths fill `platform_properties.windows_update` the same way:
- `installed_hotfixes`: `[{id, type, installed}]`, as today (agentless already has it). The agent must send it too.
- `update_history` (new): `[{kb, title, date, result, kind, support_url}]`, the last 200 entries.
  - `result` is one of succeeded / failed / in_progress / aborted.
  - `kind` is one of cumulative / dotnet / servicing_stack / defender / msrt / driver / feature / other.

## Changes
1. **Agentless** (`agentless_inventory.py`, the `windows_update` block): add the history read and the CBS kind read to the same PowerShell script.
2. **Agent** (`agent/main.go`): one new collector sending the same `windows_update` object, plus `installed_hotfixes` with type and date.
   - This needs a new agent version, 1.4.7.
   - Coordinate the version number with the AI-usage session, which also releases agent builds.
3. **Backend**:
   - The patch-details endpoint adds Windows' own title/kind for this asset when Microsoft has nothing.
   - The register keeps using the full list.
   - Tests for the parsing and the merge.
4. **Screen**:
   - The Installed patches list gets a Name column and a kind chip (Cumulative / .NET / Defender …).
   - A second view in the same window, "Update history", marks failed installs in red.
   - Patch details show Windows' name first, then Microsoft's change list.

## Local checks, in order (no deploy at any step)
1. Run the new PowerShell block on this PC and check the JSON (read-only).
2. Run the backend unit tests: parsing, merge, the same shape from the agent and agentless.
3. Build agent 1.4.7 locally and run it once on this PC against the **local** backend (:4101).
   The owner signs in to the local UI to give the agent its enrol token.
4. Open HP-PC in the local UI (ava.localhost:3000) and check:
   - every patch has a name or an honest "no name";
   - failed installs show;
   - the details window has padding.
5. Agentless over WinRM: this needs WinRM on a Windows test machine.
   **Owner decides which one**: this PC (turning WinRM on is a system setting) or a lab VM.
6. Owner looks at it locally. Only after that: deploy, then release agent 1.4.7.

## Also waiting for the local check (built, committed, not deployed)
The patch-details fixes: padding, Microsoft's real change list plus the update it builds on, this PC's build and install date, the honest empty state, telemetry category chips, the patch-note filter.
Commits 337e45c6, f6a16c92, 4252abb8 on `feat/patch-details`.
