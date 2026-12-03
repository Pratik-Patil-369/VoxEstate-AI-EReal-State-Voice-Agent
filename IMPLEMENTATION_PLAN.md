# Implementation plan

1. Local foundation: run pgvector + FastAPI; verify health, property creation, ingestion and retrieval.
2. Voice agent: start LiveKit worker; connect a browser participant; test speech, RAG tool use, interruptions and transcripts.
3. Phone calls: configure SIP trunk, inbound number and dispatch rule in LiveKit; test with controlled callers and clear call/recording notices.
4. Business workflows: add lead capture, visit booking, human transfer, summaries and admin dashboard.
5. Production: deploy API, database and worker separately; add authentication, authorization, PII retention, rate limits, observability and end-to-end tests.
