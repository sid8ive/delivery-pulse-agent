output "agent_service_url" {
  description = "HTTPS endpoint for the deployed DeliveryPulse ADK + A2A Cloud Run service."
  value       = google_cloud_run_v2_service.delivery_pulse_agent.uri
}

output "a2a_agent_card_url" {
  description = "Well-known A2A Agent Card discovery URL."
  value       = "${google_cloud_run_v2_service.delivery_pulse_agent.uri}/.well-known/agent-card.json"
}

output "psa_mcp_server_url" {
  description = "Internal Cloud Run endpoint for the Synthetic PSA MCP server."
  value       = "${google_cloud_run_v2_service.psa_mcp_server.uri}/mcp"
}

output "artifact_registry_repository" {
  description = "Docker Artifact Registry URI."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.containers.repository_id}"
}

output "workload_identity_provider" {
  description = "Workload Identity Provider resource name for GitHub Actions."
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "ci_deployer_service_account" {
  description = "Service account email impersonated by GitHub Actions."
  value       = google_service_account.ci_deployer.email
}
