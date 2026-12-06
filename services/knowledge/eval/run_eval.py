"""Knowledge evaluation: python -m eval.run_eval [docs_dir] [--json]

Five measures, as brief 8.4 asks:
  Hit@1/3/5 and MRR      retrieval, for BM25 only, dense only and the hybrid (RRF + rerank), answerable questions
  citation correctness   of the answered answerable questions, how many cite an accepted source first
  faithfulness           of all answers given, how many are supported by the passages they cite
  refusal accuracy       answer when the documents hold the answer, refuse when they do not; reported per split,
                         and the held-out number is the one to quote

questions.json has two splits. "dev" may be used to set thresholds (the refusal sweep below reads dev only);
"heldout" is never used to choose anything: it only checks the refusal threshold the engine ships with.
Each failure is put in one class: retrieval (the accepted source is not among the passages the answer step sees)
or generation (it was there, but the answer step refused, cited something else, or wrote an unsupported answer;
answering an unanswerable question is a generation failure of the refusal gate).
"""
import inspect
import json
import re
import sys
from itertools import product
from pathlib import Path

import numpy as np

from app.rag.engine import answer, retrieve, tokens, verify
from app.rag.library import index_from_dir

QUESTIONS = Path(__file__).parent / "questions.json"
ANSWER_TOP = 5                                  # passages answer() looks at (retrieve's default)
SUPPORT = 0.9                                   # share of a sentence's terms that must appear in its cited passages
ATTRIBUTION = re.compile(r"^According to (?P<doc>\S+) \(version (?P<version>[^)]+)\), section (?P<section>[^:]+): ")
SWEEP = {"min_coverage": (0.3, 0.4, 0.5, 0.6, 0.7), "min_dense": (0.4, 0.5, 0.6), "min_dense_coverage": (0.2, 0.3, 0.4)}
SHIPPED = {k: v.default for k, v in inspect.signature(verify).parameters.items() if k in SWEEP}  # what answer() uses


def load_questions(path: Path = QUESTIONS) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def accepted(item: dict) -> set[tuple[str, str]]:
    """Sources that answer the question: the main one and any listed under 'also'."""
    if item["doc"] is None:
        return set()
    return {(item["doc"], item["section"])} | {(a["doc"], a["section"]) for a in item.get("also", [])}


def is_accepted(doc_id: str, section: str, golds: set[tuple[str, str]]) -> bool:
    return (doc_id, section.split(" ")[0]) in golds          # "4.1 (part 2)" counts as clause 4.1


def rank_of(order: list[int], index, golds: set[tuple[str, str]], accept=None) -> int | None:
    """Rank of the first accepted passage. `accept(passage, golds)` replaces the clause-label rule (eval/chunking.py
    uses it for chunks that are not clauses)."""
    for r, i in enumerate(order, 1):
        p = index.passages[i]
        if accept(p, golds) if accept else is_accepted(p.doc_id, p.section, golds):
            return r
    return None


def cited_passages(index, citations: list[dict]) -> list:
    """The indexed passages an answer's citations point to (document 'SOP-03 v1.1' + section)."""
    out = []
    for c in citations:
        doc_id, _, version = c["document"].partition(" v")
        out += [p for p in index.passages if p.doc_id == doc_id and p.version == version and p.section == c["section"]]
    return out


def faithful(text: str, passages: list, support: float = SUPPORT) -> bool:
    """Is every sentence of the answer supported by the passages it cites?

    Lexical check: at least `support` of each sentence's content terms appear in the cited passages, and the
    "According to <doc> (version v), section s" attribution names a cited passage. Extractive answers pass by
    construction; the check is here for the LLM answer step (plan item A9), where it can fail."""
    if not passages:
        return False
    m = ATTRIBUTION.match(text)
    if m and not any(p.doc_id == m["doc"] and p.version == m["version"] and p.section == m["section"]
                     for p in passages):
        return False
    body = text[m.end():] if m else text
    vocab = set().union(*(set(tokens(p.text + " " + p.title)) for p in passages))
    for sentence in re.split(r"(?<=[.!?])\s+", body.strip()):
        terms = set(tokens(sentence))
        if terms and len(terms & vocab) / len(terms) < support:
            return False
    return True


