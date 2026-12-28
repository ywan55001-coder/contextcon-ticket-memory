# ContextCon Ticket Memory

**Support agents that remember the verified fix, not the whole history.**

Three agents — triage, resolution, QA — handle customer-support tickets
with [Meko](https://mekodata.ai) as the shared context layer. Every ticket
starts with a Meko `context_search`. Only a QA-approved fix is written back
with `memory_add`, so the next ticket about the same problem, in completely
different wording, reuses the verified fix and its corrected policy
citation instead of re-reading every past ticket and policy.

Built for ContextCon: Remember Everything (HackerEarth, hosted by
YugabyteDB). All data is synthetic: 30 fictional tickets (10 problem
groups × 3 wordings) and 18 fictional policies in `data/tickets.json`.
No real customer data anywhere.

## Results (real Meko run, 2026-12-28)

Measured on the live Meko MCP endpoint (`https://mcp.mekodata.ai/mcp`),
datapack `contextcon-synthetic-20261228-b`. Full per-ticket data:
[`results/results-real-meko.json`](results/results-real-meko.json),
console log: [`results/run-output.txt`](results/run-output.txt).

| Metric | With Meko memory | No-memory baseline |
|---|---|---|
| Repeat tickets reusing a verified fix | **20/20**, all 20 matched the correct problem group | 0/20 (nothing retained) |
| Total metered tokens | **19,594** | 133,451 (**85.3% less**) |
| Repeat ticket, avg tokens | 616.5 | 4,521.6 |
| Total agent steps | 154 | 252 |
| QA revise events | 7 (first occurrences only) | 21 (same citation error re-made every ticket) |
| QA final approval | 30/30 | 30/30 (after per-ticket revises) |

- Meko calls: 41 total (30 `context_search` + 10 `memory_add` +
  1 `datapack_create`), all succeeded. 10 verified fixes stored,
  one per problem group.
- Real `context_search` scores on repeat hits: 0.3176–0.5936.
  Search latency: avg 995.9 ms (min 752.9, max 2,073.9).
- Triage category accuracy: 30/30 (keyword scoring, see Limitations).

## How it works

```
ticket ─▶ triage agent ──context_search(force_source=memory, limit=3)──▶ Meko
              │ hit (stored category == triage category)      │ miss
              ▼                                               ▼
        resolution reuses verified fix              resolution searches
        + corrected policy citation                 policy FAQ, drafts reply
              └──────────────┬──────────────────────────────┘
                             ▼
                     QA agent verifies citation,
                     fix completeness, context
                             │ approve + was a miss
                             ▼
                     memory_add(verified fix) ──▶ Meko
```

Design choices that matter:

- **Write-back is gated by QA.** Unverified drafts never enter memory;
  only the approved (and, if revised, corrected) fix is stored, so repeats
  inherit the correction instead of repeating the mistake.
- **Reuse is gated by category.** A memory hit is reused only when its
  stored category matches the triage category, which keeps a similar-
  sounding ticket from another category out of the reply.
- **Memory records are structured text** (`group_id=… category=…
  policy_ref=… verified_fix=…`), so the resolution agent can parse the
  citation and fix back out of the retrieved memory.

## Run it

Requirements: Python 3.10+, a free Meko account
(<https://cloud.mekodata.ai>, Settings → API keys). No third-party packages.

```bash
export MEKO_API_KEY=<your Meko API key>   # never commit this; .env is gitignored
python3 run_real_meko.py                  # creates a fresh datapack, runs 30 tickets
python3 run_real_meko.py --datapack-name my-run-2   # re-run under a new name
```

The key is read only from the `MEKO_API_KEY` environment variable and sent
as `Authorization: Bearer …` to the Meko MCP endpoint. The run prints one
line per ticket (hit/miss, real search score, policy cited, QA verdict,
metered tokens, search latency) and rewrites
`results/results-real-meko.json`. Note: a fresh run also creates its
conversation via `conversation_create`, so its call count is one higher
than the recorded run, whose conversation pre-existed.

Offline demo (no key, local in-memory stand-in for Meko, same agents):

```bash
python3 agents.py
```

## Files

| Path | What |
|---|---|
| `run_real_meko.py` | Real-Meko runner: stdlib MCP client + agent loop |
| `agents.py` | Triage/resolution/QA rules, metering, baseline, offline demo |
| `data/tickets.json` | 30 synthetic tickets + 18 synthetic policies |
| `results/results-real-meko.json` | Per-ticket scores/latency/tokens/QA + baseline |
| `results/run-output.txt` | Console log of the recorded run |
| `docs/demo-video-script.md` | <5-minute demo video script |
| `docs/presentation-outline.md` | Presentation outline |

## Limitations (stated plainly)

- **Agents are rule-simulated, not an LLM.** There are no real LLM tokens
  to report. "Tokens" are metered as `ceil(chars/2)` for every agent
  input/output text, with the identical formula on both paths; prompts
  include the real text Meko returned. The comparison shows how much
  context each path forces an agent to read, not a billing figure.
- **The baseline is an upper-bound no-memory path**: every agent re-reads
  the full ticket history plus the full policy FAQ on every ticket and
  retains nothing. A smarter stateless design would land between the two.
- Meko's own `token_savings` response field (a flat per-call estimate) is
  recorded in the raw data but **not** used as a savings claim.
- Category classification is keyword scoring tuned to this synthetic set;
  the 30/30 figure does not generalise. The memory reuse result (20/20
  correct-group hits across different wordings) is the part Meko provides.
- Wall-clock times are not compared: the memory path includes network
  latency (~1 s per search), the baseline is local rule code.
