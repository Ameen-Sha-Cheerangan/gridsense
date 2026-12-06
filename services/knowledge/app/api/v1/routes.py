"""Knowledge API (contracts/api/knowledge.yaml). Thin HTTP layer over app/rag/engine.py (brief Figure 10).

The index lives in app.state.library (app/rag/library.py), built in the lifespan handler, never inside a request.
"""
import hashlib
import json
from datetime import datetime, timezone
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.datastructures import UploadFile

from app.core.db import get_conn
from app.core.security import require_role
from app.rag.engine import Index, answer
from app.rag.library import IndexNotReady, Library, read_pdf, relabel
from app.repositories import documents as repo
from app.repositories import feedback as feedback_repo

router = APIRouter(tags=["knowledge"])
Reader = Annotated[dict, Depends(require_role("engineer", "operator"))]
Admin = Annotated[dict, Depends(require_role("admin"))]
MAX_UPLOAD_BYTES = 10 * 1024 * 1024          # the shipped procedures are 2-4 kB each
UPLOAD_STATUSES = ("current", "superseded")


def get_library(request: Request) -> Library:
    return request.app.state.library


def get_generator(request: Request):
    """The grounded answer step (app/rag/grounded.py), or None to quote only."""
    return getattr(request.app.state, "generator", None)


Lib = Annotated[Library, Depends(get_library)]
Gen = Annotated[object, Depends(get_generator)]


def current_index(lib: Library) -> Index:
    try:
        return lib.get()
    except IndexNotReady as e:
        raise HTTPException(503, str(e))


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


class Generation(BaseModel):
    """How the answer was produced: llm (written by the model, every claim checked), quote (the best passage,
    because no model is configured or it is down: `fallback` says why) or none (refused before generation)."""
    mode: str
    model: str | None = None
    prompt_version: str | None = None
    fallback: str | None = None
    unsupported_claims: int = 0


class Answer(BaseModel):
    answer: str | None
    refused: bool
    reason: str | None
    citations: list[Citation]
    index_version: str
    generation: Generation


class AnswerFeedbackIn(BaseModel):
    """A thumbs up or down on one answer. `answer` is the answer exactly as /ask returned it: answers are not
    stored, so the feedback row keeps what was rated (decision record 0023)."""
    question: str = Field(min_length=3, max_length=1000)
    answer: Answer
    rating: Literal["up", "down"]
    note: str | None = Field(default=None, max_length=500)


class AnswerFeedback(BaseModel):
    feedback_id: int
    status: str
    created_at: datetime


class Doc(BaseModel):
    doc_id: str
    title: str
    version: str
    effective: str | None
    status: str


class DocList(BaseModel):
    items: list[Doc]


class DocIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=20)
    effective: str | None = Field(default=None, max_length=20)


@router.post("/ask", response_model=Answer)
def ask(body: Question, user: Reader, lib: Lib, generator: Gen):
    return answer(current_index(lib), body.question, body.filters, generator=generator)


@router.get("/ask/stream")
def ask_stream(user: Reader, lib: Lib, generator: Gen, question: str = Query(min_length=3, max_length=1000)):
    """Server-sent events: 'token' events with the answer words, then one 'citations' event, then 'done'.
    The answer is generated and checked whole first: no unchecked text is ever streamed."""
    a = answer(current_index(lib), question, generator=generator)

    def events():
        for word in (a["answer"] or a["reason"] or "").split(" "):
            yield f"event: token\ndata: {json.dumps(word + ' ')}\n\n"
        yield f"event: citations\ndata: {json.dumps(a['citations'])}\n\n"
        yield f"event: done\ndata: {json.dumps({'refused': a['refused']})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@router.post("/ask/feedback", response_model=AnswerFeedback, status_code=201)
def ask_feedback(body: AnswerFeedbackIn, user: Reader, conn=Depends(get_conn)):
    """Store a thumbs up or down with the question, the answer, its citations, index and generation, the user from
    the token and the time (UTC). For reviewing answers; nothing trains on it."""
    note = (body.note or "").strip() or None
    row = feedback_repo.record(conn, rating=body.rating, note=note, question=body.question.strip(),
                               answer=body.answer.model_dump(), username=user["username"])
    return AnswerFeedback(feedback_id=row["id"], status="recorded",
                          created_at=row["created_at"].astimezone(timezone.utc))


@router.get("/documents", response_model=DocList)
def documents(user: Annotated[dict, Depends(require_role("engineer"))], lib: Lib, conn=Depends(get_conn)):
    """Indexed documents (shipped and uploaded) with their effective status, then registrations awaiting a file."""
    indexed = [Doc(**d) for d in current_index(lib).docs]
    return DocList(items=indexed + [Doc(**r) for r in repo.pending(conn)])


