"""Label-free sliding-window cross-encoder scoring, shared by training and inference."""
import torch


def encode_windows(tokenizer, rows, max_length=256, stride=64):
    encoded = tokenizer([r['question'] for r in rows], [r['text'] for r in rows],
                        truncation='only_second', max_length=max_length, stride=stride,
                        return_overflowing_tokens=True, return_offsets_mapping=True,
                        padding=True, return_tensors='pt')
    owners = encoded.pop('overflow_to_sample_mapping').tolist()
    offsets = encoded.pop('offset_mapping').tolist()
    ranges = []
    for index, spans in enumerate(offsets):
        content = [span for span, sequence in zip(spans, encoded.sequence_ids(index)) if sequence == 1]
        ranges.append((min(a for a, b in content), max(b for a, b in content)) if content else (0, 0))
    return encoded, owners, ranges


def score_rows(model, tokenizer, rows, *, training=False, window_batch=16):
    """Max-pool window logits per original candidate, without reference-label access."""
    encoded, owners, _ = encode_windows(tokenizer, rows)
    if training:
        logits = model(**encoded).logits.flatten()
    else:
        logits = torch.cat([model(**{key: value[i:i + window_batch] for key, value in encoded.items()}).logits.flatten()
                            for i in range(0, len(owners), window_batch)])
    # stack/max retain autograd for the winning window in each candidate.
    return torch.stack([logits[[i for i, owner in enumerate(owners) if owner == row]].max()
                        for row in range(len(rows))])
