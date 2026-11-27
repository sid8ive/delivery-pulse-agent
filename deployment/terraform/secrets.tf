# Google Cloud Secret Manager containers (secret versions populated out-of-band, never in Terraform state)

resource "google_secret_manager_secret" "escalation_webhook" {
  project   = var.project_id
  secret_id = "${local.name_prefix}-escalation-webhook"
  labels    = local.common_labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret" "mcp_auth_token" {
  project   = var.project_id
  secret_id = "${local.name_prefix}-mcp-token"
  labels    = local.common_labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret" "session_db_url" {
  project   = var.project_id
  secret_id = "${local.name_prefix}-session-db-url"
  labels    = local.common_labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret_iam_member" "agent_escalation_secret_access" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.escalation_webhook.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "agent_mcp_secret_access" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.mcp_auth_token.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "agent_session_db_secret_access" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.session_db_url.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_runtime.email}"
}
