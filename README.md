# ✈️ Airport Operations Coordination Engine
### AI Agent Coordination & Decision Engine

An AI-powered airport operations coordination platform designed to improve operational awareness, assess flight risks, coordinate airport resources, and support informed operational decision-making through intelligent agents and rule-based validation.

---

## 📌 Project Overview

The Airport Operations Coordination Engine is an intelligent coordination platform that combines AI agents, operational tools, rule-based decision support, and human approval mechanisms.

The system aims to assist airport operations teams in monitoring flight activities, identifying operational risks, coordinating airport resources, and generating actionable recommendations.

The project is developed incrementally through milestones.

### Project Development

| Milestone | Focus | Status |
|---|---|---|
| Milestone 1 | Agent Foundation | Completed |
| Milestone 2 | Tool Integration & Action Execution | Developed and tested |
| Future Milestones | Advanced coordination and operational optimization | Planned |

---

# 🏗️ Milestone 1 – Agent Foundation

Milestone 1 established the foundational AI agent architecture, backend services, operational modules, and React frontend.

## 1. AI Planning Agent

- AI-powered planning capabilities.
- LangChain integration.
- LangGraph-based workflow orchestration.
- Gemini LLM integration.
- Structured planning outputs.
- Operational recommendation generation.

## 2. Flight Management System

- Flight information management.
- Flight monitoring.
- Flight risk assessment.
- Flight priority management.
- Flight dependency analysis.
- Flight impact simulation.

## 3. Weather Monitoring

- Weather data integration.
- Rainfall monitoring.
- Weather-related operational risk assessment.
- Weather impact analysis.

## 4. Airport Resource Management

- Gate management.
- Gate availability checking.
- Staff management.
- Staff allocation.
- Staff shift management.
- Resource coordination.

## 5. Operational Monitoring

- Operational Pulse Dashboard.
- Flight risk visualization.
- Operational status monitoring.
- AI recommendation interface.
- Flight priority board.

## 6. Authentication and User Management

- User authentication.
- JWT-based security.
- Role-based access control.
- Pilot and administrator workflows.
- Protected API endpoints.

## 7. Frontend Development

React-based interface featuring:

- Dashboard.
- Flight Operations.
- AI Decisions.
- Agent Monitoring.
- Resource Management.
- Staff Management.
- Weather Monitoring.
- User Management.

---

# 🚀 Milestone 2 – Tool Integration & Action Execution

Milestone 2 extends the foundational architecture by integrating external data providers, operational validation tools, decision-support rules, AI-generated action proposals, and human approval workflows.

## 1. Research Agent Integration

A dedicated Research Agent was integrated into the backend to gather and analyze external operational information.

### Technologies and Integrations

- OpenSky Network API.
- OpenSky OAuth2 authentication.
- Open-Meteo Weather API.
- Gemini LLM.
- LangGraph orchestration.

### Research Agent Capabilities

- Flight-related research.
- Aircraft state information retrieval.
- Airport information lookup.
- Weather information retrieval.
- External data integration.
- Research result synthesis.
- Partial-success handling when external data is incomplete.

The Research Agent uses configurable data providers and integrates research findings into the airport operational workflow.

## 2. Operational Rule Engine

A rule-based validation engine was extended to evaluate operational conditions independently of AI-generated recommendations.

### Implemented Rules

| Rule ID | Rule Name | Purpose |
|---|---|---|
| RULE-001 | Flight Delay Risk | Identifies operational risks associated with flight delays. |
| RULE-002 | Heavy Rainfall Risk | Identifies heavy rainfall-related operational risks. |
| RULE-003 | Runway Availability Risk | Evaluates runway availability information. |
| RULE-004 | Gate Double-Booking Detection | Detects overlapping gate assignments. |
| RULE-007 | Crew/Staff Availability Validation | Checks staff availability and shift coverage. |
| RULE-008 | Operational Permission Validation | Validates application-level permission requests. |
| RULE-009 | Grant/Hold/Delay Decision Support | Combines rule evaluation results into an advisory decision. |

### Deferred Rules

