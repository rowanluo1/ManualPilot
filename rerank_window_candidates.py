"""Label-free local sliding-window reranking (256 tokens, 64-token overlap, max pooling)."""
import argparse
import json
import sys
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--serve', action='store_true', help='Keep model loaded; JSON-lines stdin/stdout protocol')
    parser.add_argument('--input', type=Path,
                        help='JSONL rows: query_id, question, evidence_id, text')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not args.serve and (args.input is None or args.output is None):
        parser.error('--input and --output are required unless --serve is used')
    if args.output and args.output.exists():
        raise FileExistsError('Choose a new output file')
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    from window_reranking import score_rows
    torch.set_num_threads(4)
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(args.model, local_files_only=True).eval()
    if args.serve:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stdin.reconfigure(encoding='utf-8')
        print(json.dumps({'ready': True, 'pid': os.getpid(), 'model_loads': 1}), flush=True)
        for line in sys.stdin:
            request_id = None
            try:
                request = json.loads(line)
                request_id = request['id']
                rows = [{key: row[key] for key in ('question', 'evidence_id', 'text')} for row in request['rows']]
                if not 0 < len(rows) <= 20 or len({r['evidence_id'] for r in rows}) != len(rows):
                    raise ValueError('Invalid candidate count or duplicate identifiers')
                with torch.inference_mode():
                    values = score_rows(model, tokenizer, rows).tolist()
                result = {'id': request_id, 'scores': [{'evidence_id': row['evidence_id'], 'score': value} for row, value in zip(rows, values)], 'pid': os.getpid(), 'model_loads': 1}
            except Exception as exc:
                result = {'id': request_id, 'error': type(exc).__name__}
            print(json.dumps(result), flush=True)
        return
    # Explicitly project allowed inputs; labels and reference intervals are unused.
    with args.input.open(encoding='utf-8') as stream:
        rows = [{key: row[key] for key in ('query_id', 'question', 'evidence_id', 'text')}
                for line in stream if line.strip() for row in (json.loads(line),)]
    scores = []
    with torch.inference_mode():
        for offset in range(0, len(rows), 16):
            batch = rows[offset:offset + 16]
            scores.extend(score_rows(model, tokenizer, batch).tolist())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as stream:
        for row, score in zip(rows, scores):
            stream.write(json.dumps({'query_id': row['query_id'], 'evidence_id': row['evidence_id'],
                                     'score': score}, ensure_ascii=False) + '\n')
    print(json.dumps({'candidates_scored': len(rows), 'paid_api_calls': 0}))


if __name__ == '__main__':
    main()
