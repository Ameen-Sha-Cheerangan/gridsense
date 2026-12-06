import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../../api/client";
import type { Answer, Generation } from "../../api/types";
import { Card, ErrorBox, Loading, Status } from "../../shared/states";

const EXAMPLES = [
  "How many complaints from one feeder count as a cluster?",
  "What should a crew do when a conductor is on the ground?",
  "How soon must a billing dispute be acknowledged?",
];

/** How the answer was produced: written by the model and checked, a quoted passage, or refused before generation. */
function generationText(g: Generation): string {
  if (g.mode === "llm") return `Written by ${g.model} (prompt ${g.prompt_version}); every statement checked against the cited passages`
    + (g.unsupported_claims ? `, ${g.unsupported_claims} removed` : "");
  if (g.mode === "quote") return `Quoted from the best passage, no model text${g.fallback ? ` (model not used: ${g.fallback})` : ""}`;
  return "Refused before any generation";
}

/** Thumbs up or down with an optional note, sent once with the question and the answer as shown (POST /ask/feedback).
 *  Four states: choosing, sending, failed (with a retry), recorded (the control stays disabled). */
function AnswerFeedbackControl({ question, answer }: { question: string; answer: Answer }) {
  const [rating, setRating] = useState<"up" | "down" | null>(null);
  const [note, setNote] = useState("");
  const send = useMutation({
    mutationFn: () => api.answerFeedback({ question, answer, rating: rating!, note: note.trim() || undefined }),
  });
  const locked = send.isPending || send.isSuccess;

  if (send.isSuccess) {
    return <p className="small" role="status"><Status kind="good">Feedback recorded</Status> Thank you.</p>;
  }
  return (
    <form className="form" aria-label="Feedback on this answer" onSubmit={(e) => { e.preventDefault(); if (rating) send.mutate(); }}>
      <div className="row" role="group" aria-label="Was this answer useful?">
        <span className="muted small">Was this answer useful?</span>
        <button type="button" className={`btn small ${rating === "up" ? "" : "btn-quiet"}`} aria-pressed={rating === "up"}
          disabled={locked} onClick={() => setRating("up")}><span aria-hidden="true">👍</span> Yes</button>
        <button type="button" className={`btn small ${rating === "down" ? "" : "btn-quiet"}`} aria-pressed={rating === "down"}
          disabled={locked} onClick={() => setRating("down")}><span aria-hidden="true">👎</span> No</button>
      </div>
      {rating && (
        <>
          <label>Note (optional) <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} disabled={locked}
            placeholder="What was wrong or missing?" /></label>
          <div><button className="btn small" disabled={locked}>{send.isPending ? "Sending…" : "Send feedback"}</button></div>
        </>
      )}
      {send.isError && <ErrorBox error={send.error} onRetry={() => send.mutate()} />}
    </form>
  );
}

export function KnowledgeAssistant() {
  const [question, setQuestion] = useState("");
  const [old, setOld] = useState(false);
  const ask = useMutation({ mutationFn: (q: string) => api.ask(q, old) });

  function submit(q: string) {
    const text = q.trim();
    if (text.length >= 3) { setQuestion(text); ask.mutate(text); }
  }

  return (
    <div className="page narrow">
      <header className="page-head">
        <h1>Knowledge Assistant</h1>
        <p className="muted">Answers come only from the procedure documents, with the clause they came from. If the documents do not cover it, it says so.</p>
      </header>
      <form className="ask" onSubmit={(e) => { e.preventDefault(); submit(question); }}>
        <label className="sr-only" htmlFor="q">Question</label>
        <input id="q" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="Ask about a procedure or policy" maxLength={1000} />
        <button className="btn" disabled={ask.isPending || question.trim().length < 3}>Ask</button>
      </form>
      <label className="small"><input type="checkbox" checked={old} onChange={(e) => setOld(e.target.checked)} /> Include superseded versions</label>
      {!ask.data && !ask.isPending && !ask.isError && (
        <div className="examples">
          <p className="muted small">Try:</p>
          {EXAMPLES.map((q) => <button key={q} className="btn btn-quiet small" onClick={() => submit(q)}>{q}</button>)}
        </div>
      )}
      {ask.isPending && <Loading label="Searching the documents" />}
      {ask.isError && <ErrorBox error={ask.error} onRetry={() => submit(question)} />}
      {ask.data && (
        ask.data.refused ? (
          <Card title="No answer in the documents">
            <p><Status kind="neutral">Not covered</Status> {ask.data.reason ?? "The procedures do not cover this question."}</p>
            <p className="muted small">Ask your supervisor or check with the document owner.</p>
            {ask.data.generation && <p className="muted small">{generationText(ask.data.generation)}</p>}
            <AnswerFeedbackControl key={ask.submittedAt} question={ask.variables} answer={ask.data} />
          </Card>
        ) : (
          <Card title="Answer">
            {ask.data.reason && (
              <div className="state state-degraded" role="status">
                <span className="status-icon" aria-hidden="true">◐</span>
                <div><p>{ask.data.reason}</p></div>
              </div>
            )}
            <p className="answer">{ask.data.answer}</p>
            <h3>Sources</h3>
            <ul className="citations">
              {ask.data.citations.map((c, i) => (
                <li key={i}>
                  <strong>{c.document} §{c.section}</strong> <span className="muted small">page {c.page}{c.effective && `, effective ${c.effective}`}</span>
                  {c.verified === false && <Status kind="warning">Not verified</Status>}
                  <blockquote>{c.snippet}</blockquote>
                </li>
              ))}
            </ul>
            <p className="muted small">Index {ask.data.index_version}
              {ask.data.generation && <span className="block">{generationText(ask.data.generation)}</span>}</p>
            <AnswerFeedbackControl key={ask.submittedAt} question={ask.variables} answer={ask.data} />
          </Card>
        )
      )}
    </div>
  );
}
