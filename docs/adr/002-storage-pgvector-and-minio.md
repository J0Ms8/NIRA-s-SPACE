# ADR 002: Storage Architecture (`PostgreSQL + pgvector` and `MinIO`)

- **Status:** Accepted
- **Date:** 2026-12-04

## Context
NIRA SPACE requires relational persistence (users, API keys, registry, conversations, tasks, audit logs), vector storage for document chunk retrieval, and object storage for uploaded media and generated documents (PDF/DOCX/XLSX/PPTX/CSV).

## Decision
1. Use `pgvector/pgvector:pg16` as a unified relational + vector database in development and baseline production, wrapped behind a `VectorStore` abstraction so Qdrant can be plugged in later without changing callers.
2. Use `MinIO` (S3-compatible) in Docker Compose (`cgr.dev/chainguard/minio:latest`, chosen because Docker Hub `minio/minio` deprecated public pulls and `quay.io/minio/minio` returned 401) behind an `ObjectStore` ABC, paired with a `LocalFilesystemObjectStore` implementation for fast isolated unit tests.

## Consequences
- Saves significant laptop RAM/CPU by avoiding an extra Qdrant container in Phase 1–2 while preserving ACID permissions (`user_id` ownership joins) between `files` and `document_chunks`.
- Clean migration path to external S3 or Qdrant when production scale warrants it.
