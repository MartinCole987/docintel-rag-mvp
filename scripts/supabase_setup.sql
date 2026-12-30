-- Run once in the Supabase SQL editor (the app also does this automatically on first start).
create extension if not exists vector;

-- Optional but recommended once you have many chunks: an approximate-nearest-neighbour index.
-- Run AFTER the app has created its tables (first start), then:
-- create index if not exists chunks_embedding_hnsw on chunks using hnsw (embedding vector_cosine_ops);
