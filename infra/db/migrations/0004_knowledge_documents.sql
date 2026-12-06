-- Knowledge assistant: documents registered or uploaded through POST /api/v1/documents (decision record 0010).
-- Before this, registrations were kept in the service's memory and lost on restart, and no file could be uploaded.
-- A row without a file is a registration (status 'pending_ingest', shown as DOC-<id>); a row with a file is indexed
-- at upload and again at every start. The shipped PDFs in data/raw/documents are not stored here.
CREATE TABLE IF NOT EXISTS knowledge_documents (
  id BIGSERIAL PRIMARY KEY,
  doc_id TEXT,                                   -- from the PDF's "Document <id> | Version ..." line, else DOC-<id>
  title TEXT NOT NULL,
  version TEXT NOT NULL,
  effective TEXT,
  status TEXT NOT NULL CHECK (status IN ('pending_ingest', 'current', 'superseded')),
  filename TEXT,
  sha256 TEXT,
  pdf BYTEA,
  pages INT,
  passages INT,
  registered_by TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  indexed_at TIMESTAMPTZ,
  UNIQUE (title, version),
  CHECK ((pdf IS NULL) = (status = 'pending_ingest')));
CREATE UNIQUE INDEX IF NOT EXISTS ux_knowledge_documents_doc_version
  ON knowledge_documents (doc_id, version) WHERE doc_id IS NOT NULL;

GRANT SELECT, INSERT, UPDATE ON knowledge_documents TO app_rw;
GRANT USAGE, SELECT ON SEQUENCE knowledge_documents_id_seq TO app_rw;