| Rule ID | Reason |
|---|---|
| RULE-005 | Requires actual runway slot assignment data. |
| RULE-006 | Requires authoritative aircraft separation parameters. |

These rules are deferred until the required operational data and authoritative parameters are available.

## 3. Decision Support Engine

RULE-009 combines the results of the required operational rules.

It produces one of three decisions:

- **GRANT:** All required validations have been evaluated successfully without triggering operational risk conditions.
- **HOLD:** A non-delay operational risk is detected, or required information is missing or not evaluated.
- **DELAY:** A delay-related operational risk is detected.

The decision-support engine is advisory only.

Missing or unavailable information is not automatically treated as a successful validation.

## 4. AI Action Proposal Generator

An AI-powered Action Proposal Generator was implemented using Gemini structured output.

Capabilities:

- Generates operational action proposals from workflow results.
- Uses research findings and rule evaluation results.
- Identifies missing or incomplete operational evidence.
- Generates supported action recommendations.
- Integrates with the Safety Validator.
- Stores generated proposals in SQLite.

### Supported Action Types

- `request_gate_reallocation`
- `request_staff_reallocation`
- `notify_operations_team`
- `recommend_flight_review`

## 5. Safety Validator

The Safety Validator checks AI-generated action proposals before they enter the approval workflow.

Validation includes:

- Supported action type verification.
- Description validation.
- Target flight validation.
- Required payload validation.
- Unexpected payload detection.
- Empty and null value checks.
- Staff quantity validation.
- Risk-level validation.

Only validated proposals are eligible for the human review workflow.

## 6. Human Approval Workflow

A human approval mechanism was integrated to ensure that operational action proposals are reviewed by authorized application users.

### Workflow

1. AI workflow produces operational findings.
2. Action Proposal Generator generates recommendations.
3. Safety Validator validates the proposals.
4. Validated proposals are stored in SQLite.
5. Administrator reviews the proposals.
6. Administrator approves or rejects the proposal.
7. Review information is recorded in the database.
8. Audit events are generated.

### Approval Status

- Pending
- Approved
- Rejected

Approval does not automatically execute the proposed operational action.

## 7. Audit Logging

Audit logging was extended to record important events associated with action proposal generation and review.

Examples:

- `AI_ACTION_PROPOSED`
- `AI_ACTION_APPROVED`
- `AI_ACTION_REJECTED`

This provides traceability for the application-level approval process.

## 8. AOCE Decision Agent

The AI Decisions page includes an explicit **Analyze operations** action. It reads
the selected airport's existing airport-board snapshot, weather-tool response
(using its existing cache where available),
and application-local SQLite flight/dependency records. The board's existing
cache and Cirium quota controls remain in effect. The analysis does not query
OpenSky.

Deterministic findings are versioned and include evidence IDs, source/provider,
retrieval and event timestamps, cache/freshness indicators, and missing-data
limitations. The current rules cover reported delay escalation, potential
same-gate timing overlaps, arrival/departure volume indicators, weather screening,
and local SQLite risk/dependency records. Gate overlaps are never labeled
confirmed using flight-board assignments alone; flight counts do not prove
runway/taxiway congestion; local records are not presented as live provider data;
and static runway records do not establish runway availability.

Gemini uses the existing client and structured Pydantic output. To avoid sending
live or mixed-source operational evidence to the model, it is invoked only when
all recommendation evidence is fresh synthetic Cirium data. If unavailable,
invalid, over the configured input bound, or not permitted for the evidence
mode, the system retains deterministic recommendations and labels the degraded
mode. Confidence is qualitative, not a calibrated probability.

Decision analyses are stored in the existing `workflows` table. Each
recommendation links to the existing `action_proposals` workflow and uses its
pending/approved/rejected review status, Safety Validator, administrator review,
and audit log. Approval records a reviewer, comment, timestamp, and version; it
does not execute an airport operation. Repeated analysis of the same user's
unchanged snapshot is idempotent.

