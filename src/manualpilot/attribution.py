"""Conservative page-heading conflicts. This is not general semantic attribution."""
import re

POLICY_ID = "brx_explicit_wiring_heading_v1"
MODEL = re.compile(r"(?<![A-Z0-9_-])BX-[A-Z0-9]+(?:-[A-Z0-9]+)+(?![A-Z0-9_-])", re.IGNORECASE)
HEADING = re.compile(r"^[ \t]*(BX-[A-Z0-9]+(?:-[A-Z0-9]+)+)[ \t]+Wiring(?:,[ \t]*Continued)?[ \t]*$",
                     re.IGNORECASE | re.MULTILINE)


def user_target(messages):
    """Use the most recent user message naming BRX models, never retrieved text."""
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        models = sorted({m.upper() for m in MODEL.findall(message["content"])})
        if models:
            return {"status": "single" if len(models) == 1 else "ambiguous", "models": models,
                    "model": models[0] if len(models) == 1 else None}
    return {"status": "not_identified", "models": [], "model": None}


def inspect_heading(document_id, page_text, target_model):
    base = {"policy_id": POLICY_ID, "semantic_applicability_verified": False}
    if document_id != "brx" or not isinstance(target_model, str) or not MODEL.fullmatch(target_model):
        return {**base, "status": "unsupported", "heading_models": [], "heading_locations": []}
    # Restrict the rule to explicit wiring titles near page start, not body mentions.
    matches = list(HEADING.finditer(page_text[:1200]))
    models = sorted({m.group(1).upper() for m in matches})
    locations = [{"model": m.group(1).upper(), "char_start": m.start(1), "char_end": m.end(1),
                  "heading": m.group(0).strip()} for m in matches]
    if not models:
        status = "unknown"
    elif len(models) > 1:
        status = "ambiguous"
    else:
        status = "heading_match" if models[0] == target_model.upper() else "explicit_conflict"
    return {**base, "status": status, "heading_models": models, "heading_locations": locations}


def inspect_metadata(document_id, metadata, target_model):
    from .evidence_metadata import PARSER_ID, SCHEMA_VERSION
    if (metadata.get("document_id") != document_id or metadata.get("parser_id") != PARSER_ID
            or metadata.get("schema_version") != SCHEMA_VERSION):
        raise RuntimeError("Unexpected page metadata schema or document identity")
    base = {"policy_id": POLICY_ID, "semantic_applicability_verified": False,
            "metadata_storage": metadata.get("storage", "unspecified")}
    if document_id != "brx" or not isinstance(target_model, str) or not MODEL.fullmatch(target_model):
        return {**base, "status": "unsupported", "heading_models": [], "heading_locations": []}
    scope = metadata["applicability"]
    models = scope["models"]
    status = ("unknown" if not models else "ambiguous" if len(models) > 1 else
              "heading_match" if models[0] == target_model.upper() else "explicit_conflict")
    return {**base, "status": status, "heading_models": models, "heading_locations": scope["heading_locations"]}


def filter_attribution(hits, target_model, read_page, read_metadata=None):
    """Exclude only explicit heading conflicts; retain unknown/shared/unsupported pages."""
    eligible, excluded, diagnostics = [], [], []
    cache = {}
    for hit in hits:
        key = hit["document_id"], hit["page"]
        if key not in cache:
            supported = key[0] == "brx" and isinstance(target_model, str) and MODEL.fullmatch(target_model)
            if supported and read_metadata is not None:
                metadata = read_metadata(*key)
                if metadata.get("page") != key[1]:
                    raise RuntimeError("Page metadata identity mismatch")
                cache[key] = inspect_metadata(key[0], metadata, target_model)
            else:
                raw = read_page(*key) if supported else {"text": ""}
                cache[key] = inspect_heading(key[0], raw["text"], target_model)
        result = cache[key]
        diagnostics.append({"evidence_id": hit["evidence_id"], "document_id": key[0], "page": key[1], **result})
        if result["status"] == "explicit_conflict":
            excluded.append(hit["evidence_id"])
        else:
            eligible.append(hit)
    return {"policy_id": POLICY_ID, "target_model": target_model, "eligible": eligible,
            "excluded_ids": excluded, "diagnostics": diagnostics,
            "semantic_applicability_verified": False}


def selection_covers_pool(selected, pool):
    """A sufficient structural condition for skipping unnecessary selection assessment."""
    return bool(pool) and all(any(
        s["document_id"] == h["document_id"] and s["page"] == h["page"]
        and s["char_start"] <= h["char_start"] and s["char_end"] >= h["char_end"]
        for s in selected) for h in pool)
