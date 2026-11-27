# Persistent PostgreSQL (Cloud SQL) for ADK DatabaseSessionService + GCS bucket for eval artifacts

resource "google_sql_database_instance" "sessions" {
  project             = var.project_id
  name                = "${local.name_prefix}-sessions-pg"
  database_version    = "POSTGRES_16"
  region              = var.region
  deletion_protection = var.environment == "prod"

  settings {
    tier              = var.environment == "prod" ? "db-custom-2-7680" : "db-f1-micro"
    availability_type = var.environment == "prod" ? "REGIONAL" : "ZONAL"

    backup_configuration {
      enabled = true
    }

    ip_configuration {
      ipv4_enabled = true
      ssl_mode     = "ENCRYPTED_ONLY"
    }

    user_labels = local.common_labels
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_sql_database" "adk_sessions" {
  project  = var.project_id
  name     = "delivery_pulse_sessions"
  instance = google_sql_database_instance.sessions.name
}

resource "google_storage_bucket" "eval_artifacts" {
  project                     = var.project_id
  name                        = "${var.project_id}-${local.name_prefix}-evals"
  location                    = var.region
  uniform_bucket_level_access = true
  force_destroy               = var.environment != "prod"
  labels                      = local.common_labels

  versioning {
    enabled = true
  }

  depends_on = [google_project_service.enabled_apis]
}
