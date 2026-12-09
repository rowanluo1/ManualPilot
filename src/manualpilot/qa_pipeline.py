"""Budgeted QA with offline preview/replay and an explicitly supplied model client."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

import tiktoken

from .local_tools import LocalManualTools, sha256


def clean(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]{2,}", " ", text)).strip()


def quote_span(source: str, quote: str):
    """Match unchanged non-whitespace characters; map back to raw source offsets."""
    normalized, offsets = [], []
    for token in re.finditer(r"\S+", source):
        if normalized:
            normalized.append(" ")
            offsets.append(token.start() - 1)
        normalized.extend(token.group())
        offsets.extend(range(token.start(), token.end()))
    target = " ".join(quote.split())
    index = "".join(normalized).find(target) if target else -1
    if index < 0:
        return None
    return offsets[index], offsets[index + len(target) - 1] + 1


class OfflineQA:
    def __init__(self, tools: LocalManualTools):
        self.tools = tools
        self.config = tools.config
        cache = tools.tokenizer_cache
        vocabulary = cache / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
        # Verify the local vocabulary before loading; never fall back to downloading it.
        if not vocabulary.is_file() or sha256(vocabulary) != (
            "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
        ):
            raise RuntimeError("Verified local cl100k_base vocabulary is unavailable; no download attempted")
        if self.config["packing"]["tokenizer"] != "cl100k_base":
            raise RuntimeError("Unsupported tokenizer")
        os.environ["TIKTOKEN_CACHE_DIR"] = str(cache)
        self.encoding = tiktoken.get_encoding("cl100k_base")
        self.system = self.config["prompt"]["system"]
        if hashlib.sha256(self.system.encode()).hexdigest() != self.config["prompt"]["system_sha256"]:
            raise RuntimeError("System prompt checksum mismatch")

    def _tokens(self, text: str) -> int:
        return len(self.encoding.encode(text))

    def _user(self, context: str, question: str) -> str:
        return self.config["prompt"]["user_template"].format(context=context, question=question)

    def _full_tokens(self, context: str, question: str) -> int:
        return (self._tokens(self.system) + self._tokens(self._user(context, question))
                + self.config["packing"]["chat_envelope_proxy_tokens"])

    def assemble(self, question: str, hits: list[dict], *, strategy="rank", assessment=None,
                 target_model=None, budget=None) -> dict:
        """Preserve legacy rank packing, including its conservative per-unit estimate."""
        if strategy not in {"rank", "minimal_repair"}:
            raise ValueError("Unknown assembly strategy")
        if budget is None:
            budget = self.config["packing"]["complete_prompt_proxy_budget"]
        if type(budget) is not int or budget <= 0:
            raise ValueError("Positive integer budget required")
        used = self._full_tokens("", question)
        if used > budget:
            raise ValueError("Question and fixed prompt overhead exceed the configured budget")
        selected, parts, skipped = [], [], []
        for hit in hits:
            if any(s["document_id"] == hit["document_id"] and s["page"] == hit["page"]
                   and s["char_start"] <= hit["char_start"] and s["char_end"] >= hit["char_end"]
                   for s in selected):
                skipped.append({"evidence_id": hit["evidence_id"], "reason": "span_already_covered"})
                continue
            text = clean(hit["text"])
            label = self.config["prompt"]["label_template"].format(
                doc_id=hit["document_id"], page=hit["page"], char_start=hit["char_start"],
                char_end=hit["char_end"], clean_text=text)
            estimated_cost = self._tokens(label) + 2
            if used + estimated_cost > budget:
                skipped.append({"evidence_id": hit["evidence_id"], "reason": "budget"})
                continue
            selected.append({**hit, "supplied_text": text})
            parts.append(label)
            used += estimated_cost
        context = "\n\n".join(parts)
        while self._full_tokens(context, question) > budget and parts:
            removed = selected.pop()
            parts.pop()
            skipped.append({"evidence_id": removed["evidence_id"], "reason": "final_budget_check"})
            context = "\n\n".join(parts)
        result = {"selected": selected, "skipped": skipped, "context": context,
                "budget": budget, "full_prompt_tokens_proxy": self._full_tokens(context, question),
                "strategy": "rank", "requested_strategy": strategy,
                "budget_scope": "system_plus_user_plus_16_proxy_not_provider_usage_or_task_total"}
        if strategy == "rank":
            return result
        from .necessity import fingerprint
        if (not isinstance(assessment, dict) or assessment.get("status") != "completed"
                or assessment.get("input_fingerprint") != fingerprint(question, hits, target_model)):
            result["fallback_reason"] = "assessment_missing_failed_or_input_mismatch"
            return result
        from .assembly import minimal_repair
        def render(chosen):
            return "\n\n".join(self.config["prompt"]["label_template"].format(
                doc_id=s["document_id"], page=s["page"], char_start=s["char_start"],
                char_end=s["char_end"], clean_text=clean(s["text"])) for s in chosen)
        repaired = minimal_repair(result, hits, assessment.get("roles", {}), render,
                                  lambda context: self._full_tokens(context, question))
        repaired["selected"] = [{**s, "supplied_text": clean(s["text"])} for s in repaired["selected"]]
        repaired["assessment_fingerprint"] = assessment["input_fingerprint"]
        return repaired

    @staticmethod
    def validate(response, selected: list[dict]) -> dict:
        errors, resolved = [], []
        if not isinstance(response, dict):
            return {"contract_passed": False, "errors": ["response must be an object"],
                    "citations": [], "semantic_support_verified": False}
        if not isinstance(response.get("answer"), str) or not response["answer"].strip():
            errors.append("answer must be a nonempty string")
        if type(response.get("abstain")) is not bool:
            errors.append("abstain must be a boolean")
        evidence = response.get("evidence")
        if not isinstance(evidence, list):
            errors.append("evidence must be a list")
            evidence = []
        if response.get("abstain") is False and not evidence:
            errors.append("a non-abstaining answer requires citations")
        for i, cite in enumerate(evidence):
            if (not isinstance(cite, dict) or not isinstance(cite.get("doc_id"), str)
                    or type(cite.get("page")) is not int
                    or not isinstance(cite.get("quote"), str) or not cite["quote"].strip()):
                errors.append(f"evidence[{i}] has invalid fields")
                continue
            matches = []
            locations = []
            for s in selected:
                if s["document_id"] != cite["doc_id"] or s["page"] != cite["page"]:
                    continue
                span = quote_span(s["text"], cite["quote"])
                if span is not None:
                    matches.append(s)
                    locations.append({"evidence_id": s["evidence_id"],
                                      "char_start": s["char_start"] + span[0],
                                      "char_end": s["char_start"] + span[1],
                                      "raw_quote": s["text"][span[0]:span[1]]})
            if not matches:
                errors.append(f"evidence[{i}] quote is absent from the supplied document/page chunks")
                continue
            resolved.append({"citation_index": i, "document_id": cite["doc_id"],
                             "page": cite["page"], "quote": cite["quote"],
                             "source_evidence_ids": [s["evidence_id"] for s in matches],
                             "source_spans": [{"char_start": s["char_start"], "char_end": s["char_end"]}
                                              for s in matches],
                             "quote_source_locations": locations,
                             "span_scope": "source_spans_are_chunks; quote_source_locations_are_exact",
                             "match_policy": "whitespace_equivalent_only_no_word_value_unit_or_negation_changes"})
        return {"contract_passed": not errors, "errors": errors, "citations": resolved,
                "semantic_support_verified": False, "model_attribution_verified": False,
                "note": "Checks shape and whitespace-equivalent quote presence; not answer correctness."}

    def run(self, question: str, document_id: str, *, mock=False, response_path: Path | None = None,
            client=None, candidates=None, strategy="rank", assessment=None, target_model=None):
        if sum([bool(mock), response_path is not None, client is not None]) > 1:
            raise ValueError("Choose one of mock, replay, or model client")
        started = time.perf_counter()
        trace = []
        hits = (self.tools.search_manuals(question, document_id)["results"]
                if candidates is None else candidates)
        trace.append({"event": "retrieved", "candidate_count": len(hits)})
        assembly = self.assemble(question, hits, strategy=strategy, assessment=assessment, target_model=target_model)
        trace.append({"event": "assembled", "selected_count": len(assembly["selected"]),
                      "full_prompt_tokens_proxy": assembly["full_prompt_tokens_proxy"]})
        generation = self.config["generation"]
        request = {
            "model": generation["model"], "temperature": generation["temperature"],
            "max_tokens": generation["max_tokens"], "thinking": generation["thinking"],
            "response_format": generation["response_format"], "stream": generation["stream"],
            "messages": [{"role": "system", "content": self.system},
                         {"role": "user", "content": self._user(assembly["context"], question)}],
        }
        mode = "live" if client is not None else "mock_source_excerpt" if mock else "response_replay" if response_path else "request_preview"
        result = {
            "run_id": str(uuid.uuid4()), "mode": mode,
            "provenance": {**self.tools.provenance, "packing_executed": True,
                           "candidate_source": ("frozen_bm25_k20" if self.tools.profile == "research" else "application_bm25_k20")
                                               if candidates is None else "agent_tools_explicit_variable",
                           "application_pipeline_sha256": sha256(Path(__file__)),
                           "protocol": "manualpilot_stage3_model_adapter_20261105_v1"},
            "question": question, "document_id": document_id, "assembly": assembly,
            "request_descriptor": request,
            "descriptor_note": "Settings descriptor; adapter maps thinking to an object for the HTTP payload.",
            "actual_provider_usage": None, "trace": trace,
        }
        response = None
        if client is not None:
            completion = client.complete(request)
            result["completion"] = completion
            result["actual_provider_usage"] = completion["usage"]
            result["provenance"].update(paid_api_calls=None, api_call_attempts=completion["attempts"],
                                         mode="live_single_request_not_paper_evaluation",
                                         generation_executed=True if completion["status"] == "completed" else None,
                                         application_model_client_sha256=sha256(Path(__file__).with_name("model_client.py")))
            trace.append({"event": "model_call_finished", "status": completion["status"]})
            if completion["status"] != "completed":
                result["validation"] = {"contract_passed": False, "errors": [completion["error"]],
                                        "semantic_support_verified": False}
                result["elapsed_s"] = time.perf_counter() - started
                return result
            response = completion["response"]
        elif mock:
            if assembly["selected"]:
                first = assembly["selected"][0]
                quote = first["supplied_text"][:180]
                response = {"answer": quote, "abstain": False,
                            "evidence": [{"doc_id": first["document_id"], "page": first["page"],
                                          "quote": quote}]}
            else:
                response = {"answer": "No evidence fitted the prompt budget.", "abstain": True, "evidence": []}
            result["mock_notice"] = "Source excerpt fixture only; no reasoning, model generation or quality score."
        elif response_path is not None:
            response = json.loads(response_path.read_text(encoding="utf-8"))
            result["response_file_sha256"] = sha256(response_path)
            result["replay_notice"] = "Saved response supplied by caller; original model and cost unverified."
        if mock or response_path is not None or client is not None:
            result["response"] = response
            result["validation"] = self.validate(response, assembly["selected"])
            trace.append({"event": "citation_contract_checked",
                          "passed": result["validation"]["contract_passed"]})
        result["elapsed_s"] = time.perf_counter() - started
        return result