The Decision Management Queue groups equivalent findings for presentation
without changing their reports, proposal IDs, approval records, or audit trail.
Active cases and resolved/revalidation history are paginated separately; prior
analysis runs remain in a collapsed history section. Proposal freshness is
derived from the existing evidence timestamps and `AOCE_DECISION_STALE_MINUTES`
policy. Stale pending proposals remain pending in storage but are shown as
needing revalidation, not as approved, rejected, or resolved. This queue requires
no schema migration.

Authenticated API endpoints:

- `POST /api/decisions/analyze`
- `GET /api/decisions/queue`
- `GET /api/decisions`
- `GET /api/decisions/overview`
- `GET /api/decisions/runs`
- `GET /api/decisions/{analysis_id}`
- `GET /api/decisions/{analysis_id}/audit`
- Existing `GET /actions/proposals` and `PATCH /actions/proposals/{action_id}/review`

Default screening thresholds are intentionally advisory, not certified operating
limits: 30 minutes for reported delay, 4 flights per 30-minute arrival/departure
window, a 45-minute gate-event window, 5 minutes for board evidence freshness,
and 60 minutes for weather observation freshness. Weather screening defaults
are wind gusts at least 50 km/h, visibility at most 1,000 m, or precipitation at
least 5 mm. The local database risk-score threshold defaults to 50. Thresholds
and processing bounds can be configured with the `AOCE_DECISION_*` environment
variables defined by `backend/app/agents/decision_agent.py`.

The Agent Monitoring page shows saved run summaries. It does not expose prompts
or secrets. The system remains advisory and never issues clearances, changes
airport resources, or executes real-world operations.

### Persistent Cirium Board Snapshots

The authenticated airport-board endpoint and Decision Agent share a validated
SQLite snapshot stored in `cirium_airport_snapshots` in the existing application
database. Successful snapshots require both arrival and departure provider
responses and preserve directional flight rows, gate/terminal data, source
metadata, provider retrieval time, and local cache time. The table is created
additively at application startup. Version 1 snapshots are strictly revalidated
and normalized when read; version 2 writes use canonical serialized rows.

The existing `CIRIUM_REQUEST_BUDGET` and persistent `flight_status` quota ledger
remain authoritative; the snapshot feature never resets or replenishes them.
When the configured budget is exhausted, no provider request is made. A stored
snapshot outside `CIRIUM_CACHE_TTL_SECONDS` is returned as `STALE_CACHED`, with
its actual provider/cache timestamps and age; Decision Agent evidence from it is
retrospective and cannot create current recommendations. If no successful
snapshot exists, the board returns `UNAVAILABLE` with no flight rows. The
frontend pauses automatic polling on terminal quota exhaustion; manual refresh
uses `POST /api/airport-board/{airport}/refresh` and cannot bypass the ledger,
cooldown, or in-flight request guard. Initial page loads read the persisted
snapshot first; automatic refresh requests use the backend TTL and do not force
a provider call. Snapshot-only Analysis, Resource, and Decision reads never
initiate provider requests. Invalid snapshots are never used as evidence; an
explicit forced live refresh may replace one only after quota, cooldown,
provider-configuration, full response-validation, and atomic-storage checks
succeed. Failed recovery leaves the stored record untouched, and storage
failures remain fail-closed. Concurrent refresh requests for an airport share
one attempt.
Responses distinguish `LIVE`, `FRESH_CACHED`, `STALE_CACHED`, `PARTIAL`, and
`UNAVAILABLE`; provider report counts are separate from SQLite monitored-flight
counts.

Airport timezones are resolved from the local airport registry coordinates by
the pinned `timezonefinder` package and validated with `zoneinfo.ZoneInfo`.
`tzdata` supplies IANA timezone data on Windows when the operating system
database is missing. Cirium date/hour path segments are built from the
airport-local clock converted to UTC; the existing endpoint path and
`numHours=6` parameter are retained.
Current-evidence recommendations use the configurable
`AOCE_DECISION_STALE_MINUTES` freshness threshold.

## 9. Frontend Integration

The React frontend was extended to support the new Milestone 2 capabilities.

New components include:

- Action Proposals page.
- Action Proposal API integration.
- AI recommendation integration.
- Updated AI Decisions interface.
- Updated operational workflow components.

The administrator can review action proposals through the frontend interface.

