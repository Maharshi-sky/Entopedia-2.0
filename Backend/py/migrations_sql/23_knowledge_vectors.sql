-- 23_knowledge_vectors.sql
--
-- Knowledge Hub meaning search: each chunk also gets an embedding (BAAI/bge-small-en-v1.5, 384 numbers, made on
-- the server by fastembed; app/services/embeddings.py), and questions are matched by meaning as well as by words
-- (app/services/knowledge.py search). Additive: the column may stay NULL, and a chunk without one is still found
-- by its words.
--
-- pgvector goes in the `extensions` schema, as Supabase does with its other extensions; that schema is on the
-- search_path, so the type and the <=> operator need no prefix.

CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;

ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding vector(384);

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_embedding
  ON knowledge_chunks USING hnsw (embedding vector_cosine_ops);
