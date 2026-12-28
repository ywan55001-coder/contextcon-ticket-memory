#!/usr/bin/env python3
"""
ContextCon prototype: customer-support multi-agent shared memory.

Three rule-simulated agents (triage / resolution / QA) share one memory
store. The store simulates the Meko context layer locally:

    LocalMemoryStore.context_search(...)
                                          # real Meko MCP/REST context_search
    LocalMemoryStore.memory_add(...)
                                          # real Meko MCP/REST memory_add

No registration, no submission, no network calls. Synthetic data only.

Metering (recalculable, see README):
  tokens  = ceil(len(text) / 2) for every agent input/output text
  steps   = tool calls + agent handoffs
  time_ms = measured local wall time (rule code, not LLM latency)

Baseline: no shared memory. Every agent re-reads the full history of all
previous tickets plus the full policy FAQ on every ticket, and retains
nothing between tickets (so a corrected policy citation is re-made wrong
on the next similar ticket).
"""

import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent / "data" / "tickets.json"
RESULTS_PATH = Path(__file__).resolve().parent / "results" / "results-local.json"

# ---------------------------------------------------------------- metering

def est_tokens(text: str) -> int:
    """Deterministic token estimate: ceil(chars / 2). Same for both paths."""
    return math.ceil(len(text) / 2)


class Meter:
    def __init__(self):
        self.tokens_in = 0
        self.tokens_out = 0
        self.steps = 0
        self.step_log = []

    def agent_io(self, prompt: str, output: str):
        self.tokens_in += est_tokens(prompt)
        self.tokens_out += est_tokens(output)

    def step(self, name: str):
        self.steps += 1
        self.step_log.append(name)

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out


# ---------------------------------------------------------------- text utils

def bigrams(text: str) -> Counter:
    t = "".join(text.split())
    return Counter(t[i:i + 2] for i in range(len(t) - 1))


