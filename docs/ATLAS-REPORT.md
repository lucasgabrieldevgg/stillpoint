# How ATLAS was used to build Stillpoint

A full report: what was consulted, what it changed, what it did not catch, and what ATLAS
itself should improve. Written after the build, from the records of that build (research
files, measurements and the commands that produced them), not from memory of how it "felt".

ATLAS version used: **0.7.0**, knowledge snapshot **2026-12-12**
(`agent-pack/version.json`, read at the start: it matched the version named in the task).

---

## 1. The short version

ATLAS changed three things in this project that would otherwise have gone wrong, and it left
one thing uncovered that cost the owner a real day of trust: **the app looked dead when the
automatic was turned on**. That bug was not an ATLAS bug; it was ATLAS's verification rule
("evidence in this session, not a plausible explanation") that had *not* been applied to that
specific claim. The lesson is in section 5.

What ATLAS is good at here: it is a **router with a memory**. It does not write the app; it
stops the agent from guessing. The value showed up in four places:

| Where | What ATLAS gave | What it changed in the product |
| --- | --- | --- |
| `protocols/research-routing` | primary sources first, dated, license-aware | 106 source files read from kernel, systemd, freedesktop, Flathub, Chromium, Android docs instead of blog posts about "free RAM" |
| `protocols/verification-and-evals` | the evidence gate (claim → evidence, "should work" does not count) | 5 real bugs found only because the code was run against the kernel, not because it read correctly |
| `professions/design-ux` | hierarchy, ≤2 typefaces, one accent, contrast ≥ 4.5:1, no emoji, motion that informs | the whole visual identity (one amber accent, Inter + Silkscreen, a pressure ring instead of a dashboard) |
| `agent-pack/professions/projects-product` + `task-lifecycle` | restate the request, find the ambiguity, approve before irreversible work | the product was re-aimed from "monitor" to "real manager" before any code was written |

---

## 2. How the work was organised (and how ATLAS shaped it)

The order followed ATLAS's entry ritual: `llms.txt` → `AGENTS.md` → one protocol per need →
one professional formation per category, never the whole pack.

```
llms.txt              index: where things are
AGENTS.md            seven laws; #1 evidence, #3 approval, #5 honest limits
agent-awareness      capability inventory before touching the machine
task-lifecycle       what the owner actually asked for (pt-BR, informal)
research-routing     which source, how deep, how to cite
security-and-consent what may be touched (no secrets, no root, ask first)
verification-and-evals how "done" is proven
token-economy        read the map, then one file, not the pack
professions/          projects-product, code-engineering, testing-qa, security, ai-agents
```

Three of those laws changed concrete decisions:

- **Law 3 (approval at consequential boundaries).** The idea of tuning `vm.swappiness`,
  zram and disk readahead was researched, costed and then **not** done: it needs root,
  changes the whole machine, and the owner never approved that exact action. It lives in
  the README as a "what it deliberately does not do" list instead of as a hidden default.
- **Law 5 (honest limits).** The Windows port says it is an *estimate* and lists what was
  never tested on a real Windows machine, because ATLAS forbids presenting a port as
  verified when no reproducible test exists on that host.

---

## 3. Where ATLAS helped, concretely

### 3.1 It refused to let "free memory" be the product

The owner asked for an app that "frees memory automatically". Research routing (kernel
docs, `linuxatemyram`, PSI documentation) showed that on Linux the number people watch is a
lie: the kernel already reclaims page cache, and `MemFree` low is normal. Realising this
*before* building is the single biggest save of the project: a "memory booster" would have
been a pretty app with buttons that do nothing (exactly what the owner later rejected in her
own words: "if it only shows information instead of managing something, would it be useful?").

### 3.2 It forced measurement on the actual machine

Every number in the README comes from this laptop (Celeron 3205U, 3.7 GiB, HDD). The
evidence file `RESEARCH-EVIDENCIA.md` keeps `[fact] / [synthesis] / [unknown]` labels, and
ATLAS's evidence gate is why it exists:

| Measured | Result |
| --- | --- |
| Brake on a 700 MB app under pressure | app 700 → 401 MB, system free 1361 → 1598 MB, nothing killed |
| Automation under real pressure | memory stalls 67.2 % → 36.1 % |
| Stillpoint's own cost | ~60 MB and ~240 ms per cycle |
| 5 bugs found by running, not reading | cgroup path prefix, `write()` on cgroup files, duplicate app identities, `SELF_PID` reset, and the PSI totals bug (section 4) |

### 3.3 The design formation gave a language for "not ugly, not loud"

`professions/design-ux` turned an aesthetic argument into rules that could be checked:
one accent colour, two typefaces, 8-pt grid, contrast verified, motion 150–250 ms that
carries information (the ring breathes faster when pressure rises), no emoji as icon, no
generic purple gradient. The result passed the owner's own bar ("if it's a real manager, at
least make it beautiful") without a redesign later.

### 3.4 Code-engineering formation kept the layers honest

`collector` (measure) → `manager` (real actions on cgroups) → `director` (decide) → `ui`
(show). Because each layer has one job, the same decision engine now also serves the Windows
port, and the tests can exercise the rules without a screen.

