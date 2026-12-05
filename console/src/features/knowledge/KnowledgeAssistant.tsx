import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../../api/client";
import { Card, ErrorBox, Loading, Status } from "../../shared/states";

const EXAMPLES = [
  "How many complaints from one feeder count as a cluster?",
  "What should a crew do when a conductor is on the ground?",
  "How soon must a billing dispute be acknowledged?",
];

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
          </Card>
        ) : (
          <Card title="Answer">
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
            <p className="muted small">Index {ask.data.index_version}</p>
          </Card>
        )
      )}
    </div>
  );
}
