variable "project_id" {
  description = "The Scaleway project everything lives in: Gov-bot."
  type        = string
  default     = "b05dbfee-17f5-42b2-8b7f-f2980fae04ab"
}

variable "organization_id" {
  description = "The organization of the project, for the IAM application."
  type        = string
  default     = "6506bad4-9584-40b4-9088-8b18d6c8a3d7"
}

variable "region" {
  description = "One region for containers, jobs and buckets: the region of the Generative APIs."
  type        = string
  default     = "fr-par"
}

variable "image_tag" {
  description = "The image tag every container and job runs: the commit sha CI pushed."
  type        = string
}

variable "domain" {
  description = <<-EOT
    The public hostname of the website, such as gov-bot.org; empty until its DNS record points at
    the web container, because Scaleway attaches a domain only once that record resolves. In CI
    from the repository variable GOVBOT_DOMAIN.
  EOT
  type        = string
  default     = ""
}

variable "store_bucket" {
  description = "The private bucket the SQLite files sync through (bucket names are global)."
  type        = string
  default     = "govbot-store-b05dbfee"
}

variable "deploy_access_key" {
  description = "The access key tofu runs with (SCW_ACCESS_KEY); the store bucket's policy keeps it in."
  type        = string
}

variable "llm_base_url" {
  type    = string
  default = "https://api.scaleway.ai/v1"
}

variable "llm_model" {
  type    = string
  default = "mistral-medium-3.5-128b"
}

variable "llm_api_key" {
  description = "The Generative APIs key (GOVBOT_LLM_API_KEY); in CI from the secret GOVBOT_LLM_API_KEY."
  type        = string
  sensitive   = true
}

variable "trusted_proxies" {
  description = <<-EOT
    GOVBOT_TRUSTED_PROXIES for web. Every request reaches web through Scaleway's edge, which adds
    the client's address as the last X-Forwarded-For entry, and Scaleway documents no address
    range for the edge; so every peer counts as the proxy (docs/deploy.md, "Client address").
  EOT
  type        = string
  default     = "0.0.0.0/0,::/0"
}
