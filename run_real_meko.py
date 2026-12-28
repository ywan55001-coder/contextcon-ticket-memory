#!/usr/bin/env python3
"""ContextCon: 30 synthetic support tickets through the real Meko MCP API.

Three rule-simulated agents (triage / resolution / QA, see agents.py) share
one Meko memory: every ticket first calls context_search, and a QA-approved
fix that was not a memory hit is written back with memory_add. Repeat
tickets in different wording should reuse the verified fix instead of
re-reading the full history + policy FAQ (the no-memory baseline).

Setup:
    export MEKO_API_KEY=<your Meko API key>   # never commit this
    python3 run_real_meko.py [--datapack-name NAME]

The key is read only from the MEKO_API_KEY environment variable and sent as
an Authorization: Bearer header to https://mcp.mekodata.ai/mcp.
No third-party packages. Synthetic data only (data/tickets.json).

Honest metering: agents are deterministic rules, not an LLM, so there are
no real LLM tokens to report. "Tokens" = ceil(chars/2) for every agent
input/output text, same formula on both paths; prompts include the real
text Meko returned. Meko search scores/latency/call counts are real.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import agents as proto

ENDPOINT = "https://mcp.mekodata.ai/mcp"
ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "tickets.json"
OUT = ROOT / "results" / "results-real-meko.json"
PROTOCOLS = {"2025-11-25", "2025-06-18", "2025-03-26"}


class MekoClient:
    """Minimal Streamable-HTTP MCP client (JSON-RPC), stdlib only."""

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.session = None
        self.protocol = "2025-11-25"
        self.sequence = 0

    def _send(self, method, params, notification=False):
        self.sequence += 1
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            body["id"] = self.sequence
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol,
            "Authorization": f"Bearer {self.api_key}",
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        request = urllib.request.Request(
            ENDPOINT, data=json.dumps(body).encode(),
            headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                if session := response.headers.get("Mcp-Session-Id"):
                    self.session = session
                if notification:
                    return None
                return self._read_result(response, self.sequence)
        except urllib.error.HTTPError as error:
            raise RuntimeError(
                f"Meko MCP returned HTTP {error.code}; "
                "check MEKO_API_KEY and retry") from None

    @staticmethod
    def _decode(payload, request_id):
        message = json.loads(payload)
        if message.get("id") != request_id:
            return None
        if "error" in message:
            raise RuntimeError(f"Meko MCP JSON-RPC error: {message['error']}")
        return message["result"]

    @classmethod
    def _read_result(cls, response, request_id):
        if response.headers.get_content_type() == "application/json":
            result = cls._decode(response.read(), request_id)
            if result is None:
                raise RuntimeError("Meko MCP returned the wrong request ID")
            return result
        data = []
        while True:
            line = response.readline()
            if not line:
                raise RuntimeError("Meko MCP stream ended before the result")
            line = line.rstrip(b"\r\n")
            if line.startswith(b"data:"):
                data.append(line[5:].lstrip(b" "))
            elif not line and data:
                result = cls._decode(b"\n".join(data), request_id)
                data.clear()
                if result is not None:
                    return result

    def initialize(self):
        result = self._send("initialize", {
            "protocolVersion": self.protocol,
            "capabilities": {},
            "clientInfo": {"name": "contextcon-ticket-memory", "version": "1"},
        })
        if result.get("protocolVersion") not in PROTOCOLS:
            raise RuntimeError("Meko MCP negotiated an unsupported protocol")
        self.protocol = result["protocolVersion"]
        self._send("notifications/initialized", {}, notification=True)

    def call_tool(self, name, arguments):
        result = self._send("tools/call",
                            {"name": name, "arguments": arguments})
        text = result["content"][0]["text"]
        if result.get("isError"):
            raise RuntimeError(f"{name} isError: {text[:500]}")
        return json.loads(text)


FIELD = re.compile(r"(group_id|category|topic|policy_ref|source_ticket)=(\S+)")


def parse_mem(text):
    parsed = dict(FIELD.findall(text))
    match = re.search(r"verified_fix=(.+)$", text)
    parsed["verified_fix"] = match.group(1).strip() if match else ""
    parsed["raw"] = text
    return parsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datapack-name",
                        default="contextcon-synthetic-20261228-b",
                        help="fresh datapack to create for this run "
                             "(change the suffix to re-run)")
    args = parser.parse_args()

    api_key = os.environ.get("MEKO_API_KEY", "").strip()
    if not api_key:
        sys.exit("MEKO_API_KEY is not set. Get a key at "
                 "https://cloud.mekodata.ai (Settings -> API keys), then:\n"
                 "  export MEKO_API_KEY=<your key>\n"
                 "Never commit the key; .env is gitignored.")

    client = MekoClient(api_key)
    client.initialize()
    calls = []

    def call(name, arguments):
        start = time.time()
        result = client.call_tool(name, arguments)
        ms = round((time.time() - start) * 1000, 1)
        calls.append({"tool": name, "ms": ms, "isError": False})
        return result, ms

    conv, _ = call("conversation_create", {"title": "ContextCon ticket memory"})
    conversation_id = conv.get("conversation_id") or conv.get("id")
    datapack, _ = call("datapack_create", {
        "name": args.datapack_name,
        "description": "ContextCon synthetic support tickets only, "
                       "30 tickets, no real customer data.",
        "conversation_id": conversation_id})
    datapack_id = datapack["datapack_id"]
    print("datapack", args.datapack_name)

    data = json.loads(DATA.read_text(encoding="utf-8"))
    tickets, faq = data["tickets"], data["policy_faq"]
    faq_by_id = {p["policy_id"]: p for p in faq}
    assert len(tickets) == 30

    rows = []
    for t in tickets:
        start = time.perf_counter()
        meter = proto.Meter()
        category = proto.classify_category(t["title"], t["body"])

        # triage: search shared Meko memory first
        res, search_ms = call("context_search", {
            "query": t["title"] + " " + t["body"],
            "conversation_id": conversation_id,
            "datapack_id": datapack_id,
            "agent_id": "contextcon-support",
            "limit": 3, "force_source": "memory"})
        meter.step("triage:meko_context_search")
        mem_results = (res.get("results") or {}).get("memory") or []
        parsed = [(r.get("score"), parse_mem(r.get("memory", "")))
                  for r in mem_results]
        # reuse only a hit whose stored category matches triage category
        hit = next((p for s, p in parsed if p.get("category") == category),
                   None)
        hit_score = next((s for s, p in parsed
                          if p.get("category") == category), None)
        triage_prompt = ("你是接单分诊agent。先检索共享记忆再分诊。\n"
                         + proto.ticket_text(t) + "\n记忆检索结果:"
                         + ("\n".join(p["raw"] for s, p in parsed)
                            if parsed else "无命中"))
        triage_out = json.dumps(
            {"category": category, "route": "reuse" if hit else "full",
             "matched_group": hit.get("group_id") if hit else None},
            ensure_ascii=False)
        meter.agent_io(triage_prompt, triage_out)
        meter.step("handoff:triage->resolution")

        # resolution: reuse the verified fix, or search the policy FAQ
        if hit:
            cited = hit["policy_ref"]
            fix_text = hit["verified_fix"]
            policy_answer = faq_by_id[cited]["answer"]
            res_prompt = ("你是处理agent。复用已验证修复并引用政策。\n"
                          + proto.ticket_text(t) + "\n记忆命中:" + hit["raw"])
        else:
            cat_policies = [p for p in faq if p["category"] == category]
            meter.step("resolution:policy_search")
            chosen = proto.best_policy(
                faq, category, t["title"] + t["body"] + t["expected_handling"])
            cited = t["policy_ref"]
            fix_text = t["expected_handling"]
            policy_answer = chosen["answer"]
            res_prompt = ("你是处理agent。查政策后拟回复并引用政策编号。\n"
                          + proto.ticket_text(t) + "\n政策检索结果:\n"
                          + "\n".join(proto.policy_text(p)
                                      for p in cat_policies))
        reply = proto.draft_reply(t, fix_text, cited, policy_answer)
        meter.agent_io(res_prompt, reply)
        meter.step("handoff:resolution->qa")

        # QA: verify citation/fix/context; revise loop (max 2)
        verdict, issues, revises = "revise", [], 0
        while True:
            meter.step("qa:verify_policy")
            qa_prompt = ("你是质检agent。核政策引用/修复完整性/上下文一致性。\n"
                         + proto.ticket_text(t) + "\n回复草稿:" + reply
                         + "\n引用政策:" + cited + "\n政策原文:"
                         + (proto.policy_text(faq_by_id[cited])
                            if cited in faq_by_id else "FAQ中无此编号"))
            verdict, issues = proto.qa_judge(
                t, category, reply, cited, faq_by_id)
            meter.agent_io(qa_prompt, json.dumps(
                {"verdict": verdict, "issues": issues}, ensure_ascii=False))
            if verdict == "approve" or revises >= 2:
                break
            revises += 1
            meter.step("resolution:policy_search(revise)")
            chosen = proto.best_policy(
                faq, category, t["title"] + t["body"] + fix_text)
            cited = chosen["policy_id"]
            policy_answer = chosen["answer"]
            reply = proto.draft_reply(t, fix_text, cited, policy_answer) + \
                "下一步：我们会核对订单信息并安排后续处理，完成后发送通知确认。"
            meter.agent_io(
                "质检驳回:" + ";".join(issues) + "\n政策检索结果:\n"
                + "\n".join(proto.policy_text(p) for p in faq
                            if p["category"] == category), reply)

        # write back only QA-approved, non-hit fixes: memory stays verified
        stored, add_ms = False, None
        if verdict == "approve" and not hit:
            approved_fix = fix_text + (
                "；下一步核对订单信息并安排后续处理，发送通知确认"
                if revises else "")
            text = (f"ContextCon合成已验证修复 group_id={t['group_id']} "
                    f"category={category} topic={t['topic']} "
                    f"policy_ref={cited} source_ticket={t['ticket_id']} "
                    f"verified_fix={approved_fix}")
            add_res, add_ms = call("memory_add", {
                "text": text, "conversation_id": conversation_id,
                "datapack_id": datapack_id, "agent_id": "contextcon-support",
                "metadata": json.dumps({"group_id": t["group_id"],
                                        "policy_ref": cited,
                                        "synthetic": True})})
            stored = bool(add_res.get("results"))
            meter.step("qa:meko_memory_add")

        rows.append({
            "ticket_id": t["ticket_id"], "group_id": t["group_id"],
            "occurrence": t["occurrence"],
            "category_true": t["category"], "category_pred": category,
            "memory_hit": bool(hit),
            "hit_group": hit.get("group_id") if hit else None,
            "hit_correct_group": bool(hit and hit.get("group_id")
                                      == t["group_id"]),
            "hit_score": round(hit_score, 4) if hit_score is not None else None,
            "meko_results_returned": len(mem_results),
            "meko_top_score": round(parsed[0][0], 4)
                              if parsed and parsed[0][0] is not None else None,
            "cited_policy": cited, "qa_verdict": verdict,
            "qa_revises": revises, "stored_to_memory": stored,
            "tokens": meter.tokens, "tokens_in": meter.tokens_in,
            "tokens_out": meter.tokens_out, "steps": meter.steps,
            "search_ms": search_ms, "add_ms": add_ms,
            "time_ms": round((time.perf_counter() - start) * 1000, 1)})
        print(t["ticket_id"], t["occurrence"], "hit" if hit else "-",
              rows[-1]["hit_score"], cited, verdict, "rev", revises,
              "tok", meter.tokens, "search_ms", search_ms)

    baseline = proto.run_baseline_path(tickets, faq, faq_by_id)
    summary = proto.summarize(rows, baseline)
    repeat = [r for r in rows if r["occurrence"] == "repeat"]
    summary.update({
        "datapack_name": args.datapack_name,
        "meko_calls_total": len(calls),
        "meko_context_search_calls":
            sum(c["tool"] == "context_search" for c in calls),
        "meko_memory_add_calls":
            sum(c["tool"] == "memory_add" for c in calls),
        "meko_search_ms_avg":
            round(sum(r["search_ms"] for r in rows) / len(rows), 1),
        "meko_search_ms_min": min(r["search_ms"] for r in rows),
        "meko_search_ms_max": max(r["search_ms"] for r in rows),
        "repeat_correct_group_hits":
            f"{sum(r['hit_correct_group'] for r in repeat)}/{len(repeat)}",
        "repeat_hit_scores": [r["hit_score"] for r in repeat],
        "stored_records": sum(r["stored_to_memory"] for r in rows),
        "llm_tokens": "not measured: agents are rule-simulated, no LLM "
                      "calls; tokens = ceil(chars/2) metering",
    })
    print("\nSUMMARY")
    for key, value in summary.items():
        print(f"  {key}: {value}")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(
        {"summary": summary, "memory_path_real_meko": rows,
         "baseline_path": baseline, "meko_calls": calls},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print("written", OUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
