# Presentation outline

8 slides, ~5 minutes spoken. All figures from the real Meko run
2026-12-28 (`results/results-real-meko.json`).

## 1. Title
- ContextCon Ticket Memory
- "Support agents that remember the verified fix, not the whole history"
- Meko as the shared context layer; synthetic data only

## 2. Problem
- Same support problem, endless rewordings
- Stateless agents re-read full history + all policies per ticket
- Nothing retained → same citation error re-made every ticket
  (baseline: 21 QA revise events over 30 tickets)

## 3. Design
- 3 agents: triage → resolution → QA, one Meko datapack
- Every ticket: `context_search(force_source=memory, limit=3)` first
- Reuse gate: stored category must match triage category
- Write-back gate: `memory_add` only after QA approval, corrected form
- Structured memory text: group / category / policy_ref / verified_fix

## 4. Setup
- 30 synthetic tickets = 10 problem groups × 3 wordings; 18 policies
- Real Meko MCP endpoint; 41 calls (30 search + 10 add + 1 datapack)
- Baseline: no memory, full history + full FAQ re-read every ticket

## 5. Results
- Repeat reuse: **20/20 hits, 20/20 correct group**
  (real scores 0.3176–0.5936)
- Metered tokens 19,594 vs 133,451 → **85.3% less**
- Steps 154 vs 252; repeat ticket 616.5 vs 4,521.6 avg tokens
- QA revises 7 vs 21; final approval 30/30 both paths
- Search latency avg 995.9 ms (752.9–2,073.9)

## 6. Why it works
- QA gate keeps unverified drafts out of memory
- Corrected citation is inherited by repeats, not re-derived
- Category gate prevents cross-category false reuse
- Memory grows by verified problem, not by ticket volume
  (10 records serve 30 tickets)

## 7. Limitations (say them before judges ask)
- Agents rule-simulated, no LLM; tokens = ceil(chars/2) metering,
  same formula both paths — context-read comparison, not a bill
- Baseline is an upper-bound no-memory path
- Meko's flat `token_savings` field recorded but not claimed
- Keyword triage tuned to synthetic set; 30/30 does not generalise
- No wall-clock comparison (network vs local rule code)

## 8. Next steps / close
- Swap rule agents for an LLM; same Meko layer unchanged
- Confidence threshold on hit score + human review queue for low hits
- Memory expiry/versioning when policies change
- Repo: code, synthetic data, per-ticket results, run log