def retrieval_orders(index, q: str) -> dict[str, list[int]]:
    allowed = index.allowed({})
    bm = index.bm25(q, allowed)
    cos = index.dense @ index.vector(q)
    cos[~allowed] = -1
    return {"bm25": list(np.argsort(-bm)[:10]), "dense": list(np.argsort(-cos)[:10]),
            "hybrid": [h["i"] for h in retrieve(index, q, top=10)]}


def retrieval_scores(index, qs: list[dict], accept=None) -> dict:
    """Hit@1/3/5 and MRR per method (bm25, dense, hybrid) over the answerable questions in `qs`."""
    answerable = [item for item in qs if item["doc"] is not None]
    res = {m: {"hit1": 0, "hit3": 0, "hit5": 0, "mrr": 0.0} for m in ("bm25", "dense", "hybrid")}
    for item in answerable:
        for m, order in retrieval_orders(index, item["q"]).items():
            rank = rank_of(order, index, accepted(item), accept)
            if rank:
                res[m]["hit1"] += rank <= 1
                res[m]["hit3"] += rank <= 3
                res[m]["hit5"] += rank <= 5
                res[m]["mrr"] += 1 / rank
    return {m: {k: round(v / max(len(answerable), 1), 3) for k, v in d.items()} for m, d in res.items()}


def refusal_sweep(index, items: list[dict]) -> list[dict]:
    """Refusal accuracy on `items` for each threshold setting (answer() refuses when no hit passes verify())."""
    hits = [(item, retrieve(index, item["q"])) for item in items]
    rows = []
    for values in product(*SWEEP.values()):
        t = dict(zip(SWEEP, values))
        ok = sum(any(verify(index, item["q"], h, **t) for h in hs) == (item["doc"] is not None) for item, hs in hits)
        rows.append({**t, "accuracy": round(ok / len(items), 3), "shipped": t == SHIPPED})
    return sorted(rows, key=lambda r: (-r["accuracy"], not r["shipped"]))


def main(docs_dir: str) -> dict:
    index = index_from_dir(docs_dir)
    qs = load_questions()
    methods = ("bm25", "dense", "hybrid")
    res = {m: {"hit1": 0, "hit3": 0, "hit5": 0, "mrr": 0.0} for m in methods}
    refusal = {s: {"right": 0, "n": 0, "answerable": 0, "answered": 0, "unanswerable": 0, "refused": 0}
               for s in ("dev", "heldout")}
    n_ans = answered_ans = cite_first = cite_any = n_given = n_faithful = 0
    failures = []
    for item in qs:
        golds, should_answer = accepted(item), item["doc"] is not None
        a = answer(index, item["q"])
        r = refusal[item["split"]]
        r["n"] += 1
        r["right"] += int(a["refused"] != should_answer)
        r["answerable" if should_answer else "unanswerable"] += 1
        r["answered" if should_answer else "refused"] += int(a["refused"] != should_answer)

        ok_faith = None
        if not a["refused"]:
            n_given += 1
            ok_faith = faithful(a["answer"], cited_passages(index, a["citations"]))
            n_faithful += ok_faith
        first = a["citations"][0] if a["citations"] else None
        first_label = f"{first['document']} §{first['section']}" if first else None

        if not should_answer:
            if not a["refused"]:
                failures.append({"class": "generation", "kind": "answered an unanswerable question",
                                 "split": item["split"], "q": item["q"], "expected": "refusal", "got": first_label})
            continue

        n_ans += 1
        orders = retrieval_orders(index, item["q"])
        for m, order in orders.items():
            rank = rank_of(order, index, golds)
            if rank:
                res[m]["hit1"] += rank <= 1
                res[m]["hit3"] += rank <= 3
                res[m]["hit5"] += rank <= 5
                res[m]["mrr"] += 1 / rank
        hybrid_rank = rank_of(orders["hybrid"], index, golds)
        expected = " or ".join(f"{d} §{s}" for d, s in sorted(golds))
        first_ok = bool(first) and is_accepted(first["document"].split(" v")[0], first["section"], golds)
        if not a["refused"]:
            answered_ans += 1
            cite_first += first_ok
            cite_any += any(is_accepted(c["document"].split(" v")[0], c["section"], golds) for c in a["citations"])

        kind = None
        if hybrid_rank is None or hybrid_rank > ANSWER_TOP:
            kind = ("retrieval", f"accepted source not in the top {ANSWER_TOP} (hybrid rank {hybrid_rank or '>10'})")
        elif a["refused"]:
            kind = ("generation", f"refused although the source was retrieved (hybrid rank {hybrid_rank})")
        elif not first_ok:
            kind = ("generation", f"cited the wrong passage first (source at hybrid rank {hybrid_rank})")
        elif not ok_faith:
            kind = ("generation", "answer not supported by its citations")
        if kind:
            failures.append({"class": kind[0], "kind": kind[1], "split": item["split"], "q": item["q"],
                             "expected": expected, "got": first_label or "refusal"})

    out = {m: {k: round(v / n_ans, 3) for k, v in d.items()} for m, d in res.items()}
    out["citation_correctness"] = {"first": round(cite_first / max(answered_ans, 1), 3),
                                   "any": round(cite_any / max(answered_ans, 1), 3), "answered": answered_ans}
    out["faithfulness"] = {"score": round(n_faithful / max(n_given, 1), 3), "answers": n_given}
    out["refusal"] = {s: {**d, "accuracy": round(d["right"] / max(d["n"], 1), 3)} for s, d in refusal.items()}
    out["refusal_accuracy_heldout"] = out["refusal"]["heldout"]["accuracy"]
    out["refusal_sweep_dev"] = refusal_sweep(index, [q for q in qs if q["split"] == "dev"])[:5]
    out["questions"] = {"total": len(qs), "answerable": n_ans, "unanswerable": len(qs) - n_ans,
                        "dev": refusal["dev"]["n"], "heldout": refusal["heldout"]["n"]}
    out["failures"] = failures
    return out


