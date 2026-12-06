"""Chunk-size experiment (plan item A11, decision record 0011): python -m eval.chunking [docs_dir] [--json]

Two ways to cut the documents, each at several sizes and overlaps, measured with run_eval's retrieval scores (Hit@1,
Hit@3, Hit@5, MRR for BM25, dense and hybrid) on the answerable questions of eval/questions.json:
  clause   the shipped way: one chunk per numbered clause, a clause longer than `size` words cut into `size`-word
           pieces that overlap by `overlap` words (parse_document(cap=size, overlap=overlap))
  window   structure-blind: each document's clause text run together and cut into `size`-word windows that overlap
           by `overlap` words, ignoring clause boundaries (the usual fixed-size chunking)

One acceptance rule for both: a chunk is a hit only if it contains the whole accepted clause, because the answer step
needs the rule itself, not part of it. For clause chunks that no size cuts (the shipped setting on this corpus) this is
run_eval's rule. "Words read" is the mean length of the five hybrid chunks the answer step would see: the cost side.
Each setting builds its index in well under a second; the whole run takes seconds.
"""
import json
import sys
from pathlib import Path

from app.rag.engine import CHUNK_WORDS, OVERLAP_WORDS, Counter, Passage, build_index, handoffs, parse_document, tokens
from app.rag.library import read_pdf, resolve_versions
from eval.run_eval import ANSWER_TOP, is_accepted, load_questions, retrieval_orders, retrieval_scores

CLAUSE_SIZES, CLAUSE_OVERLAPS = (15, 30, 60, 120), (0, 5, 10)
WINDOW_SIZES, WINDOW_OVERLAPS = (30, 60, 120), (0, 10, 20)
SHIPPED = ("clause", CHUNK_WORDS, OVERLAP_WORDS)


def read_corpus(docs_dir: str) -> list[tuple[str, list[str]]]:
    return [(f.stem, read_pdf(f)) for f in sorted(Path(docs_dir).glob("*.pdf"))]


def clause_chunks(corpus, size: int, overlap: int):
    """Shipped chunking. Returns the passages' documents, the passages, and an acceptance rule."""
    docs, passages = resolve_versions([parse_document(pages, stem, size, overlap) for stem, pages in corpus])
    split = {(p.doc_id, p.version, p.section.split(" ")[0]) for p in passages if "(part" in p.section}
    def accept(p: Passage, golds) -> bool:
        return is_accepted(p.doc_id, p.section, golds) and (p.doc_id, p.version, p.section.split(" ")[0]) not in split
    return docs, passages, accept


def window_chunks(corpus, size: int, overlap: int):
    """Fixed windows over each document's clause text, blind to clause boundaries."""
    sources, covers = [], {}
    for stem, pages in corpus:
        doc, clauses = parse_document(pages, stem, cap=10 ** 6, overlap=0)     # whole clauses, in order
        words, owner = [], []
        for c in clauses:
            w = c.text.split()
            words += w
            owner += [c] * len(w)
        spans = {}
        for i, c in enumerate(owner):
            spans.setdefault(c.section, [i, i])[1] = i + 1
        windows = []
        for n, start in enumerate(range(0, max(len(words) - overlap, 1), size - overlap)):
            end = min(start + size, len(words))
            p = Passage(doc["doc_id"], doc["title"], doc["version"], doc["status"], f"w{n + 1}",
                        owner[start].page, " ".join(words[start:end]), doc["effective"])
            p.terms = Counter(tokens(p.text + " " + p.title))
            p.refers_to = handoffs(p.text, p.doc_id)
            covers[(p.doc_id, p.version, p.section)] = {s for s, (a, b) in spans.items() if start <= a and b <= end}
            windows.append(p)
        sources.append((doc, windows))
    docs, passages = resolve_versions(sources)
    def accept(p: Passage, golds) -> bool:
        return any((p.doc_id, s) in golds for s in covers[(p.doc_id, p.version, p.section)])
    return docs, passages, accept


def measure(corpus, qs, strategy: str, size: int, overlap: int) -> dict:
    docs, passages, accept = (clause_chunks if strategy == "clause" else window_chunks)(corpus, size, overlap)
    index = build_index(passages, docs, version=f"{strategy}-{size}-{overlap}")
    scores = retrieval_scores(index, qs, accept)
    answerable = [q for q in qs if q["doc"] is not None]
    read = [sum(len(index.passages[i].text.split()) for i in retrieval_orders(index, q["q"])["hybrid"][:ANSWER_TOP])
            for q in answerable]
    return {"strategy": strategy, "size": size, "overlap": overlap, "chunks": len(passages),
            "mean_words": round(sum(len(p.text.split()) for p in passages) / max(len(passages), 1), 1),
            "words_read": round(sum(read) / max(len(read), 1), 1), **scores,
            "shipped": (strategy, size, overlap) == SHIPPED}


def settings() -> list[tuple[str, int, int]]:
    grid = [("clause", s, o) for s in CLAUSE_SIZES for o in CLAUSE_OVERLAPS]
    grid += [("window", s, o) for s in WINDOW_SIZES for o in WINDOW_OVERLAPS]
    return grid + ([SHIPPED] if SHIPPED not in grid else [])


def rank_key(r: dict) -> tuple:
    """Highest hybrid MRR, then Hit@1, then fewer words read."""
    return r["hybrid"]["mrr"], r["hybrid"]["hit1"], -r["words_read"]


def best(rows: list[dict]) -> list[dict]:
    """Every setting tied for best (equal settings can give the very same index)."""
    top = max(rank_key(r) for r in rows)
    return [r for r in rows if rank_key(r) == top]


def main(docs_dir: str) -> list[dict]:
    corpus, qs = read_corpus(docs_dir), load_questions()
    return [measure(corpus, qs, *s) for s in sorted(settings())]


def report(rows: list[dict]) -> str:
    n = sum(q["doc"] is not None for q in load_questions())
    lines = [f"{n} answerable questions; a hit = a chunk holding the whole accepted clause; * = shipped, > = best", "",
             "  strategy  size  overlap  chunks  words/chunk  words read   hybrid Hit@1  Hit@3  Hit@5  MRR    "
             "bm25 MRR  dense MRR"]
    top = best(rows)
    for r in rows:
        h = r["hybrid"]
        mark = (">" if r in top else " ") + ("*" if r["shipped"] else " ")
        lines.append(f"{mark}{r['strategy']:<9}{r['size']:>5}{r['overlap']:>9}{r['chunks']:>8}{r['mean_words']:>13}"
                     f"{r['words_read']:>12}{h['hit1']:>15.3f}{h['hit3']:>7.3f}{h['hit5']:>7.3f}{h['mrr']:>7.3f}"
                     f"{r['bm25']['mrr']:>10.3f}{r['dense']['mrr']:>11.3f}")
    return "\n".join(lines)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--json"]
    result = main(args[0] if args else "/docs")
    print(json.dumps(result, indent=2) if "--json" in sys.argv else report(result))
