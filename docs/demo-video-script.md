# Demo video script (<5 minutes)

Target runtime **4:30**. Screen recording + English voiceover.
Numbers are from the real Meko run on 2026-12-28
(`results/results-real-meko.json`); say the metering caveat out loud —
judges reward honesty about it.

## 0:00–0:35 — The problem

**On screen:** title card "ContextCon Ticket Memory — support agents that
remember the verified fix", then three tickets about the same broken-item
refund in different words (TKT-001/002/003 from `data/tickets.json`).

**Voiceover:**
"Support teams answer the same problem again and again, phrased
differently every time. A stateless agent re-reads the full history and
every policy for each ticket — and re-makes the same citation mistake
every time. We gave three agents one shared memory in Meko, and only let
verified fixes into it."

## 0:35–1:20 — Architecture

**On screen:** README flow diagram; highlight `context_search` at triage
and the QA gate before `memory_add`.

**Voiceover:**
"Triage, resolution and QA agents share one Meko datapack. Every ticket
starts with a context_search. A hit is reused only if its stored category
matches triage. And nothing is written back until QA approves it — so
memory holds verified fixes with corrected policy citations, not drafts."

## 1:20–2:40 — Live run

**On screen:** terminal, `export MEKO_API_KEY=…` (key blurred / not shown),
`python3 run_real_meko.py --datapack-name demo-run`. Let the first ~6
ticket lines print; zoom on TKT-001 (miss, stored) then TKT-002/003
(hit, real scores). Speed-ramp the rest.

**Voiceover:**
"Thirty synthetic tickets: ten problems, three wordings each. First
occurrence: no memory hit, the agents work it out, QA approves, and the
fix is stored with memory_add. Same problem, different words: context
search finds it — these are the real Meko scores — and resolution reuses
the verified fix directly."

## 2:40–3:50 — Results

**On screen:** results table from README; then `results/run-output.txt`
SUMMARY block.

**Voiceover:**
"All twenty repeat tickets hit memory, and all twenty matched the correct
problem group. Metered context dropped from 133,451 to 19,594 — 85.3%
less — and steps from 252 to 154. QA revise events fell from 21 to 7:
with memory, the corrected citation is inherited; without it, the same
error is re-made on every ticket. Forty-one real Meko calls, search
latency about one second on average."

## 3:50–4:30 — Honest limits + close

**On screen:** README Limitations section.

**Voiceover:**
"Plainly stated: our agents are rule-simulated, so tokens are metered as
characters over two, identically on both paths — this measures context
read, not an LLM bill. The baseline is an upper-bound no-memory path.
Swap the rule agents for an LLM and the same Meko layer carries over:
search first, QA-gate the write-back, reuse the verified fix. Code and
full per-ticket data are in the repo. Thank you."

## Recording checklist

- [ ] Fresh datapack name for the demo run; do not show the API key
- [ ] Terminal font large enough to read ticket lines at 1080p
- [ ] Total runtime under 5:00 (target 4:30); captions on
- [ ] No real customer data on screen — synthetic tickets only
