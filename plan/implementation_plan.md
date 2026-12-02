# Implementation & Deployment Plan: Antigravity Quota Portal on `genai-apps-25`

## 1. Objective & Background

This plan configures the **Antigravity Quota & Usage Management Portal** so that you can:
1. **Provision GCP infrastructure on `genai-apps-25` via Terraform/OpenTofu** without conflicting with the existing `(default)` Firestore database (`FIRESTORE_NATIVE`, `us-central1`) by using **Option 1: a dedicated named Firestore database (`antigravity-portal`)**.
2. **Run the portal locally with Application Default Credentials (ADC)** connected directly to live GCP Firestore, BigQuery, Cloud Monitoring, Cloud Logging, and Cloud Identity services (`USE_MOCK_SERVICES=false`).

---

## 2. Architecture Diagram

The diagram below illustrates both the **GCP Hub-and-Spoke infrastructure** on `genai-apps-25` and the **Local ADC runtime mode**, highlighting how the dedicated `antigravity-portal` Firestore database stays completely isolated from your existing `(default)` database.

```mermaid
flowchart TD
    subgraph Workload ["Monitored Workload Project(s) — e.g. genai-apps-25"]
        Dev["Developer IDE / Antigravity CLI"] --> BAIC["businessaicode.googleapis.com\n(Metadata Logging Enabled)"]
        BAIC -->|"MetadataLog events"| Sink["Cloud Logging Router Sink\n(antigravity-inference-log-sink-genai-apps-25)"]
        BAIC -->|"7-day WTU sliding quota"| CM["Cloud Monitoring\n(discoveryengine.googleapis.com)"]
    end

    subgraph LocalDev ["Local Workstation (ADC Mode)"]
        LocalApp["Local FastAPI + React SPA\n(localhost:8080, USE_MOCK_SERVICES=false)"]
        ADC["Application Default Credentials\n(User ADC w/ cloud-identity.groups scope\nor SA Impersonation)"]
        LocalApp --- ADC
    end

    subgraph GCPHost ["Host GCP Project: genai-apps-25"]
        subgraph ProdIngress ["Optional Production Ingress (enable_lb=true)"]
            Admin["Admin Browser"] <-->|"HTTPS (TLS 1.2+)"| LB["External HTTPS LB + IAP"]
            LB <-->|"Serverless NEG"| CloudRun["Cloud Run v2 (min=1, max=1)\nFastAPI + APScheduler + Evaluator"]
        end

        BQ[("BigQuery Dataset\n(antigravity_inference_logs)")]
        FS_NEW[("Firestore Native DB:\n'antigravity-portal' (NEW)")]
        FS_OLD[("Firestore Native DB:\n'(default)' (UNTOUCHED, us-central1)")]
        Audit["Cloud Logging\n(antigravity-quota-audit)"]
        AR["Artifact Registry\n(antigravity-portal)"]

        AR -.->|"Container Image"| CloudRun
    end

    subgraph Identity ["Cloud Identity (Dual-Group Access Control)"]
        CI["Cloud Identity Directory API"]
        G_EN["antigravity-enabled@\n(roles/businessaicode.user)"]
        G_DIS["antigravity-disabled@\n(Zero IAM Permissions)"]
        CI --> G_EN
        CI --> G_DIS
    end

    Sink -->|"Partitioned Export"| BQ

    LocalApp -->|"Query weekly tokens"| BQ
    LocalApp -->|"Fetch WTU usage & reset clock"| CM
    LocalApp <-->|"Read/Write quotas & config"| FS_NEW
    LocalApp -->|"Emit audit events"| Audit
    LocalApp -->|"Swap group memberships"| CI

    CloudRun -->|"Query weekly tokens"| BQ
    CloudRun -->|"Fetch WTU usage & reset clock"| CM
    CloudRun <-->|"Read/Write quotas & config"| FS_NEW
    CloudRun -->|"Emit audit events"| Audit
    CloudRun -->|"Swap group memberships"| CI

    G_EN -.->|"Authorizes Antigravity access"| Dev
```

---

## 3. How the Portal Works

### Telemetry & Cost Engine
1. **Inference Token Collection ([`app/bq/bq_client.py`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/app/bq/bq_client.py))**:
   * When **Metadata logging** is enabled under *Gemini Enterprise → Settings → AI developer tools*, `businessaicode.googleapis.com/metadata` emits `MetadataLog` events containing `apiRequest.totalTokenCount` (and optional granular prompt/candidate/cached/thought counts).
   * A Cloud Logging sink exports these events into the central BigQuery dataset (`antigravity_inference_logs`), partitioned by date.