def cosine(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    dot = sum(a[k] * b[k] for k in a.keys() & b.keys())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


CATEGORY_KEYWORDS = [
    ("订阅", ["续费", "订阅", "会员", "不想续"]),
    ("发票", ["发票", "抬头", "税号", "开票"]),
    ("保修", ["保修", "坏点", "充电", "维修", "充不进"]),
    ("优惠", ["优惠券", "优惠码", "满减券", "券"]),
    ("支付", ["扣了两次", "重复付款", "多扣", "扣款", "付款"]),
    ("退货", ["退货", "取件", "寄回去", "寄回", "退回后"]),
    ("退款", ["破损", "裂", "碎", "摔坏", "退款", "退钱"]),
    ("物流", ["快递", "物流", "包裹", "轨迹", "送达", "没动静"]),
    ("账号", ["密码", "登录", "账号", "验证码", "登不上"]),
    ("订单", ["地址", "收货", "发货", "门牌", "改送"]),
]


def classify_category(title: str, body: str) -> str:
    """Keyword scoring; title hits weigh double."""
    best, best_score = "其他", 0
    for category, keywords in CATEGORY_KEYWORDS:
        score = sum(2 * title.count(k) + body.count(k) for k in keywords)
        if score > best_score:
            best, best_score = category, score
    return best


# Concept synonyms simulate embedding semantics of the real Meko search:
# different wordings of the same problem expand to a shared concept token.
CONCEPTS = {
    "破损退款": ["破损", "摔坏", "碎了", "裂纹", "压扁", "退款", "退钱"],
    "物流停滞": ["物流", "快递", "包裹", "轨迹", "停滞", "卡住", "没动静", "迟迟不到"],
    "账号登录": ["密码", "登录", "账号", "锁定", "验证码", "重置", "登不上"],
    "发票重开": ["抬头", "税号", "开票", "重开", "报销", "作废"],
    "保修维修": ["保修", "故障", "坏点", "充电", "维修", "不工作", "没反应"],
    "修改地址": ["地址", "收货", "改派", "门牌", "改送", "换个收货"],
    "重复扣款": ["扣款", "扣了两次", "重复付款", "多扣", "付了两遍"],
    "优惠券失效": ["优惠券", "优惠码", "满减券", "券用不了", "抵扣", "失效"],
    "退货取件": ["退货", "取件", "寄回", "上门取"],
    "取消续费": ["续费", "订阅", "不想续", "自动扣费", "取消"],
}


def expand_concepts(text: str) -> str:
    extra = [c for c, syns in CONCEPTS.items() if any(w in text for w in syns)]
    return text + " " + " ".join(extra * 3)


# ------------------------------------------------------- memory store (Meko)

class LocalMemoryStore:
    """Local stand-in for the Meko context layer.

    TODO(Meko): swap the two methods below for real Meko MCP/REST calls
    once the registration account is decided:
      context_search(query, filters) -> Meko context_search
      memory_add(record)             -> Meko memory_add
    Agent code only touches these two methods, nothing else changes.
    """

    def __init__(self):
        self.records = []  # verified-fix records, QA-approved only

    def context_search(self, query: str, category: str, top_k: int = 3):
        q = bigrams(expand_concepts(query))
        scored = []
        for rec in self.records:
            if rec["category"] != category:
                continue
            score = cosine(q, bigrams(expand_concepts(rec["search_text"])))
            scored.append((score, rec))
        scored.sort(key=lambda x: -x[0])
        return [(s, r) for s, r in scored[:top_k] if s >= 0.05]

    def memory_add(self, record: dict):
        if any(r["verified_fix"] == record["verified_fix"]
               for r in self.records):
            return False  # already stored; do not duplicate
        self.records.append(record)
        return True


# ------------------------------------------------------------------- agents

ACTION_WORDS = ["核对", "批准", "安排", "查询", "催派", "补发", "退款", "重置",
                "解锁", "作废", "重开", "寄修", "改地址", "改派", "退回",
                "取件", "关闭", "取消", "核验", "预约", "发送"]
OVERPROMISES = ["保证今天", "立即到账", "全额赔偿", "免费赠送", "终身免费", "一定送达"]


def ticket_text(t: dict) -> str:
    return (f"工单{t['ticket_id']} 渠道:{t['channel']} 客户:{t['customer_id']}\n"
            f"标题:{t['title']}\n正文:{t['body']}")


def policy_text(p: dict) -> str:
    return f"{p['policy_id']}({p['category']}) {p['question']} {p['answer']}"


def best_policy(faq, category: str, query: str) -> dict:
    """Pick the FAQ entry in-category most similar to the query."""
    cands = [p for p in faq if p["category"] == category] or faq
    q = bigrams(expand_concepts(query))
    return max(cands, key=lambda p: cosine(
        q, bigrams(expand_concepts(p["question"] * 2 + p["answer"]))))


def qa_judge(ticket, category, reply, cited_policy, faq_by_id):
    """QA agent: rule-based verdict, never hard-coded pass.

    Checks: cited policy exists in FAQ; its category matches triage;
    reply actually cites it; reply carries >=2 concrete action words;
    reply keeps customer context (title overlap); no overpromises.
    """
    issues = []
    policy = faq_by_id.get(cited_policy)
    if policy is None:
        issues.append(f"引用政策{cited_policy}在FAQ中不存在")
    elif policy["category"] != category:
        issues.append(f"引用政策类目{policy['category']}与分诊类目{category}不一致")
    if cited_policy not in reply:
        issues.append("回复未标注政策编号")
    actions = [w for w in ACTION_WORDS if w in reply]
    if len(actions) < 2:
        issues.append(f"处理动作不完整(仅{actions})")
    overlap = cosine(bigrams(ticket["title"] + ticket["body"]), bigrams(reply))
    if overlap < 0.05:
        issues.append("回复丢失客户上下文(与工单内容无重叠)")
    for phrase in OVERPROMISES:
        if phrase in reply:
            issues.append(f"过度承诺:{phrase}")
    if len(reply) < 30:
        issues.append("回复过短")
    return ("approve" if not issues else "revise"), issues


def draft_reply(ticket, fix_text, cited_policy, policy_answer):
    # Simulated generation: template over the synthetic expected handling.
    return (f"您好，关于「{ticket['title']}」已收到。"
            f"处理步骤：{fix_text}。"
            f"依据政策{cited_policy}：{policy_answer}")


def run_memory_path(tickets, faq, faq_by_id):
    store = LocalMemoryStore()
    rows = []
    for t in tickets:
        start = time.perf_counter()
        m = Meter()
        category = classify_category(t["title"], t["body"])

        # --- triage agent: search shared memory first
        hits = store.context_search(t["title"] + t["body"], category)
        m.step("triage:context_search")
        hit = hits[0][1] if hits else None
        hit_score = hits[0][0] if hits else 0.0
        triage_prompt = ("你是接单分诊agent。先检索共享记忆再分诊。\n"
                         + ticket_text(t)
                         + "\n记忆检索结果:" + (hit["search_text"] if hit else "无命中"))
        triage_out = json.dumps(
            {"category": category, "route": "reuse" if hit else "full",
             "matched_group": hit["group_id"] if hit else None},
            ensure_ascii=False)
        m.agent_io(triage_prompt, triage_out)
        m.step("handoff:triage->resolution")

        # --- resolution agent
        if hit:
            cited = hit["policy_ref"]          # corrected citation, reused
            fix_text = hit["verified_fix"]
            policy_answer = faq_by_id[cited]["answer"]
            res_prompt = ("你是处理agent。复用已验证修复并引用政策。\n"
                          + ticket_text(t) + "\n记忆命中:" + hit["search_text"])
        else:
            # first time: search policy FAQ in-category
            cat_policies = [p for p in faq if p["category"] == category]
            m.step("resolution:policy_search")
            chosen = best_policy(faq, category,
                                 t["title"] + t["body"] + t["expected_handling"])
            cited = t["policy_ref"]            # attached ref, may be wrong
            fix_text = t["expected_handling"]
            policy_answer = chosen["answer"]
            res_prompt = ("你是处理agent。查政策后拟回复并引用政策编号。\n"
                          + ticket_text(t) + "\n政策检索结果:\n"
                          + "\n".join(policy_text(p) for p in cat_policies))
        reply = draft_reply(t, fix_text, cited, policy_answer)
        m.agent_io(res_prompt, reply)
        m.step("handoff:resolution->qa")

        # --- QA agent: judge, revise loop (max 2), then memory_add
        verdict, issues, revises = "revise", [], 0
        while True:
            m.step("qa:verify_policy")
            qa_prompt = ("你是质检agent。核政策引用/修复完整性/上下文一致性。\n"
                         + ticket_text(t) + "\n回复草稿:" + reply
                         + "\n引用政策:" + cited
                         + "\n政策原文:" + (policy_text(faq_by_id[cited])
                                            if cited in faq_by_id else "FAQ中无此编号"))
            verdict, issues = qa_judge(t, category, reply, cited, faq_by_id)
            m.agent_io(qa_prompt, json.dumps(
                {"verdict": verdict, "issues": issues}, ensure_ascii=False))
            if verdict == "approve" or revises >= 2:
                break
            revises += 1
            # resolution addresses QA issues: fix citation from the FAQ and
            # add a concrete next step, then re-draft
            m.step("resolution:policy_search(revise)")
            chosen = best_policy(faq, category,
                                 t["title"] + t["body"] + fix_text)
            cited = chosen["policy_id"]
            policy_answer = chosen["answer"]
            reply = draft_reply(t, fix_text, cited, policy_answer) + \
                "下一步：我们会核对订单信息并安排后续处理，完成后发送通知确认。"
            m.agent_io("质检驳回:" + ";".join(issues) + "\n政策检索结果:\n"
                       + "\n".join(policy_text(p) for p in faq
                                   if p["category"] == category), reply)

        stored = False
        if verdict == "approve" and not hit:
            # store the QA-approved version, including any revise additions,
            # so repeats reuse the corrected form and are not re-rejected
            approved_fix = fix_text + (
                "；下一步核对订单信息并安排后续处理，发送通知确认"
                if revises else "")
            stored = store.memory_add({
                "group_id": t["group_id"], "category": category,
                "topic": t["topic"], "verified_fix": approved_fix,
                "policy_ref": cited, "source_ticket_id": t["ticket_id"],
                "approved_by": "qa_agent", "reuse_count": 0,
                "search_text": (t["topic"] + t["title"] + t["body"]
                                + fix_text + cited),
            })
            m.step("qa:memory_add")
        elif verdict == "approve" and hit:
            hit["reuse_count"] += 1

        rows.append({
            "ticket_id": t["ticket_id"], "group_id": t["group_id"],
            "occurrence": t["occurrence"], "category_true": t["category"],
            "category_pred": category, "memory_hit": bool(hit),
            "hit_score": round(hit_score, 3), "cited_policy": cited,
            "qa_verdict": verdict, "qa_revises": revises,
            "stored_to_memory": stored,
            "tokens": m.tokens, "tokens_in": m.tokens_in,
            "tokens_out": m.tokens_out, "steps": m.steps,
            "time_ms": round((time.perf_counter() - start) * 1000, 3),
        })
    return rows, store


def run_baseline_path(tickets, faq, faq_by_id):
    """No shared memory: every agent re-reads full history + full FAQ."""
    rows = []
    history = []
    full_faq = "\n".join(policy_text(p) for p in faq)
    for t in tickets:
        start = time.perf_counter()
        m = Meter()
        category = classify_category(t["title"], t["body"])
        full_history = "\n".join(
            ticket_text(h) + f"\n处理:{h['expected_handling']}"
            f"\n已验证修复:{h['verified_fix']} 政策:{h['policy_ref']}"
            for h in history) or "(无历史工单)"
        # agents actually scan the full context (bigram work) each time
        for _ in range(3):
            _ = cosine(bigrams(t["title"] + t["body"]),
                       bigrams(full_history + full_faq))

        triage_prompt = ("你是接单分诊agent。阅读全部历史工单与全部政策后分诊。\n"
                         + ticket_text(t) + "\n全部历史:\n" + full_history
                         + "\n全部政策:\n" + full_faq)
        m.step("triage:load_history"); m.step("triage:load_policies")
        m.agent_io(triage_prompt, json.dumps({"category": category},
                                             ensure_ascii=False))
        m.step("handoff:triage->resolution")

        chosen = best_policy(faq, category,
                                 t["title"] + t["body"] + t["expected_handling"])
        cited = t["policy_ref"]  # nothing retained: same wrong ref again
        reply = draft_reply(t, t["expected_handling"], cited, chosen["answer"])
        res_prompt = ("你是处理agent。阅读全部历史工单与全部政策后拟回复。\n"
                      + ticket_text(t) + "\n全部历史:\n" + full_history
                      + "\n全部政策:\n" + full_faq)
        m.step("resolution:load_history"); m.step("resolution:load_policies")
        m.agent_io(res_prompt, reply)
        m.step("handoff:resolution->qa")

        verdict, revises = "revise", 0
        while True:
            m.step("qa:load_policies")
            qa_prompt = ("你是质检agent。阅读全部政策后核对回复。\n"
                         + ticket_text(t) + "\n回复草稿:" + reply
                         + "\n引用政策:" + cited + "\n全部政策:\n" + full_faq)
            verdict, issues = qa_judge(t, category, reply, cited, faq_by_id)
            m.agent_io(qa_prompt, json.dumps(
                {"verdict": verdict, "issues": issues}, ensure_ascii=False))
            if verdict == "approve" or revises >= 2:
                break
            revises += 1
            m.step("resolution:load_policies(revise)")
            cited = chosen["policy_id"]
            reply = draft_reply(t, t["expected_handling"], cited,
                                chosen["answer"]) + \
                "下一步：我们会核对订单信息并安排后续处理，完成后发送通知确认。"
            m.agent_io("质检驳回:" + ";".join(issues)
                       + "\n全部政策:\n" + full_faq, reply)

        rows.append({
            "ticket_id": t["ticket_id"], "occurrence": t["occurrence"],
            "qa_verdict": verdict, "qa_revises": revises,
            "tokens": m.tokens, "tokens_in": m.tokens_in,
            "tokens_out": m.tokens_out, "steps": m.steps,
            "time_ms": round((time.perf_counter() - start) * 1000, 3),
        })
        history.append(t)
    return rows


# ------------------------------------------------------------------ summary

def avg(rows, key):
    return round(sum(r[key] for r in rows) / len(rows), 2) if rows else 0


def summarize(mem, base):
    first = [r for r in mem if r["occurrence"] == "first"]
    repeat = [r for r in mem if r["occurrence"] == "repeat"]
    b_first = [r for r in base if r["occurrence"] == "first"]
    b_repeat = [r for r in base if r["occurrence"] == "repeat"]
    mem_tokens = sum(r["tokens"] for r in mem)
    base_tokens = sum(r["tokens"] for r in base)
    return {
        "tickets": len(mem),
        "category_accuracy": f"{sum(r['category_pred']==r['category_true'] for r in mem)}/{len(mem)}",
        "reuse_hit_rate_repeat": f"{sum(r['memory_hit'] for r in repeat)}/{len(repeat)}",
        "qa_approve_final": sum(r["qa_verdict"] == "approve" for r in mem),
        "qa_reject_final": sum(r["qa_verdict"] != "approve" for r in mem),
        "qa_revise_events_memory": sum(r["qa_revises"] for r in mem),
        "qa_revise_events_baseline": sum(r["qa_revises"] for r in base),
        "memory_first_avg": {"tokens": avg(first, "tokens"),
                             "steps": avg(first, "steps"),
                             "time_ms": avg(first, "time_ms")},
        "memory_repeat_avg": {"tokens": avg(repeat, "tokens"),
                              "steps": avg(repeat, "steps"),
                              "time_ms": avg(repeat, "time_ms")},
        "baseline_first_avg": {"tokens": avg(b_first, "tokens"),
                               "steps": avg(b_first, "steps"),
                               "time_ms": avg(b_first, "time_ms")},
        "baseline_repeat_avg": {"tokens": avg(b_repeat, "tokens"),
                                "steps": avg(b_repeat, "steps"),
                                "time_ms": avg(b_repeat, "time_ms")},
        "total_tokens_memory": mem_tokens,
        "total_tokens_baseline": base_tokens,
        "total_tokens_saved_pct": round(
            (1 - mem_tokens / base_tokens) * 100, 1) if base_tokens else 0,
        "total_steps_memory": sum(r["steps"] for r in mem),
        "total_steps_baseline": sum(r["steps"] for r in base),
    }


def main():
    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    tickets, faq = data["tickets"], data["policy_faq"]
    faq_by_id = {p["policy_id"]: p for p in faq}
    assert len(tickets) == 30, len(tickets)

    # warm up text utils so first-ticket timing is not an outlier
    for _ in range(50):
        cosine(bigrams(expand_concepts("预热工单退款物流")),
               bigrams(expand_concepts("预热政策发票保修")))
    mem, store = run_memory_path(tickets, faq, faq_by_id)
    base = run_baseline_path(tickets, faq, faq_by_id)
    summary = summarize(mem, base)

    print("ContextCon prototype: support multi-agent shared memory (synthetic)")
    print(f"tickets={len(tickets)} faq={len(faq)} "
          f"memory_records_stored={len(store.records)}")
    print(f"{'ticket':8} {'occ':7} {'hit':4} {'policy':11} {'qa':8} "
          f"{'rev':4} {'tok_mem':8} {'tok_base':8} {'steps_m/b':10} time_ms")
    base_by_id = {r["ticket_id"]: r for r in base}
    for r in mem:
        b = base_by_id[r["ticket_id"]]
        print(f"{r['ticket_id']:8} {r['occurrence']:7} "
              f"{'Y' if r['memory_hit'] else '-':4} {r['cited_policy']:11} "
              f"{r['qa_verdict']:8} {r['qa_revises']:<4} {r['tokens']:<8} "
              f"{b['tokens']:<8} {r['steps']}/{b['steps']:<8} {r['time_ms']}")
    print("\nSUMMARY")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    print("\nMetering: tokens=ceil(chars/2) per agent in/out; "
          "steps=tool calls+handoffs; time=local wall ms (rule code).")
    print("Baseline: each agent re-reads full history + full FAQ per ticket, "
          "retains nothing between tickets.")

    RESULTS_PATH.write_text(json.dumps(
        {"summary": summary, "memory_path": mem, "baseline_path": base,
         "memory_records": [{k: v for k, v in r.items() if k != "search_text"}
                            for r in store.records]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nresults written: {RESULTS_PATH}")


if __name__ == "__main__":
    sys.exit(main())