---

## 4. Where it failed, and what that failure was (honest section)

**The bug the owner found by hand:** "when I turn the automation on or off, it looks like it
stops collecting data and does nothing."

Two real causes:

1. The self-correction guide read how long the kernel says the system spent stalling,
   but the collector never parsed that field (`total=` in `/proc/pressure/*`). So the first
   automation cycle raised `AttributeError`.
2. A GTK timer callback that raises is **silently dropped**. The window kept showing the
   last numbers forever, which from outside looks exactly like "it stopped working".

Both were fixed, and now:
- the collector parses the accumulated stall time (verified against the kernel file);
- the measuring cycle and the automation run inside guards that say on screen what failed
  ("I could not measure right now. The numbers on screen are the last ones I could read…")
  and keep retrying;
- two regression tests read the real kernel file and assert the guards exist, and a simulated
  failure was run to see the honest message.

**Why ATLAS did not catch it before the owner did:** the verification protocol was applied to
"brake releases memory" (measured, table above) but **not** to "the automatic survives a real
cycle with the real collector". The tests used fake snapshots, and a fake snapshot is
written by the same person who wrote the code — it had the field the collector lacked.
That is the classic trap ATLAS warns about ("a plausible explanation is not evidence"), and
it slipped through at exactly the layer where a fake was easier than the real thing.

---

## 5. What could improve in ATLAS (concrete, in priority order)

1. **A protocol for "walk one real cycle".** The evidence table covers unit tests, sites and
   sources, but not "the app's main loop ran once against real data". A short rule would be
   enough: *for any long-running app, prove one full cycle with the real data source, not
   with fixtures; a fixture written by the author cannot prove the author's contract.* This
   project is the example: it would have caught the bug in minutes.
2. **"Timer/callback that dies silently" as a known weak point.** Every GUI toolkit (GTK,
   Qt, Tk, Electron) drops or swallows callbacks that raise. A checklist item — "every
   recurring callback is guarded and reports its failure somewhere visible" — fits under
   `verification-and-evals` and would be reused by any desktop project.
3. **Make the handoff template mandatory at any context reset.** This session was compacted
   mid-work. The handoff that survived was good, but it could have carried the open
   question ("the automatic was never run end-to-end") instead of only the "current work"
   line, which is what would have sent the agent back to verify it.
4. **A tester formation, or a section inside testing-qa, about the user's own words.** The
   best bug report of the project was five words from the owner. A rule such as "turn every
   owner complaint into a reproduction step before replying" is cheap and high yield.
5. **Version and changelog as a habit, not a release event.** `0.7.0` says what to do
   differently, which is excellent; but there is no "what to do when an agent is mid-task".
   A short "migration note" block ("if you loaded 0.6.x, re-read token-economy") would help
   long sessions that start on one version and finish on another.
6. **Cost of the ritual at small scale.** For this project the ritual was worth it, but the
   reading list is long for a one-file script. ATLAS already says "proportionality"; making
   that concrete ("a ≤1-file task reads at most: index + 1 protocol") would save tokens.
7. **Search quality across languages.** The pack is bilingual; queries in Portuguese found
   the right notes, but a couple of pt-BR terms matched English notes only through their
   summary text. Keeping a small pt-BR → English synonym list per area (like the one added
   in 0.7.0 for "economia/compacta") is the fix, and it works.

---

## 6. What I would do differently next time (as the agent)

- **Run the app, then look at it.** Every visual decision here was checked with a screenshot
  at the real viewport, but the *behaviour* of the automatic was checked only with fake
  data. The rule I will keep: measure the engine with fakes, **but also** run the engine with
  the real collector once, with the real screen, before saying it works.
- **Ask "what would make this look dead?"** before delivery. Silent callbacks, dropped
  timers and swallowed exceptions are the three usual suspects on any desktop app.
- **Keep the owner's words as the acceptance test.** "It looks like it does nothing" is a
  better spec than any checklist; it should be turned into a reproduction step immediately.

---

## 7. What ATLAS could not know (and should not be blamed for)

- **This machine's facts.** ATLAS is general guidance; every specific number (the HDD that
  fails reads for 31 s, zram coming from `zram-tools`, no `systemd-oomd` installed) came from
  measuring this laptop, not from the pack.
- **Package versions.** The kernel, GTK and XFCE behaviour of Linux Mint 22.3 is documented
  in primary sources that ATLAS routes to, but the pack does not carry them; it points.
  That is the right design, and it means the agent must always check the host.
- **The owner's taste.** ATLAS gives rules (one accent, no emoji); the final "bonito" is the
  owner's judgement, and she said it in her own words each time. No pack can shortcut that.

## 8. Verdict

- **Used as intended:** yes. Entry ritual, routing, formations, evidence gate, security
  and consent — all of it shaped real decisions, not just text.
- **Would I build this again with ATLAS:** yes, and the first thing I would add is
  item 1 of section 5, because that is where this build paid the price.
- **Not checked:** the Windows port on a real Windows machine (listed honestly in
  `WINDOWS.md`), and the automatic under a long real session (hours) — only short real runs
  were done here.