---

# 🧩 System Architecture

The application follows a modular architecture.

```text
             React Frontend
                   |
                   |
             FastAPI Backend
                   |
       +-----------+-----------+
       |           |           |
       |           |           |
   AI Agents   Rule Engine   API Services
       |           |           |
       |           |           |
  Planning     Operational   Flight Management
  Agent        Validation    Gate Management
       |           |         Staff Management
  Research        |
  Agent       RULE-009
       |       Decision
       |       Support
       |
  External APIs
       |
  +----+----------------+
  |                     |
OpenSky              Open-Meteo
Network                Weather
  |                     |
  +----------+----------+
             |
       AI Action Proposal
             |
       Safety Validator
             |
       Human Approval
             |
        Audit Logging
             |
           SQLite
```

---

# 🛠️ Technology Stack

### Backend

- Python
- FastAPI
- LangChain
- LangGraph
- Google Gemini
- Pydantic
- SQLite
- SQLAlchemy
- Python-JOSE
- Pytest

### Frontend

- React
- JavaScript
- Vite
- Tailwind CSS
- Axios
- React Router

### External Integrations

- OpenSky Network API
- Open-Meteo Weather API
- Google Gemini API

### Development Tools

- Visual Studio Code
- Git
- GitHub
- PowerShell
- Postman

---

# 📁 Project Structure

```text
Airport-Operations-Coordination-Engine/
│
├── README.md
├── .gitignore
│
├── backend/
│   ├── app/
│   │   ├── agents/
│   │   │   ├── action_generator.py
│   │   │   ├── action_prompts.py
│   │   │   ├── action_schemas.py
│   │   │   ├── safety_validator.py
│   │   │   ├── planning_agent.py
│   │   │   └── workflow.py
│   │   │
│   │   ├── api/
│   │   │   ├── action_approval.py
│   │   │   ├── research.py
│   │   │   ├── flights.py
│   │   │   ├── staff.py
│   │   │   └── workflow.py
│   │   │
│   │   ├── core/
│   │   ├── database/
│   │   ├── research_agent/
│   │   │   ├── providers/
│   │   │   └── tools/
│   │   │
│   │   ├── rule_engine/
│   │   │   ├── decision_support.py
│   │   │   ├── engine.py
│   │   │   ├── rules.py
│   │   │   └── schemas.py
│   │   │
│   │   ├── schemas/
│   │   ├── tools/
│   │   ├── config.py
│   │   └── main.py
│   │
│   ├── migrations/
│   ├── screenshots/
│   ├── requirements.txt
│   └── README.md
│
└── frontend/
    ├── public/
    ├── src/
    │   ├── assets/
    │   ├── components/
    │   ├── data/
    │   ├── pages/
    │   │   └── ActionProposals.jsx
    │   ├── services/
    │   │   └── actionProposalApi.js
    │   ├── App.jsx
    │   ├── App.css
    │   ├── api.js
    │   └── main.jsx
    │
    ├── package.json
    ├── package-lock.json
    └── README.md
```

---

# ⚙️ Installation and Setup

## Prerequisites

- Python 3.11 or compatible project-supported version.
- Node.js and npm.
- Git.
- Google Gemini API credentials.
- OpenSky credentials for live flight research.

## 1. Clone the Repository

```bash
git clone https://github.com/ansh-ika12/Airport-Operations-Coordination-Engine.git
```

```bash
cd Airport-Operations-Coordination-Engine
```

## 2. Backend Setup

Navigate to the backend:

```bash
cd backend
```

Create a virtual environment:

```bash
python -m venv venv
```

Activate it on Windows:

```powershell
venv\Scripts\Activate.ps1
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Configure the required environment variables using the project's configuration settings.

Do not commit API keys, credentials, JWT secrets, or `.env` files.

Initialize the database using the project's database initialization process.

Start the backend:

```bash
uvicorn app.main:app --reload
```

Backend API documentation:

```text
http://127.0.0.1:8000/docs
```

## 3. Frontend Setup

Open another terminal:

```bash
cd frontend
```

Install dependencies:

```bash
npm install
```

Start the frontend:

```bash
npm run dev
```

Open the local Vite development URL displayed in the terminal.

## 4. Train and Evaluate the Delay Model

Run these commands from the repository root, in order:

```powershell
python 01_download_data.py
python 02_build_dataset.py
python 04_check_dataset.py
python 03_train.py
python run_o3_o5.py
python -m pytest tests -v
```

Training generates `models\clf.joblib`, `models\reg.joblib`,
`models\calibrator.joblib`, `models\meta.joblib`, and
`data\test_predictions.parquet`. `run_o3_o5.py` evaluates the baseline and
produces comparison and cutoff tables. Generated data and model files are
excluded from Git.

---

# 🧪 Testing and Validation

Testing has been performed across multiple application modules.

### Milestone 1 Testing

- Flight management tests.
- Flight risk assessment tests.
- Flight dependency tests.
- Planning agent tests.
- Weather integration tests.
- Gate management tests.
- Staff management tests.
- Authentication and permission tests.
- Workflow integration tests.

### Milestone 2 Testing

- Research Agent workflow tests.
- Operational Rule Engine tests.
- Gate conflict detection tests.
- Staff availability validation tests.
- Permission validation tests.
- Runway availability tests.
- RULE-009 decision-support tests.
- AI Action Generator tests.
- Safety Validator tests.
- Audit logging tests.
- Human approval workflow tests.

The project regression suite was reported to pass after correcting the runway rule test parametrization.

---

# 🔐 Safety and Operational Limitations

This system is designed as an AI-assisted operational coordination and decision-support platform.

Important limitations:

1. AI recommendations are advisory.
2. Human review is required for application-level action approval.
3. Application-level approval does not represent official ATC or airport clearance.
4. Approval does not automatically execute operational changes.
5. OpenSky state vectors do not provide complete commercial flight scheduling or operational clearance information.
6. Open-Meteo forecasts are not certified aviation METAR observations.
7. Runway availability depends on the freshness and reliability of available status reports.
8. Missing operational information must not be interpreted as confirmed availability.
9. Deferred rules require additional authoritative operational data.

The system does not replace certified aviation systems, air traffic controllers, airport authorities, or established operational procedures.

---

# 🔮 Future Enhancements

Potential future development areas include:

- Integration with authoritative aviation data providers.
- Advanced flight scheduling optimization.
- Improved runway and aircraft separation validation.
- More comprehensive airport resource coordination.
- Enhanced real-time operational monitoring.
- Advanced multi-agent collaboration.
- Improved operational analytics and reporting.
- Expanded action proposal capabilities.
- Further testing with validated operational datasets.

---

# 📈 Development Progress

| Capability | Milestone 1 | Milestone 2 |
|---|:---:|:---:|
| AI Planning Agent | ✅ | Enhanced |
| Flight Management | ✅ | Enhanced |
| Flight Risk Assessment | ✅ | Enhanced |
| Weather Monitoring | ✅ | Integrated into research |
| Gate Management | ✅ | Validated |
| Staff Management | ✅ | Availability validation |
| Research Agent | — | ✅ |
| OpenSky Integration | — | ✅ |
| Open-Meteo Integration | — | ✅ |
| Operational Rule Engine | Foundation | Extended |
| Decision Support RULE-009 | — | ✅ |
| AI Action Proposal Generator | — | ✅ |
| Safety Validator | — | ✅ |
| Human Approval Workflow | — | ✅ |
| Audit Logging | Foundation | Extended |
| React Action Proposals UI | — | ✅ |

---

# 👨‍💻 Project Information

**Project:** Airport Operations Coordination Engine  
**Architecture:** AI Agent Coordination & Decision Engine  
**Backend:** Python, FastAPI  
**Frontend:** React, Vite  
**Database:** SQLite  
**AI Integration:** LangChain, LangGraph, Google Gemini  
**External Data:** OpenSky Network, Open-Meteo  

**Repository:**  
https://github.com/ansh-ika12/Airport-Operations-Coordination-Engine

---

*Built incrementally through Milestone 1 – Agent Foundation and Milestone 2 – Tool Integration & Action Execution.*