2. **Spend & Credit Math ([`app/core/cost_model.py`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/app/core/cost_model.py))**:
   * Converts token counts into USD gross spend ($C_{\text{gross}}$) using [`config/model_pricing.json`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/config/model_pricing.json) (blended hinge-point rates when only `totalTokenCount` is present, or exact per-token-type + `>200K` context-tier rates when granular counts are populated).
   * **Remaining Credit**: $B_{\text{credit}} = \max(0, Q - C_{\text{gross}})$ (default $Q = \$10.00$).
   * **Hard Throttle Limit**: $Q + O$ (default overage buffer $O = \$2.00$, hard limit $\$12.00$).
3. **WTU-Locked 7-Day Sliding Window ([`app/bq/wtu_client.py`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/app/bq/wtu_client.py))**:
   * Queries Cloud Monitoring (`discoveryengine.googleapis.com/quota/ratev2/...`) for each monitored project's active 7-day WTU sliding window (`window_start_time + 7 days`).
   * Falls back to Monday `00:00:00` in `APP_TIMEZONE` (`America/Los_Angeles`) if no WTU window is active yet.

### Dual-Group Access State Machine
* **Zero Runtime Project IAM Admin Needed**: `roles/businessaicode.user` is bound once (by Terraform) to `group:antigravity-enabled@<domain>`. At runtime, the portal only swaps developers between two Cloud Identity groups:
  * `ACTIVE` → member of `antigravity-enabled@`
  * `AUTO_DISABLED` (triggered when $C_{\text{gross}} \ge Q + O$) → moved to `antigravity-disabled@`; automatically restored on the next 7-day WTU weekly reset (via dynamic APScheduler one-shot job) or immediately if an admin raises their quota/overage.
  * `MANUALLY_DISABLED` (admin lock) → moved to `antigravity-disabled@`; **remains locked across weekly resets** until manually unlocked.
  * `is_exempt = true` → bypasses spend limits while retaining full usage tracking.
* **Triggers**: Hourly background `APScheduler` job, exact one-shot WTU reset timers (`wtu_reset_<project_id>`), immediate per-user reconciliation on `PATCH /api/users/{email}`, and full-org on-demand **Publish & Sync** (`POST /api/evaluator/publish`).

---

## 4. Proposed Code & Terraform Changes (Option 1: Named Firestore DB)

All changes below preserve backward compatibility (defaulting `FIRESTORE_DATABASE` to `"(default)"` in Python when unset, while configuring Terraform to provision and inject `"antigravity-portal"`).

### Terraform Infrastructure
* **[MODIFY] [`terraform/variables.tf`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/terraform/variables.tf)**: Add `firestore_database_name` variable (type `string`, default `"antigravity-portal"`).
* **[MODIFY] [`terraform/firestore.tf`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/terraform/firestore.tf)**: Replace hardcoded `name = "(default)"` with `name = var.firestore_database_name`.
* **[MODIFY] [`terraform/cloud_run.tf`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/terraform/cloud_run.tf)**: Pass `FIRESTORE_DATABASE = google_firestore_database.database.name` in the Cloud Run container `env` block.
* **[MODIFY] [`terraform/terraform.tfvars.example`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/terraform/terraform.tfvars.example)**: Document `firestore_database_name = "antigravity-portal"`.

### Application & Config
* **[MODIFY] [`app/config.py`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/app/config.py)**: Add `FIRESTORE_DATABASE: str = "(default)"` to `Settings`.
* **[MODIFY] [`app/api/deps.py`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/app/api/deps.py)**: Pass `database=settings.FIRESTORE_DATABASE` to `FirestoreDatabase(...)` and log the database name on initialization.
* **[MODIFY] [`.env.example`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/.env.example)**: Add `export FIRESTORE_DATABASE="antigravity-portal"`.

