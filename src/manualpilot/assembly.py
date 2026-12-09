"""Minimal repair of a rank-packed selection; no answers, annotations or retrieval IO."""
from .necessity import ROLES


def minimal_repair(initial, hits, roles, render, measure):
    result = {**initial, "strategy": "minimal_repair", "repair_events": [],
              "uninserted_needed": [], "fallback_reason": None}
    if not isinstance(roles, dict) or any(not isinstance(roles.get(h["evidence_id"]), str) or roles[h["evidence_id"]] not in ROLES for h in hits):
        result.update(strategy="rank", fallback_reason="assessment_roles_incomplete_or_invalid")
        return result
    ids = [h["evidence_id"] for h in hits]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate candidate IDs")
    ranks = {uid: i for i, uid in enumerate(ids)}
    selected = list(initial["selected"])
    for candidate in hits:
        cid = candidate["evidence_id"]
        if roles[cid] != "needed" or any(s["evidence_id"] == cid for s in selected):
            continue
        if any(s["document_id"] == candidate["document_id"] and s["page"] == candidate["page"]
               and s["char_start"] <= candidate["char_start"] and s["char_end"] >= candidate["char_end"]
               for s in selected):
            continue
        trial = list(selected)
        removed = []
        victims = sorted((s for s in selected if roles[s["evidence_id"]] != "needed"),
                         key=lambda s: ({"not_needed": 0, "useful": 1}[roles[s["evidence_id"]]],
                                        -ranks[s["evidence_id"]]))

        def attempt():
            ordered = sorted(trial + [candidate], key=lambda s: ranks[s["evidence_id"]])
            return render(ordered), ordered

        context, proposed = attempt()
        while measure(context) > initial["budget"] and victims:
            victim = victims.pop(0)
            trial.remove(victim)
            removed.append(victim)
            context, proposed = attempt()
        if measure(context) > initial["budget"]:
            # Never publish trial evictions: a failed insertion changes nothing.
            result["uninserted_needed"].append(cid)
            result["repair_events"].append({"event": "insertion_rolled_back", "needed_id": cid,
                                             "attempted_evictions": [s["evidence_id"] for s in removed]})
            continue
        selected = proposed
        result["context"] = context
        result["repair_events"].append({"event": "needed_inserted", "needed_id": cid,
                                         "evicted_ids": [s["evidence_id"] for s in removed]})
    result["selected"] = selected
    result["full_prompt_tokens_proxy"] = measure(result["context"])
    selected_ids = {s["evidence_id"] for s in selected}
    result["skipped"] = [{"evidence_id": s["evidence_id"], "reason": "not_selected_after_repair"}
                         for s in hits if s["evidence_id"] not in selected_ids]
    result["repair_incomplete"] = bool(result["uninserted_needed"])
    assert result["full_prompt_tokens_proxy"] <= initial["budget"]
    return result