DOC_IN_SCHEMA = DocIn.model_json_schema()
UPLOAD_SCHEMA = {"type": "object", "required": ["file", "title", "version"], "properties": {
    "file": {"type": "string", "format": "binary", "description": "the PDF, at most 10 MB"},
    **DOC_IN_SCHEMA["properties"]}}


@router.post("/documents", response_model=Doc, status_code=201, openapi_extra={"requestBody": {
    "required": True, "content": {"application/json": {"schema": DOC_IN_SCHEMA},
                                  "multipart/form-data": {"schema": UPLOAD_SCHEMA}}}})
async def add_document(request: Request, user: Admin, lib: Lib, conn=Depends(get_conn)):
    """Register a document (JSON: details only, status pending_ingest) or upload and index it (multipart/form-data
    with the PDF in `file`). An upload with the title and version of a pending registration completes it.
    Either way the record is kept in Postgres; an uploaded document is answerable as soon as this returns."""
    rid = getattr(request.state, "request_id", None)
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        form = await request.form(max_files=1, max_fields=10)
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise RequestValidationError([{"loc": ("body", "file"), "msg": "a PDF file is required",
                                           "type": "missing"}])
        meta = _doc_in({k: v for k, v in form.items() if k != "file" and isinstance(v, str)})
        data = await upload.read(MAX_UPLOAD_BYTES + 1)
        return await run_in_threadpool(_upload, conn, lib, meta, data, upload.filename, user["username"], rid)
    try:
        body = await request.json()
    except ValueError:
        raise RequestValidationError([{"loc": ("body",), "msg": "invalid JSON", "type": "json_invalid"}])
    return await run_in_threadpool(_register, conn, _doc_in(body), user["username"], rid)


def _doc_in(data) -> DocIn:
    try:
        return DocIn.model_validate(data)
    except ValidationError as e:
        raise RequestValidationError(e.errors(include_url=False, include_context=False))


def _register(conn, meta: DocIn, actor: str, rid: str | None) -> Doc:
    if repo.find(conn, meta.title, meta.version):
        raise HTTPException(409, "this title and version are already registered")
    try:
        with conn.transaction():
            row = repo.register(conn, meta.title, meta.version, meta.effective, actor)
            repo.audit(conn, actor, "document_registered", row["doc_id"], rid,
                       {"title": meta.title, "version": meta.version})
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "this title and version are already registered")
    return Doc(**row)


def _upload(conn, lib: Library, meta: DocIn, data: bytes, filename: str | None, actor: str,
            rid: str | None) -> Doc:
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"the file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(422, "file: not a PDF")
    try:
        pages = read_pdf(data)
    except ValueError as e:
        raise HTTPException(422, f"file: {e}")
    current_index(lib)                                         # the shipped documents first, for duplicate checks
    row = repo.find(conn, meta.title, meta.version)
    if row and row["has_file"]:
        raise HTTPException(409, "this title and version are already uploaded")
    try:
        with conn.transaction():
            if row is None:                                    # upload without an earlier registration
                row = repo.register(conn, meta.title, meta.version, meta.effective, actor)
            doc, passages = lib.parse(pages, row["doc_id"])
            stated = doc["version"] != "?"                     # the PDF has its own "Document … | Version …" line
            if stated and doc["version"] != meta.version:
                raise HTTPException(422, f"version: the file says version {doc['version']}, not {meta.version}")
            status = doc["status"] if stated else "current"
            if status not in UPLOAD_STATUSES:
                raise HTTPException(422, f"file: status '{status}' is neither current nor superseded")
            if not passages:
                raise HTTPException(422, "file: no text found (a scanned image needs OCR first)")
            doc_id = doc["doc_id"] if stated else row["doc_id"]
            if lib.has(doc_id, meta.version):
                raise HTTPException(409, f"{doc_id} version {meta.version} is already in the index")
            effective = (doc["effective"] if stated else None) or meta.effective
            sha = hashlib.sha256(data).hexdigest()
            repo.attach_file(conn, row["id"], doc_id=doc_id, effective=effective, status=status, filename=filename,
                             sha256=sha, pdf=data, pages=len(pages), passages=len(passages))
            repo.audit(conn, actor, "document_uploaded", doc_id, rid,
                       {"title": meta.title, "version": meta.version, "sha256": sha, "passages": len(passages)})
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "this document and version are already uploaded")
    lib.add([relabel((doc, passages), doc_id=doc_id, title=meta.title, version=meta.version, effective=effective,
                     status=status)])                          # after the commit: answerable from now on
    return Doc(doc_id=doc_id, title=meta.title, version=meta.version, effective=effective,
               status=lib.status_of(doc_id, meta.version) or status)
