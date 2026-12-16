# CrashLens (Team Nexus) — AI Incident Commander

**Problem Statement 5:** *"An AI that finds out why a system crashed"*

CrashLens is a zero-mock, deterministic-first Root Cause Analysis (RCA) and human-gated remediation platform running a live 5-microservice sandbox, Drain3 log mining, reverse-BFS blast radius attribution, PDF/diagram ingestion, and a Next.js 14 SRE Command Center.

---

## 2-Command Local Startup

### 1. Start the 5-Service Sandbox, Traffic Generator & FastAPI RCA Backend (`:8000`)
```bash
pip install -r requirements.txt
python docs-and-runbooks/generate_assets.py
python start_all.py
```

### 2. Start the Next.js 14 SRE Command Center (`:3000`)
```bash
cd frontend
npm install
npm run dev
```
Open **http://localhost:3000** in your browser.

---

## System Architecture

Directed edges follow **`A -> B` means `A` calls `B`** (`docs-and-runbooks/graph.json`):

```text
+------------------+       +---------------+       +---------------------+
| Traffic Generator| ----> | gateway :5001 | ----> | auth :5002          |
| /checkout 500ms  |       | /checkout     |       | POST /verify        |
| /account  1500ms |       | /account      |       | latency/401 faults  |
| /catalog  2000ms |       | /catalog      |       +---------------------+
+------------------+       +-------+-------+
                                   |
                                   v
                           +---------------+       +---------------------+
                           | order :5003   | ----> | inventory :5004     | ----> [ SQLite DB ]
                           | POST /create  |       | Semaphore(5) pool   |       logs/inventory.db
                           | kill (503)    |       +---------------------+
                           +-------+-------+
                                   |
                                   v
                           +---------------+
                           | payment :5005 |
                           | POST /charge  |
                           | config v1/v2  |
                           +---------------+

        logs/*.jsonl (200ms tail + Drain3) ---> FastAPI Backend (:8000) ---> Next.js UI (:3000)
```

---

## Core Engineering Design

### 1. First != Loudest (Deterministic Callee-First RCA)
- During a downstream failure (such as Inventory DB pool exhaustion), edge services like `gateway` log aggressive retries (`50–100+ ERROR` lines), whereas `inventory` emits rate-limited `CRITICAL` logs (`~3–5` lines) starting at `T0`.
- **Step 1 (Debounced Onset):** Computes earliest anomaly timestamp `onset(S) = min(error_onset(S), latency_onset(S))` over the active incident window while ignoring 1-off noise against healthy baselines (abstaining as `inconclusive` when healthy).
- **Step 2 (Callee-First Pruning):** Any service `S` with an outgoing dependency `S -> C` where `onset(C) <= onset(S) + 1.0s` is ruled out as a downstream cascade symptom (`gateway` and `order` are explicitly moved to `ruled_out`).
- **Step 3 (Weighted Scoring):** Surviving candidates are ranked by onset earliness (`50%`), PDF runbook signature match (`30%`), and template rarity `1 / log_count` (`20%`).
- **Step 4 (Reverse-BFS Blast Radius):** Traverses `callee -> caller` edges from the root cause to isolate exact impacted services and user routes (`/checkout` vs `/account` vs `/catalog`).

### 2. Hard Human-in-the-Loop Safety Gate
- **Zero Auto-Execution:** RCA produces a dry-run `RemediationPlan` with SHA-256 `plan_hash` and stops.
- **Allowlist Only:** Only `restore_pool`, `rollback_config`, `clear_auth_fault`, and `restart_order` are permitted — no shell execution.
- **Strict Gate:**
  - `GET /api/remediation/{plan_id}/preview` must be viewed first.
  - `POST /api/remediation/{plan_id}/approve` enforces `approval_token == "NEXUS-APPROVE"`, `preview_ack == true` (`403 Forbidden` otherwise), and matching `plan_hash` (`409 Conflict` on drift/replay).
  - **Dual Recovery Verification:** Polls all 5 `/health` endpoints plus `POST :5001/checkout` until **3 consecutive `200 OK`** passes, recording MTTR and appending every step to `logs/audit.log`.

---

## 5-Minute Judge Demo Script

1. **Healthy Baseline & Live Telemetry (0:00 – 0:45)**
   - Point to `LIVE STREAM` SSE badge and 5 green service health tiles.
   - Click **Run Diagnosis** on a healthy system -> show **System Healthy / Inconclusive** (zero false-positive hallucinations).
2. **Scenario 1: Inventory DB Pool Exhaustion — *First != Loudest* (0:45 – 2:00)**
   - Select **1. Inventory DB Pool Exhaustion** -> click **Inject Fault**.
   - Open **Traffic & Chaos Lab** -> click **Run All 3 Probes**: `/checkout` shows `502 FAIL`, while `/catalog` stays `200 OK`.
   - Return to **Command Center** -> click **Run Diagnosis**. Highlight `inventory` pulsing red at `T0` (`3–5` logs) while `gateway` (`50+` logs) is ruled out in **Ruled Out Hypotheses**.
3. **Scenario 4: Hard Safety Gate Proof — *403 Forbidden* (2:00 – 2:45)**
   - Switch role to **Observer (Read-Only)** or click **Test Unauthorized Execute (403)** -> prove backend rejects execution (`403`), keeps system unchanged, and records `remediation_denied` in `audit.log`.
   - Switch to **On-Call SRE (Approver)** -> **Preview Fix & Diff** -> tick consent box -> **Approve & Execute** -> watch **3/3 Consecutive Passes** restore `/checkout` to `200 OK`.
4. **Scenario 2 & 3: Config Rollback & Auth Blast Radius (2:45 – 4:15)**
   - Inject **2. Payment Bad Config Rollout** -> **Run Diagnosis** -> preview diff (`PAYMENT_TIMEOUT_MS: 0 -> 2000`, `v2 -> v1`) -> **Approve & Execute**.
   - Inject **3. Auth Latency Cascade** -> show `/checkout` and `/account` impacted while `/catalog` remains `200 OK` -> diagnose `auth` -> approve recovery.
5. **Vault, Audit Trail & Post-Mortem Export (4:15 – 5:00)**
   - Open **Topology & Runbooks** to show diagram ingestion (`Confirm & Lock Topology`) and indexed 1-page PDF runbooks.
   - Open **Audit & Scorecard** -> verify **0 Unapproved** Safety Shield and click **Export Markdown Report**.

---

## Cloud Deployment (Render / Railway + Vercel)

1. **Backend + 5-Service Sandbox (Render / Railway):**
   - Deploy repo root via [Dockerfile](Dockerfile) or [render.yaml](render.yaml).
   - Single container launches all 5 internal sandbox services (`:5001–:5005`), traffic generator, and FastAPI backend bound to `0.0.0.0:$PORT`.
   - Optional env vars: `GEMINI_API_KEY` or `OPENAI_API_KEY` for Vision LLM diagram extraction & LLM RCA wording.
2. **Frontend (Vercel):**
   - Set Root Directory to `frontend`.
   - Configure `NEXT_PUBLIC_API_URL` (see `frontend/.env.example`) to your Render/Railway backend URL.

---

## Automated Verification & Stress Test

```bash
python -m pytest -v
python tests/stress_test.py
```
