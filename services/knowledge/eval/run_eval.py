"""Retrieval and refusal evaluation: python -m eval.run_eval [docs_dir]

Hit@k and MRR for BM25 only, dense only and the hybrid (RRF + rerank), on the answerable questions;
refusal accuracy on all of them. Separates retrieval failures from answer failures, as the brief asks.
The squad extends questions.json to 40+ questions.
"""
import json
import sys
from pathlib import Path

import numpy as np

from app.api.v1.routes import get_index
from app.rag.engine import answer, retrieve


def rank_of(order: list[int], index, doc: str, section: str) -> int | None:
    for r, i in enumerate(order, 1):
        p = index.passages[i]
        if p.doc_id == doc and p.section.split(" ")[0] == section:
            return r
    return None


def main(docs_dir: str) -> dict:
    index = get_index(docs_dir)
    qs = json.loads((Path(__file__).parent / "questions.json").read_text())
    res = {m: {"hit1": 0, "hit3": 0, "hit5": 0, "mrr": 0.0} for m in ("bm25", "dense", "hybrid")}
    refusal_ok, n_ans, misses = 0, 0, []
    for item in qs:
        a = answer(index, item["q"])
        should_answer = item["doc"] is not None
        refusal_ok += int(a["refused"] != should_answer)
        if not should_answer:
            if not a["refused"]:
                misses.append(("answered but should refuse", item["q"], a["citations"][0]["document"]))
            continue
        n_ans += 1
        allowed = index.allowed({})
        bm = index.bm25(item["q"], allowed)
        cos = index.dense @ index.vector(item["q"])
        cos[~allowed] = -1
        orders = {"bm25": list(np.argsort(-bm)[:10]), "dense": list(np.argsort(-cos)[:10]),
                  "hybrid": [h["i"] for h in retrieve(index, item["q"], top=10)]}
        for m, order in orders.items():
            r = rank_of(order, index, item["doc"], item["section"])
            if r:
                res[m]["hit1"] += r <= 1
                res[m]["hit3"] += r <= 3
                res[m]["hit5"] += r <= 5
                res[m]["mrr"] += 1 / r
            elif m == "hybrid":
                misses.append(("not retrieved", item["q"], f"{item['doc']} {item['section']}"))
    out = {m: {k: round(v / n_ans, 3) for k, v in d.items()} for m, d in res.items()}
    out["refusal_accuracy"] = round(refusal_ok / len(qs), 3)
    out["questions"] = len(qs)
    out["misses"] = misses
    return out


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1] if len(sys.argv) > 1 else "/docs"), indent=2))
