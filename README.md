# HackFusion – Agentic AI Grievance Redressal System

A multilingual (**Marathi / Hindi / English**) agentic AI grievance redressal platform for Nanded district governance. Built with **FastAPI**, **LangGraph**, **ChromaDB**, **SQLite**, **Langfuse**, and **Next.js**.

---

## Architecture

```mermaid
flowchart LR
    Citizen["Citizen Portal (Next.js /)"] -->|Text / Voice| API["FastAPI Backend (:8000)"]
    Officer["Officer Workbench (Next.js /officer)"] -->|Review / Assign / Ack| API

    subgraph Agents["LangGraph 5-Node Pipeline"]
        Intake["1. Intake Agent (Ollama qwen2.5:7b -> Groq fallback)"]
        RAG["2. Multilingual RAG (ChromaDB + MiniLM-L12-v2)"]
        Policy["3. Deterministic Policy Gate (Category Master)"]
        Decision["4. Decision & Holistic Priority"]
        Action["5. Action Node (Work Order + Duplicates + SLA + Webhook)"]
        Intake --> RAG --> Policy --> Decision --> Action
    end

    API --> Agents
    Action --> DB[("SQLite DB")]
    Action --> LF["Langfuse Traces"]
    Action -->|EXTERNAL_WEBHOOK_URL| Notify["Next.js /api/notify (Nodemailer)"]
```

---

## 6 Core Capabilities

1. **Conversational Multilingual Intake (`mr` / `hi` / `en`)** — Voice (`faster-whisper` local / Groq Whisper fallback) and multi-turn chat (`backend/app/agents/intake_agent.py`, `backend/app/services/stt.py`).
2. **Deterministic Policy Enforcement** — Grounded in `data/grievance_category_master.csv`; sensitive categories (`is_sensitive=True`) are never auto-closed (`HTTP 403` guard for `AI_SYSTEM`), and `identity_hiding=True` redacts citizen identity and exact locality everywhere (`backend/app/services/policy_gate.py`).
3. **Multilingual RAG Case Memory** — ChromaDB + `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` over 800 historical cases + 30 categories with fuzzy taluka matching (`backend/app/services/rag.py`).
4. **Duplicate Detection & Incident Grouping** — SQL candidate filtering + weighted semantic/location/time-decay scoring (`HIGH` / `MIDDLE` / `LOW` bands) with officer confirmation; each complaint retains its own reference number, status, and SLA (`backend/app/services/duplicates.py`).
5. **Predictive SLA Intelligence** — Computes historical `p50`/`p75`/`p90` durations, raises pre-breach & chronic recurrence alerts, runs a periodic background scanner (`SLA_SCAN_INTERVAL_SECONDS`), and surfaces supervisor bottleneck analytics (`backend/app/services/sla_predictor.py`).
6. **Autonomous Backend Execution & Outbound Webhooks** — Creates work orders, logs simulated Email/WhatsApp notifications, dispatches mock department webhooks, and optionally posts to `EXTERNAL_WEBHOOK_URL` (e.g. Next.js `/api/notify` with Nodemailer SMTP).

---

## Quick Start (Docker Compose)

1. **Copy environment template:**
   ```bash
   cp .env.example .env
   ```
   Optional: copy `frontend/.env.local.example` to `frontend/.env.local` if you want real SMTP email delivery via Nodemailer (`ENABLE_REAL_EMAIL=true`).

2. **Start Ollama on host (recommended) or via Compose profile:**
   ```bash
   ollama pull qwen2.5:7b
   ```
   *(If you don't have local Ollama, set `GROQ_API_KEY` in `.env` for automatic fallback, or run `docker compose --profile local-ollama up --build`.)*

3. **Run Backend + Frontend:**
   ```bash
   docker compose up --build
   ```
   - **Citizen Portal:** http://localhost:3000
   - **Officer Workbench:** http://localhost:3000/officer
   - **Backend API & Swagger Docs:** http://localhost:8000/docs

---

## Local Development (Without Docker)

### Backend
```bash
cd backend
pip install -r requirements.txt
python -m app.db.seed --with-vectors
uvicorn app.main:app --reload --port 8000
```

### Frontend
```bash
cd frontend
cp .env.local.example .env.local
npm install --legacy-peer-deps
npm run dev
```

### Langfuse Observability (Optional)
1. Create a project at [cloud.langfuse.com](https://cloud.langfuse.com).
2. Set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_HOST` in `.env`.
3. Verify with `POST /api/observability/hello`.

---

## Key API Endpoints

| Area | Endpoints |
|---|---|
| **Reference Data** | `GET /api/categories`, `GET /api/departments`, `GET /api/grievances/history` |
| **Intake & Agent** | `POST /api/intake/transcribe`, `POST /api/intake/turn`, `POST /api/agents/process` |
| **Grievances** | `GET /api/grievances`, `POST /api/grievances`, `GET /api/grievances/{ref_no}`, `PATCH /api/grievances/{ref_no}/status`, `PATCH /api/grievances/{ref_no}/assign`, `POST /api/grievances/{ref_no}/confirm-resolution`, `POST /api/grievances/{ref_no}/dispute`, `POST /api/grievances/{ref_no}/reopen` |
| **RAG** | `POST /api/rag/index`, `POST /api/rag/search` |
| **Duplicates & SLA** | `GET /api/duplicate-groups`, `PATCH /api/duplicate-groups/{incident_code}/confirm`, `GET /api/alerts`, `POST /api/alerts/scan`, `PATCH /api/alerts/{alert_id}/acknowledge`, `GET /api/analytics/bottlenecks` |
| **Ops & Webhooks** | `GET /api/audit-logs`, `GET /api/notifications`, `GET /api/webhooks/deliveries`, `POST /api/webhooks/mock/{webhook_id}`, `POST /api/observability/hello` |
| **Frontend Notify** | `POST /api/notify` (Next.js Nodemailer route) |

---

## Demo Scenarios

1. **Routine Civic Complaint (Auto-Workflow):** Submit a water supply or road pothole complaint in Marathi/Hindi/English -> confirm AI draft -> ticket is created with `Auto-Resolved` / work order dispatched -> citizen can **Confirm** or **Dispute** in the tracker.
2. **Sensitive & Identity-Hiding Case:** Submit a `C010` (Exposed wire) or `C030` (Confidential medical-service access) complaint -> `AI_SYSTEM` auto-closure is blocked (`Pending Human Review`), contact/locality are `[REDACTED]` across DB, UI, and webhooks, and `HUMAN_OFFICER` review is required in `/officer`.
3. **Duplicate Clustering & Proactive SLA Escalation:** Submit two similar complaints in the same taluka/category -> inspect the cluster in `/officer` -> **Duplicate Clusters**; run **Scan SLA** in **SLA Alerts** and view **Bottleneck Analytics**.

---

## Running Tests

```bash
cd backend
python -m pytest -v
```
