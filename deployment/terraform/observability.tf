# Cloud Logging log-based metrics and Cloud Monitoring alert policy for AgentOps telemetry

resource "google_logging_metric" "tool_error_rate" {
  project     = var.project_id
  name        = "${replace(local.name_prefix, "-", "_")}_tool_errors"
  description = "Count of DeliveryPulse tool outcome errors captured by IntentOutcomeAuditPlugin."
  filter      = <<-EOT
    resource.type="cloud_run_revision"
    resource.labels.service_name="${google_cloud_run_v2_service.delivery_pulse_agent.name}"
    jsonPayload.event="tool_outcome"
    jsonPayload.status="error"
  EOT

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

resource "google_logging_metric" "hitl_gate_pauses" {
  project     = var.project_id
  name        = "${replace(local.name_prefix, "-", "_")}_hitl_pauses"
  description = "Count of high-stakes actions paused by the Human-in-the-Loop confirmation gate."
  filter      = <<-EOT
    resource.type="cloud_run_revision"
    resource.labels.service_name="${google_cloud_run_v2_service.delivery_pulse_agent.name}"
    jsonPayload.event="hitl_confirmation_requested"
  EOT

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

resource "google_monitoring_alert_policy" "high_tool_error_rate" {
  project      = var.project_id
  display_name = "DeliveryPulse (${var.environment}) — Elevated Agent Tool Error Rate"
  combiner     = "OR"

  conditions {
    display_name = "Tool error count > 5 in 5 minutes"
    condition_threshold {
      filter          = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.tool_error_rate.name}\" AND resource.type=\"cloud_run_revision\""
      comparison      = "COMPARISON_GT"
      threshold_value = 5
      duration        = "300s"

      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }

  documentation {
    content   = "Inspect Cloud Trace spans and IntentOutcomeAuditPlugin structured JSON logs for recurring tool recovery errors."
    mime_type = "text/markdown"
  }
}
