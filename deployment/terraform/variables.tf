variable "project_id" {
  description = "Target Google Cloud project ID for deploying DeliveryPulse."
  type        = string
}

variable "region" {
  description = "Primary Google Cloud region (e.g., us-central1)."
  type        = string
  default     = "us-central1"
}

variable "environment" {
  description = "Deployment environment tier (dev, staging, prod)."
  type        = string
  default     = "dev"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be one of dev, staging, or prod."
  }
}

variable "agent_image" {
  description = "Container image URI for the DeliveryPulse ADK + A2A service."
  type        = string
}

variable "mcp_image" {
  description = "Container image URI for the Synthetic PSA MCP server."
  type        = string
}

variable "min_instances" {
  description = "Minimum Cloud Run instances for the DeliveryPulse service."
  type        = number
  default     = 0
}

variable "max_instances" {
  description = "Maximum Cloud Run instances for autoscaling."
  type        = number
  default     = 5
}

variable "enable_cloud_dlp" {
  description = "Enable Google Cloud Sensitive Data Protection (Cloud DLP) PII scrubbing."
  type        = bool
  default     = true
}

variable "enable_model_armor" {
  description = "Enable Google Cloud Model Armor prompt/response screening."
  type        = bool
  default     = false
}

variable "model_armor_template_id" {
  description = "Optional Model Armor template resource ID."
  type        = string
  default     = ""
}

variable "github_repository" {
  description = "GitHub repository in 'owner/repo' format for Workload Identity Federation."
  type        = string
  default     = "your-org/delivery-pulse-agent"
}
