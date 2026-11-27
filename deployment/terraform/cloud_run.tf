# Cloud Run v2 services for the Synthetic PSA MCP Server and DeliveryPulse ADK/A2A Agent

resource "google_cloud_run_v2_service" "psa_mcp_server" {
  project  = var.project_id
  name     = "${local.name_prefix}-psa-mcp"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_INTERNAL_ONLY"
  labels   = local.common_labels

  template {
    service_account = google_service_account.mcp_runtime.email

    scaling {
      min_instance_count = 0
      max_instance_count = var.max_instances
    }

    containers {
      image = var.mcp_image
      args  = ["python", "-m", "mcp_server.psa_mcp_server", "--transport", "streamable-http", "--port", "8081"]

      ports {
        container_port = 8081
      }

      env {
        name  = "LOG_FORMAT"
        value = "json"
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
      }
    }
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_cloud_run_v2_service_iam_member" "agent_invokes_mcp" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.psa_mcp_server.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.agent_runtime.email}"
}

resource "google_cloud_run_v2_service" "delivery_pulse_agent" {
  project  = var.project_id
  name     = "${local.name_prefix}-agent"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"
  labels   = local.common_labels

  template {
    service_account = google_service_account.agent_runtime.email

    scaling {
      min_instance_count = var.min_instances
      max_instance_count = var.max_instances
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.sessions.connection_name]
      }
    }

    containers {
      image = var.agent_image

      ports {
        container_port = 8080
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      env {
        name  = "APP_ENV"
        value = var.environment == "prod" ? "production" : var.environment
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "TRUE"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.region
      }
      env {
        name  = "LOG_FORMAT"
        value = "json"
      }
      env {
        name  = "OTEL_EXPORTER"
        value = "cloud_trace"
      }
      env {
        name  = "PII_BACKEND"
        value = var.enable_cloud_dlp ? "cloud_dlp" : "local_regex"
      }
      env {
        name  = "SECRET_BACKEND"
        value = "gcp_secret_manager"
      }
      env {
        name  = "SESSION_BACKEND"
        value = "postgres"
      }
      env {
        name  = "ENABLE_MODEL_ARMOR"
        value = tostring(var.enable_model_armor)
      }
      env {
        name  = "MODEL_ARMOR_TEMPLATE_ID"
        value = var.model_armor_template_id
      }
      env {
        name  = "ENABLE_MCP_TOOLSET"
        value = "true"
      }
      env {
        name  = "PSA_MCP_SERVER_URL"
        value = "${google_cloud_run_v2_service.psa_mcp_server.uri}/mcp"
      }
      env {
        name = "SESSION_DB_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.session_db_url.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "PSA_MCP_AUTH_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.mcp_auth_token.secret_id
            version = "latest"
          }
        }
      }

      liveness_probe {
        http_get {
          path = "/healthz"
          port = 8080
        }
        initial_delay_seconds = 10
        period_seconds        = 30
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }
    }
  }

  depends_on = [
    google_project_service.enabled_apis,
    google_secret_manager_secret_iam_member.agent_session_db_secret_access,
    google_secret_manager_secret_iam_member.agent_mcp_secret_access,
  ]
}
