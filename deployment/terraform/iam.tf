# Least-privilege runtime service accounts & GitHub Actions Workload Identity Federation

resource "google_service_account" "agent_runtime" {
  project      = var.project_id
  account_id   = "${local.name_prefix}-agent"
  display_name = "DeliveryPulse ADK Agent Runtime (${var.environment})"
  depends_on   = [google_project_service.enabled_apis]
}

resource "google_service_account" "mcp_runtime" {
  project      = var.project_id
  account_id   = "${local.name_prefix}-mcp"
  display_name = "DeliveryPulse Synthetic PSA MCP Runtime (${var.environment})"
  depends_on   = [google_project_service.enabled_apis]
}

resource "google_service_account" "ci_deployer" {
  project      = var.project_id
  account_id   = "${local.name_prefix}-ci"
  display_name = "DeliveryPulse GitHub Actions CI/CD Deployer (${var.environment})"
  depends_on   = [google_project_service.enabled_apis]
}

locals {
  agent_runtime_roles = [
    "roles/aiplatform.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/dlp.user",
    "roles/cloudsql.client",
  ]

  ci_deployer_roles = [
    "roles/artifactregistry.writer",
    "roles/run.developer",
    "roles/iam.serviceAccountUser",
    "roles/aiplatform.user",
  ]
}

resource "google_project_iam_member" "agent_runtime_bindings" {
  for_each = toset(local.agent_runtime_roles)
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_project_iam_member" "ci_deployer_bindings" {
  for_each = toset(local.ci_deployer_roles)
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.ci_deployer.email}"
}

# Keyless GitHub Actions authentication via Workload Identity Federation
resource "google_iam_workload_identity_pool" "github" {
  project                   = var.project_id
  workload_identity_pool_id = "${local.name_prefix}-gh-pool"
  display_name              = "GitHub Actions Pool (${var.environment})"
  depends_on                = [google_project_service.enabled_apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  project                            = var.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  display_name                       = "GitHub OIDC Provider"

  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }

  attribute_condition = "assertion.repository == '${var.github_repository}'"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "ci_wif_user" {
  service_account_id = google_service_account.ci_deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repository}"
}
