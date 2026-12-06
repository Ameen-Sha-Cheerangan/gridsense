# Decision record 0023: feedback on knowledge answers

**Squad / author:** Knowledge Assistant  
**Status:** accepted

## Context
The console lets a user rate each Knowledge Assistant answer with a thumbs up or down and an optional note
(`POST /api/v1/ask/feedback`). A rating means little without what was rated: the question, the answer text, the
passages it cited, and which index, model and prompt produced it (`index_version` and `generation`, records 0012 and
0017). `POST /ask` is stateless: it stores no answers, so there is no answer id to point to.

Two questions: where the feedback is kept, and how the answer it rates gets there.

## Options considered
1. **The client sends the answer back with the rating; the service stores both in a new table `answer_feedback`
   (migration 0005).** `/ask` stays as it is. The user comes from the token and the time from the database, so
   neither can be set by the client.
2. **Store every answer at `/ask` and return an `answer_id`; feedback names the id.** The stored answer cannot be
   altered by the client, but every question becomes a database write (the read path has none today) and the
   response of `/ask` changes, for a feature most answers never use.
3. **A row in `audit_log`** with the rating in `detail`. No migration, but the audit log is for actions that change
   something (documents, decisions); ratings would be mixed with them and hard to query by index or prompt version.

## Decision
Option 1. One table holds everything a reviewer needs in one row: rating, note, question, answer text, `refused`,
citations (JSONB), `index_version`, generation mode, model and prompt version, user, `created_at` (UTC). The service
checks that the answer has the shape `/ask` returns (otherwise 422) and takes the user from the token.

**What it is for:** reviewing answers. "Thumbs down" rows, grouped by `index_version` or `prompt_version`, show
where retrieval, refusal or generation went wrong; a reviewer can turn a bad answer into a new question for
`eval/questions.json` (dev split) and see whether a change to the index or the prompt fixes it. Nothing trains on
these rows, and the ratings do not change answers.

## Consequences
- The stored answer is what the client sent, not a server copy: a client could send an answer the service never
  gave. Acceptable for an internal tool behind login, where the user is recorded with each row; if the ratings ever
  feed something automatic, move to option 2.
- No duplicate check on the server: the console sends once per answer and disables the control after it.
- No endpoint reads the feedback yet; reviewers query the table (`services/knowledge/README.md`, "Check it by hand").
