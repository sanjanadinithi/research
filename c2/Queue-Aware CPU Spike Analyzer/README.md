# Queue-Aware CPU Spike Analyzer

A comprehensive research framework and real-time visualization dashboard for analyzing CPU spikes with queue-awareness (Queueing Theory, $\lambda - \mu$ dynamics, and Queue Pressure Index - QPI). This project combines an asynchronous Python-based research backend for cloud telemetry collection with a modern React frontend for real-time failure visualization.

---

## 📁 Repository Structure

* **`research_framework/`**: Python asynchronous engine for sidecar polling, dynamic Azure service discovery, queue telemetry calculation, and ML dataset generation (`final_research_dataset.csv`). Also serves the REST API **and** the web console.
* **`frontend/`**: Zero-build static web console (HTML/CSS/JS in `frontend/dist/`, served by the backend on the same origin) with live dashboard, service onboarding, configuration viewer, dataset preview, experiments, benchmarks, and settings.
* **`sidecar/`**: Queue-aware sidecar proxy exposing `/metrics`, `/health`, `/ping`, `/spike` for any microservice.

---

## 🌿 Git & Branching Strategy

This project strictly adheres to **GitHub Flow** to guarantee that the `main` branch remains stable, tested, and always in a deployable state.

### 1. Main Branch Policy
* The `main` branch represents production-ready, stable code.
* **Direct pushes to `main` are strictly prohibited.** All code changes must enter `main` exclusively through vetted Pull Requests (PRs).

### 2. Branch Naming Conventions
All development work takes place on dedicated topic branches cut from `main`. Use structured prefixes according to change category:

| Prefix | Usage | Example Branch Name |
| :--- | :--- | :--- |
| `feature/` | New functionality or research features | `feature/queue-pressure-index` |
| `bugfix/` | Resolving bugs or telemetry issues | `bugfix/service-discovery-names` |
| `docs/` | Documentation, README, or schema updates | `docs/git-branching-strategy` |
| `refactor/` | Code structure improvements without functional change | `refactor/metrics-collector-loop` |
| `research/` | Machine learning model development & data scripts | `research/xgboost-failure-predictor` |

---

## 📝 Commit Granularity & Guidelines

To maintain clean, reviewable history, commits must be **atomic** (one logical change per commit) and follow the **Conventional Commits** standard:

### Commit Format
```text
<type>(<scope>): <short descriptive summary in imperative mood>

[optional body explaining motivation and technical context]
```

### Commit Types
* `feat`: A new feature added to backend or frontend.
* `fix`: A bug fix or patch.
* `docs`: Documentation changes only.
* `refactor`: Code refactoring without changing functionality.
* `test`: Adding or modifying test suites.
* `chore`: Build configuration, dependencies, or tool settings.

### Examples
* `feat(telemetry): implement Queue Pressure Index (QPI) math`
* `fix(discovery): populate running_service_names in discovery task`
* `docs(readme): add dated version log and PR guidelines`

---

## 🔀 Pull Request (PR) & Merge Procedures

1. **Create Topic Branch**: Cut a branch from updated `main` (`git checkout -b feature/my-feature`).
2. **Commit Granularly**: Make small, self-contained commits with clear commit messages.
3. **Open Pull Request**: Open a PR targeting `main`. Direct pushes to `main` are blocked.
4. **Required PR Description Template**:
   All PRs must include a structured description covering:
   * **Summary**: What this change accomplishes.
   * **Motivation / Problem**: Why this change is necessary.
   * **Key Changes**: Bulleted technical details.
   * **Verification**: Evidence of testing (e.g. log output, screenshots, test execution).
5. **Review & Merge**: Review the PR, squash & merge or merge commit into `main`, and delete the feature branch.

---

## 📜 Dated History & Merge Record Log

This section maintains an audit log of merged branches, dated feature changes, and critical fixes:

| Date of Merge | Feature / Change | Merged Branch | Brief Summary |
| :--- | :--- | :--- | :--- |
| **2026-08-13** | Service Discovery Fix | `bugfix/service-discovery-names` | Updated `discovery_task` to populate active service lists, enabling automatic 3-minute failure triggers. |
| **2026-08-13** | Local Sidecar Runner | `feature/local-microservices-runner` | Added `run_local_services.py` to enable offline 5-microservice research data generation on ports 5001–5005. |
| **2026-07-25** | 3-Minute Failure Topology | `feature/3min-spike-topology` | Configured `spike_trigger` to hold anomalies for 180s followed by 120s automatic recovery cycles. |
| **2026-07-25** | Queue-Aware Telemetry Vector | `feature/qpi-telemetry-vector` | Refactored failure detection to use Queueing Theory metrics ($\lambda - \mu$, QPI, CPU Velocity). |
| **2026-07-13** | Azure ACA Migration | `feature/azure-container-apps` | Migrated Go, Node, Python, Ruby, and PHP microservices with sidecars to Azure Container Apps. |

---

## 🚀 Quick Start Guide

### 1. Backend + Web Console (`research_framework/` + `frontend/`)
```powershell
# Navigate to framework
cd "research_framework"

# Create & activate virtual environment
python -m venv venv
.\venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt

# Run backend (serves API + web console)
python realtime_experiment.py
```
Open `http://localhost:8081` to use the web console (same origin, no CORS setup needed).

Or launch everything at once from the repo root:

```powershell
.\run_all.ps1   # starts backend and opens http://localhost:8081 in your browser
```

### 2. Vite dev server (optional, frontend-only workflow)
```powershell
cd "frontend"
npm install
npm run dev     # http://localhost:5173, /api proxied to http://localhost:8081
```

---

## ➕ Adding a Microservice (from the web UI)

1. Open the **Services** tab and paste the microservice **link** (sidecar base URL, e.g. `https://my-service.onrender.com`).
2. The name and platform are **auto-suggested**; a live **Check link** probe validates the URL and reports connectivity (`healthy` / `reachable` / `unreachable` / …) before anything is saved.
3. Click **Add microservice** → the service is validated server-side, probed, and written to `research_framework/services_config.json`.
4. You are redirected to the **Configuration** tab where the raw JSON is shown with your service **highlighted**.
5. The backend `discovery_task` re-reads that file **every ~10s**, so telemetry appears on the **Dashboard automatically — no restart** on either side.

### Service registry API

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/services` | List registered services |
| `POST` | `/api/services` | Register a service (`{name?, base_url, platform?, enabled?}`) — validates, probes, stamps `status`/`last_checked` |
| `POST` | `/api/services/check` | Validate + probe a link **without saving** (live form feedback) |
| `PUT` | `/api/services/{id}` | Update URL / platform / enabled flag (re-probes on URL change) |
| `DELETE` | `/api/services/{id}` | Remove a service (collection stops within ~10s) |
| `GET` | `/api/config` | Raw `services_config.json` + live discovery state (powers the Configuration tab) |
| `GET` | `/api/data` | Live telemetry snapshot (powers the Dashboard) |
| `POST` | `/api/experiments/workload` | Start `workload_generator.py` manually in the background |
| `POST` | `/api/experiments/workload/stop` | Stop the manual workload generator |
| `POST` | `/api/experiments/spike` | Trigger `spike_injector.py` manually in the background |
| `POST` | `/api/experiments/spike/stop` | Stop the manual spike injector |
| `GET` | `/api/experiments/status` | Running-experiment status (workload & spike) |

> **Note on Workload & Spike Generation**: Background traffic generation and CPU spike injection do not run automatically. You can test them manually on demand via the web console (**Experiments** tab) or CLI scripts (`workload_generator.py` and `spike_injector.py`).

### Data-quality notes (why the numbers can be trusted)
* **Request rates** (`incoming_rate` / `processing_rate`) are classified per
  counter (`incoming_counter_mode`: `cumulative` vs `windowed`) and cumulative
  rates are averaged over a 90s window — per-tick deltas degenerate when stat
  sweeps land in multi-second bursts.
* **Stale queues**: an agent reporting a bit-identical non-zero queue for 120s
  gets `queue_stale=1` (shown as a `stale` pill). Stale queues never train
  queue/QPI baselines, never freeze `Qref`, and never drive FAILED/DEGRADED
  verdicts — CPU and real platform signals stay fully active. The QPI formula
  itself is unchanged for research continuity.
