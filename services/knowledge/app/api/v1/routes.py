"""Knowledge API (contracts/api/knowledge.yaml). Thin HTTP layer over app/rag/engine.py (brief Figure 10)."""
import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.security import require_role
from app.rag.engine import Index, answer, build_index, parse_document

router = APIRouter(tags=["knowledge"])
Reader = Annotated[dict, Depends(require_role("engineer", "operator"))]
Cfg = Annotated[Settings, Depends(get_settings)]


@lru_cache
def get_index(docs_dir: str) -> Index:
    from pypdf import PdfReader          # imported here so tests of the search need no PDFs

    passages, docs = [], []
    for f in sorted(Path(docs_dir).glob("*.pdf")):
        pages = [pg.extract_text() or "" for pg in PdfReader(f).pages]
        doc, ps = parse_document(pages, f.stem)
        docs.append(doc)
        passages.extend(ps)
    return build_index(passages, docs)


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    filters: dict = Field(default_factory=dict,
                          description='Optional: {"doc_ids": ["SOP-03"], "include_superseded": false}')


class Citation(BaseModel):
    document: str
    section: str
    page: int
    score: float
    snippet: str
    effective: str | None = None
    verified: bool = True


class Answer(BaseModel):
    answer: str | None
    refused: bool
    reason: str | None
    citations: list[Citation]
    index_version: str


class Doc(BaseModel):
    doc_id: str
    title: str
    version: str
    effective: str | None
    status: str


class DocList(BaseModel):
    items: list[Doc]


class DocIn(BaseModel):
    title: str
    version: str
    effective: str | None = None


@router.post("/ask", response_model=Answer)
def ask(body: Question, user: Reader, settings: Cfg):
    return answer(get_index(settings.docs_dir), body.question, body.filters)


@router.get("/ask/stream")
def ask_stream(user: Reader, settings: Cfg, question: str = Query(min_length=3, max_length=1000)):
    """Server-sent events: 'token' events with the answer words, then one 'citations' event, then 'done'."""
    a = answer(get_index(settings.docs_dir), question)

    def events():
        for word in (a["answer"] or a["reason"] or "").split(" "):
            yield f"event: token\ndata: {json.dumps(word + ' ')}\n\n"
        yield f"event: citations\ndata: {json.dumps(a['citations'])}\n\n"
        yield f"event: done\ndata: {json.dumps({'refused': a['refused']})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


_registered: list[Doc] = []


@router.get("/documents", response_model=DocList)
def documents(user: Annotated[dict, Depends(require_role("engineer"))], settings: Cfg):
    return DocList(items=[Doc(**d) for d in get_index(settings.docs_dir).docs] + _registered)


@router.post("/documents", response_model=Doc, status_code=201)
def add_document(body: DocIn, user: Annotated[dict, Depends(require_role("admin"))]):
    """MVP: records the document's details only. Uploading and indexing the file is the squad's next step."""
    if any(d.title == body.title and d.version == body.version for d in _registered):
        raise HTTPException(409, "this title and version are already registered")
    doc = Doc(doc_id=f"DOC-{len(_registered) + 1:03d}", title=body.title, version=body.version,
              effective=body.effective, status="pending_ingest")
    _registered.append(doc)
    return doc
