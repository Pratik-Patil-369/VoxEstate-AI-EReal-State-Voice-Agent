# VoxEstate AI — Real Estate Calling Agent & RAG CRM

VoxEstate AI is a full-stack AI calling agent and CRM for real-estate teams. It combines a property inventory, lead CRM, site-visit scheduling, call history & AI follow-up reports, a PDF/DOCX/TXT RAG knowledge base with a Knowledge Gaps loop, and a LiveKit voice-agent worker.

## Live Deployment

- **Web Dashboard:** https://voxestate-ai-web.onrender.com
- **Backend API:** https://voxestate-ai-api.onrender.com
- **Interactive API Docs:** https://voxestate-ai-api.onrender.com/docs
- **Health Check:** https://voxestate-ai-api.onrender.com/health

## What is included

### Web application
- Dashboard with business metrics and property/lead snapshots
- Property inventory with search and add-property form
- Lead CRM with customer requirements and status
- Appointment / site-visit scheduling
- Call-history view
- AI assistant workspace with a chat preview and voice-configuration guidance
- Responsive desktop, tablet and mobile layouts

### Backend API
- FastAPI REST API
- PostgreSQL + pgvector storage
- Property listing and search endpoints
- Lead creation and status updates
- Appointment creation and listing
- Call record storage and listing
- Knowledge ingestion and retrieval endpoints
- Seed property catalogue for first launch

### Voice and retrieval layer
- LiveKit Agents Python worker skeleton
- STT / LLM / TTS pipeline using the LiveKit OpenAI plugin and Silero VAD
- Property search tool for the agent
- RAG embedding/retrieval using `text-embedding-3-small` when an OpenAI API key is configured

## Run with Docker Compose

Requirements: Docker Engine and Docker Compose plugin.

```bash
cp .env.example .env
# Add OPENAI_API_KEY to .env if you want to enable embedding-based RAG.
docker compose up --build
```

Open:
- Web dashboard: http://localhost:3000
- API: http://localhost:8000
- Interactive API docs: http://localhost:8000/docs
- Health: http://localhost:8000/health

The API seeds four sample Pune listings on an empty database. The sample listings are fictional demo data; replace them with verified inventory before using the system with customers.

## Run the web app without Docker

Start the database and API first (or point the frontend at an existing API):

```bash
cd apps/web
npm install
npm run dev
```

Vite runs at http://localhost:5173. The frontend expects the API at `http://localhost:8000` by default. Override it with `VITE_API_URL` at build time if required.

## Run the LiveKit agent worker

The worker is a separate long-running process. Configure the LiveKit and OpenAI credentials in `apps/agent/.env` (copy from `.env.agent.example`) and ensure `CALL_ESTATE_API_URL` points to the API service.

```bash
cd apps/agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.agent.example .env
# Fill in LiveKit and OpenAI credentials.
python agent.py dev
```

The worker requires a LiveKit project. Real inbound phone calls additionally require a SIP trunk/provider, a phone number, and a LiveKit SIP dispatch configuration. Browser voice calling requires a room/token flow and frontend LiveKit client integration; the current dashboard includes the workspace and configuration entry point, not a fully provisioned browser calling client.

## API examples

Create a property:

```bash
curl -X POST http://localhost:8000/properties \
  -H 'Content-Type: application/json' \
  -d '{"name":"Sunrise Residency","city":"Pune","locality":"Hinjawadi","bedrooms":2,"price_inr":7800000,"available_units":4,"description":"2 BHK homes with gym and parking."}'
```

Create a lead:

```bash
curl -X POST http://localhost:8000/leads \
  -H 'Content-Type: application/json' \
  -d '{"name":"Aarav Shah","phone":"+919876543210","budget_inr":8000000,"preferred_location":"Hinjawadi","bedrooms":2}'
```

Schedule a visit:

```bash
curl -X POST http://localhost:8000/appointments \
  -H 'Content-Type: application/json' \
  -d '{"customer_name":"Aarav Shah","phone":"+919876543210","scheduled_at":"2026-12-10T11:00","status":"Scheduled"}'
```

Ingest a brochure or approved property text (requires `OPENAI_API_KEY`):

```bash
curl -X POST http://localhost:8000/knowledge/ingest \
  -H 'Content-Type: application/json' \
  -d '{"source":"sunrise-brochure","text":"Sunrise Residency is a 2 BHK project in Hinjawadi, Pune. Starting price is INR 78 lakh. Amenities include gym, parking and 24-hour security."}'
```

Search property facts:

```bash
curl 'http://localhost:8000/knowledge/search?q=2%20BHK%20Hinjawadi%20amenities'
```

## Project structure

```text
callestate-ai/
├── apps/
│   ├── api/          # FastAPI application and Dockerfile
│   ├── agent/        # LiveKit Agents worker
│   └── web/          # React + Vite dashboard
├── packages/core/    # Settings, SQLAlchemy models, schemas, RAG
├── docker-compose.yml
├── .env.example
└── README.md
```

## Important implementation boundaries

This repository is a runnable full-stack MVP foundation, not a production-ready telephony SaaS. The dashboard and CRUD API are implemented; the LiveKit worker is a starting voice pipeline that must be validated against the selected LiveKit project and plugin versions. Browser calling, SIP provisioning, authentication/RBAC, calendar-provider integration, human transfer, call recording/consent workflows, migrations, automated tests, monitoring, and production hardening remain to be completed before real customer deployment. Do not use the fictional seed inventory as factual property information.

## Security checklist before deployment

- Add authentication, role-based access and tenant isolation.
- Store secrets only in deployment secret storage; never commit `.env` files.
- Add request validation, rate limiting, audit logs and database migrations.
- Define caller consent, recording disclosure, retention and deletion policies.
- Restrict CORS to the deployed frontend domain.
- Use verified inventory and test all tool responses against source records.
- Run integration, load, failure-mode and telephony tests.