### Tests
* **[MODIFY] [`tests/test_api.py`](file:///Users/yannipeng/git-projects/antigravity-quota-portal/tests/test_api.py)** (or a dedicated test): Verify `FIRESTORE_DATABASE` setting defaults to `"(default)"` and is forwarded to `FirestoreDatabase(project_id=..., database=...)` when `USE_MOCK_SERVICES=false`.

---

## 5. Step-by-Step GCP Provisioning Plan (`genai-apps-25`)

### Step 1: Manual Prerequisites
1. **Enable Metadata Logging** on `genai-apps-25`:
   * Open `https://console.cloud.google.com/gemini-enterprise/settings/ai-developer-tools?project=genai-apps-25` → **Compliance → Edit → Metadata logging: Enabled → Save**.
2. **Pre-Create Cloud Identity Groups** (in Google Admin Console or via `gcloud identity groups create`):
   * `antigravity-enabled@<your-domain>`
   * `antigravity-disabled@<your-domain>`
3. *(Only if deploying External LB + IAP)* Create an OAuth 2.0 Client ID & Secret under **APIs & Services → Credentials**. *(If you only want to run locally with ADC first, you can set `enable_lb = false` in `terraform.tfvars`.)*

### Step 2: Configure `terraform/terraform.tfvars`
```hcl
project_id              = "genai-apps-25"
monitored_project_ids   = ["genai-apps-25"]
region                  = "us-east5" # or "us-central1" to match your existing resources
firestore_database_name = "antigravity-portal"
bigquery_dataset_name   = "antigravity_inference_logs"
enabled_group_email     = "antigravity-enabled@<your-domain>"
disabled_group_email    = "antigravity-disabled@<your-domain>"
manage_group_manager_binding = true

# Set enable_lb = false if you only need backend infra for local ADC runs,
# or keep enable_lb = true and supply your IAP OAuth credentials.
enable_lb = false
```

### Step 3: Provision Infrastructure via OpenTofu / Terraform
```bash
cd terraform
tofu init

# 1. Provision Artifact Registry first (so the image can be pushed before Cloud Run deploys)
tofu apply -target=google_artifact_registry_repository.docker_repo

# 2. Build & push container image (from repo root)
cd ..
./scripts/build_and_push.sh genai-apps-25 us-east5 latest
# (or: ./scripts/deploy_cloudbuild.sh genai-apps-25 us-east5 latest)

# 3. Preview full plan — verify google_firestore_database.database creates "antigravity-portal"
#    and does NOT touch "(default)"
cd terraform
tofu plan

# 4. Apply full stack
tofu apply
```

---

## 6. Step-by-Step Local Run with Application Default Credentials (ADC)

### Step 1: Authenticate ADC
Choose one of the following (syntax validated against `gcloud help`):

* **Option A — Impersonate the Portal Service Account (Recommended once Terraform has created `portal_sa`):**
  ```bash
  gcloud auth application-default login \
    --impersonate-service-account="antigravity-quota-portal@genai-apps-25.iam.gserviceaccount.com" \
    --project="genai-apps-25"
  ```
  *(Requires `roles/iam.serviceAccountTokenCreator` on your user for that SA; automatically grants the exact production scopes and permissions.)*

* **Option B — Direct User ADC with Cloud Identity Scope:**
  ```bash
  gcloud auth application-default login \
    --scopes="https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/cloud-identity.groups"
  gcloud auth application-default set-quota-project genai-apps-25
  ```
  *(Ensure `GOOGLE_APPLICATION_CREDENTIALS` is unset in your shell so ADC uses your login credentials, and your user has Firestore/BQ/Monitoring/Logging permissions + Cloud Identity Group Manager on both groups.)*

### Step 2: Configure Local `.env`
Set the following in `.env` at the repository root:
```bash
PROJECT_ID="genai-apps-25"
WORKLOAD_PROJECT_ID="genai-apps-25"
WORKLOAD_PROJECT_IDS="genai-apps-25"
REGION="us-east5"
FIRESTORE_DATABASE="antigravity-portal"
BIGQUERY_DATASET="antigravity_inference_logs"
ENABLED_GROUP_EMAIL="antigravity-enabled@<your-domain>"
DISABLED_GROUP_EMAIL="antigravity-disabled@<your-domain>"
USE_MOCK_SERVICES="false"
```

### Step 3: Start the Portal Locally
```bash
uv sync --extra dev
uv run uvicorn app.main:app --host 127.0.0.1 --port 8080 --reload
```
Open **http://127.0.0.1:8080** in your browser.

---

## 7. Verification Plan

1. **Automated Tests**:
   ```bash
   uv run pytest -v tests/
   ```
2. **Terraform Validation & Plan Check**:
   ```bash
   cd terraform && tofu validate && tofu plan
   ```
   Confirm `google_firestore_database.database` creates `name = "antigravity-portal"` with zero changes to `(default)`.
3. **Local Live ADC Smoke Checks**:
   * `curl http://127.0.0.1:8080/api/health` → confirms `use_mock_services: false` and live connectivity.
   * `curl http://127.0.0.1:8080/api/evaluator/kpis` → confirms Firestore (`antigravity-portal`), BigQuery (`antigravity_inference_logs`), and Cloud Monitoring WTU telemetry respond cleanly.
   * Click **Publish & Sync** in the UI to verify Cloud Identity group reconciliation and Cloud Logging audit emission.

---

## 8. Decisions Needed Before Executing

Before I apply the Option 1 code/Terraform edits and help you run `tofu plan`, please confirm:
1. **Cloud Identity group emails** you want to use (e.g., `antigravity-enabled@yannipeng.altostrat.com` and `antigravity-disabled@yannipeng.altostrat.com`).
2. **Region**: keep the default `us-east5` or align with `us-central1` (where your existing `(default)` Firestore database lives)?
3. **Load Balancer / IAP**: set `enable_lb = false` for now (simplest if testing locally with ADC first) or `enable_lb = true` with IAP OAuth credentials?