def report(out: dict) -> str:
    q = out["questions"]
    lines = [f"{q['total']} questions: {q['answerable']} answerable, {q['unanswerable']} unanswerable; "
             f"dev {q['dev']}, held-out {q['heldout']}", "",
             "Retrieval (answerable questions)   Hit@1  Hit@3  Hit@5  MRR"]
    for m in ("bm25", "dense", "hybrid"):
        d = out[m]
        lines.append(f"  {m:<33}{d['hit1']:>5.3f}  {d['hit3']:>5.3f}  {d['hit5']:>5.3f}  {d['mrr']:.3f}")
    c, f = out["citation_correctness"], out["faithfulness"]
    lines += ["", f"Citation correctness  {c['first']:.3f} first citation, {c['any']:.3f} any citation "
                  f"({c['answered']} answered answerable questions)",
              f"Faithfulness          {f['score']:.3f} ({f['answers']} answers given)", "",
              "Refusal accuracy      split     accuracy  answered when answerable  refused when unanswerable"]
    for s in ("heldout", "dev"):
        r = out["refusal"][s]
        lines.append(f"                      {s:<9} {r['accuracy']:>8.3f}  {r['answered']:>3}/{r['answerable']:<21}"
                     f"{r['refused']:>3}/{r['unanswerable']}")
    lines += ["", "Refusal threshold sweep on dev only (best five; * = the thresholds verify() ships with)"]
    for r in out["refusal_sweep_dev"]:
        lines.append(f"  {'*' if r['shipped'] else ' '} coverage {r['min_coverage']}  dense {r['min_dense']}  "
                     f"dense+coverage {r['min_dense_coverage']}  ->  {r['accuracy']:.3f}")
    lines += ["", f"Failures ({len(out['failures'])})"]
    for x in out["failures"] or [{"class": "none"}]:
        if x["class"] == "none":
            lines.append("  none")
            continue
        lines.append(f"  [{x['class']}, {x['split']}] {x['kind']}\n      {x['q']}\n"
                     f"      expected {x['expected']}, got {x['got']}")
    return "\n".join(lines)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--json"]
    result = main(args[0] if args else "/docs")
    print(json.dumps(result, indent=2) if "--json" in sys.argv else report(result))
