# LifeLink

> **1st place, Fetch.ai track, UC Berkeley AI Hackathon 2026.** [Devpost](https://devpost.com/software/lifelink-soibwr)

Verified multi-center blood supply coordination — an ASI:One-driven multi-agent
system. A hospital clinician sends a blood request in natural language and gets
back a coordinated, paid, custody-verified response from multiple licensed
centers.

A Hospital Personal Agent speaks the uAgents Chat Protocol, normalizes the
request, and forwards it to an Orchestrator Agent that runs the workflow: center
discovery, UCP-style offers, allocation, donor-agent acceptance, Stripe test-mode
escrow, hash-chained custody receipts, and capture gated on verified delivery.
Two paths — Normal SLA and Emergency QSLA — run on a deterministic medical rule
engine at the core.

## Quickstart

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate
# Unix:     source .venv/bin/activate

pip install -e ".[mongo,llm,agentverse,geo-mcp,aevs]"   # optional extras as needed

# Configure services (MongoDB Atlas, Stripe, ASI:One, etc.)
cp .env.example .env            # then fill in your values

# Run the demo
python scripts/reset_demo.py            # seed deterministic demo data
python scripts/run_agent_demo.py --direct   # Normal SLA flow
python scripts/run_emergency_demo.py        # Emergency QSLA flow
python scripts/print_summary.py             # custody receipts + final state
```

## Layout

```
src/lifelink/domain/        # pure domain rules (compatibility, eligibility, allocation,
                            #   custody, payments, normalization)
src/lifelink/persistence/   # MongoDB-backed repository layer
src/lifelink/orchestrator/  # Normal SLA + Emergency QSLA flow and payment hooks
src/lifelink/llm/           # LLM-native agent loop, personas, tools, memory
src/lifelink/ucp/           # UCP commerce binding (merchant server, checkout, payment)
src/lifelink/phi/           # PHI vault (HIPAA-style separation)
src/lifelink/events/        # append-only event stream + API
agents/                     # local uAgents (Hospital, Center, Donor, Orchestrator, ...)
agents/specs/               # LLM persona specs (loaded at runtime)
mcp_servers/                # local MCP/tool servers (geo/maps, notifications)
scripts/                    # seed / summary / demo / smoke scripts
dashboard/                  # React event-stream dashboard
```

## Configuration

Copy `.env.example` to `.env` and fill in your credentials. Key variables:

- `MONGODB_URI` / `MONGODB_DB` — MongoDB Atlas connection (authoritative store).
- Stripe, ASI:One, Fetch.ai, Slack, and Geo keys — see `.env.example` for the full list.

## Guardrails (encoded in the domain)

- Donors are never paid; centers charge a service fee to hospitals.
- Blood flows donor → licensed center (tested) → hospital. No peer-to-peer.
- Fresh donations cannot serve same-day emergencies; emergencies use pre-tested stock only.


