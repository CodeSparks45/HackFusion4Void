# Case memory (RAG): semantic search over past grievances

The brief asks the system to embed grievances in a vector store and retrieve the top-k similar past
cases as supporting evidence. Policy and SOP documents already used hybrid keyword + vector search.
Past cases were matched by keywords only, so a complaint in Marathi or Hindi could not find an
English case that described the same problem. This change closes that gap.

## How it works

1. `mock_grievance_history` gets four columns (migration `0022`): `embedding`, `embedding_provider`,
   `embedding_model`, `embedded_at`. PostgreSQL uses `vector(768)` with an HNSW cosine index; SQLite stores
   JSON text.
2. `python -m app.cli.embed_history` embeds each case as `category. subcategory. complaint_text`
   (the problem, not the fix). It is resumable: only cases without an embedding are processed.
3. `retrieve_historical_cases` fuses two rankings with Reciprocal Rank Fusion:
   keyword/full-text relevance and semantic similarity. Each result reports how it was found in
   `retrieval_source`: `HISTORICAL_HYBRID_RRF`, `HISTORICAL_VECTOR`, `HISTORICAL_FTS` or `HISTORICAL_LEXICAL`.

## Safety rules (unchanged or strengthened)

- **Sensitive and identity-hiding cases are never embedded**, so their text is never sent to an
  embedding provider. They stay keyword-searchable for admins only.
- **Protected complaints are never sent as a query.** The recommendation flow passes
  `allow_semantic=False` when the grievance is sensitive or identity-hiding.
- Citizens still get no case memory; officers still see only their own department and never
  sensitive cases. Excerpts are still PII-redacted.
- **Failure is isolated.** No embeddings stored, no API key, a quota error or a pgvector error all
  fall back to keyword retrieval without failing the request. No network call is made unless an
  in-scope case actually has an embedding.
- Retrieved cases are supporting evidence only; they never decide an outcome.

## Run it

```
cd backend
GRS_DB_MODE=sqlite ./.venv/bin/python -m alembic upgrade head      # or: python -m app.cli.init_sqlite_dev
GRS_DB_MODE=sqlite ./.venv/bin/python -m app.cli.embed_history     # needs GEMINI_API_KEY
```

`AI_EMBEDDING_PROVIDER=mock` runs the pipeline offline, but mock vectors are **not semantic**; use it
only to check the plumbing.

## Known limits

- `HISTORY_MIN_SEMANTIC_SIMILARITY = 0.60` is a starting value. It has not been calibrated against live
  Gemini output; check a few real Marathi/Hindi queries and adjust.
- On SQLite similarity is computed in Python over the in-scope rows (fine for 800 cases). Use PostgreSQL
  with pgvector for scale and for the demo.
- One query embedding is computed per retrieval; there is no cache yet.
- Re-ingesting a case with changed text keeps its old embedding; run `embed_history --reembed-all`.

## Tests

`backend/tests/test_rag_history_semantic.py` uses an offline multilingual stand-in embedder to check:
a Marathi complaint finds an English case that keyword search misses, sensitive cases are skipped and
never returned to officers, provider failure falls back safely, no provider call happens when nothing is
embedded or semantic search is disallowed, and the migration upgrades and downgrades cleanly.
