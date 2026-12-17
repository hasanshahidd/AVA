# Agentless + agent at 1,000 PCs: speed-up plan (2026-12-18, for owner OK)

## Measured today (this PC over WinRM, local)
One agentless read waits on 5 steps, one after another (4.3 min):
software+hardware 10 s · deeper sections 38 s · no-login programs 70 s · every program in depth 79 s · AI tools 63 s.
Then 3 jobs run side by side in the background (about 4 more min): network watch (4 min by design), key search, chat files.
Nothing shows on screen until all 5 steps finish (one save at the end). The Connect/Reconnect request waits for all of it.

## What that means at 1,000 PCs today
- A run reads PCs one at a time, max 512 per run: 1,000 PCs = about 70 hours per round, and half are left out.
- Each PC starts 3 background threads with no shared limit; with the database pool at 20+20 on one server process,
  a large run can starve the screens.
- Chats from agentless refresh only when the PC is scanned again (campaign: hourly at best). The agent: every minute.

## Plan
1. **Many PCs at once.** A run reads N PCs side by side (default 8 on today's server, a setting; more with a second
   worker). Remove the silent 512 cap: carry the rest over to the next tick.
2. **Show as you go.** Save after each step: software and hardware appear after about 10 s, then each further part.
   The PC row shows "reading: AI tools…" while the rest is still running. Connect/Reconnect answers at once and reads in the background.
3. **Faster per PC.** Run the independent steps side by side on separate WinRM shells (about 4.3 → 1.5 min).
   Re-read "every program in depth" and no-login programs only when the software list changed, or once a day.
4. **One shared queue** for the background jobs (network, keys, chats) with a fixed limit, instead of free threads.
5. **Chats keep updating.** For PCs already connected by agentless: a light "new chat lines only" read every 10 min
   (bounded, skips PCs that are off). Every-minute updates stay an agent feature: at 1,000 PCs, remote logins every
   minute would load the network and the PCs.
6. **PC changes address.** Already works when a campaign runs on a schedule: the PC is found again by name/MAC and
   re-read. Add: the 10-min chat read follows the PC by name when its address changed; warn when a campaign is
   manual-only (then nothing re-reads it).
7. **Agent side.** Each PC does its own work; the server only receives. Before promising 1,000: a local load test
   with 1,000 simulated agents (heartbeat 5 min, chats 1 min, network 5 min). Expected result: today's single
   2-vCPU process needs a second worker.

Estimate after 1–4: 1,000 PCs in about 2–3 hours per round on today's server, first data per PC in about 10 s.

## Not changed
What is read and the result shape: agent result = agentless result stays the rule; this only changes order and speed.
