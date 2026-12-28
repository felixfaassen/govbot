variable "project_id" {
  description = "The Scaleway project everything lives in: Gov-bot."
  type        = string
  default     = "b05dbfee-17f5-42b2-8b7f-f2980fae04ab"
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

# Memory and vCPU come in fixed pairs: 1024 MB with 560 mvCPU, 2048 with 1120, 4096 with 2240.
variable "memory_mb" {
  description = "The container's memory in MB; scale up with cpu."
  type        = number
  default     = 1024
}

variable "cpu" {
  description = "The container's vCPU in mvCPU, the pair of memory_mb."
  type        = number
  default     = 560
}

variable "disk_gb" {
  description = <<-EOT
    The container's ephemeral disk in GB: the indexes plus one copy of the laws index while it
    downloads need about 1.6 GB with the council index. Scaleway ties the maximum to memory: at
    1 GB memory the disk may be at most 4292 MB, so 4 fits and 5 needs memory_mb 2048.
  EOT
  type        = number
  default     = 4
}

variable "domain" {
  description = <<-EOT
    The public hostname of the website, such as gov-bot.org; empty until its DNS record points at
    the container, because Scaleway attaches a domain only once that record resolves. In CI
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

# The deploy key has no IAM rights, so it cannot look up applications: both IDs come in as
# variables, in CI from the repository variables GOVBOT_DEPLOY_APPLICATION_ID and
# GOVBOT_STORE_APPLICATION_ID.
variable "deploy_application_id" {
  description = "The IAM application govbot-deploy, whose key tofu runs with; the store bucket's policy keeps it in."
  type        = string
  # a wrong ID writes a bucket policy that locks tofu out of the store bucket (docs/deploy.md)
  validation {
    condition     = can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.deploy_application_id))
    error_message = "deploy_application_id must be the UUID of the application govbot-deploy."
  }
  validation {
    condition     = var.deploy_application_id != var.store_application_id
    error_message = "deploy_application_id and store_application_id must be two different applications."
  }
}

variable "store_application_id" {
  description = "The IAM application govbot-store, made in the bootstrap; the store bucket's policy gives it the objects."
  type        = string
  validation {
    condition     = can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.store_application_id))
    error_message = "store_application_id must be the UUID of the application govbot-store."
  }
}

variable "store_access_key" {
  description = "The store key's access key (AWS_ACCESS_KEY_ID); in CI from the secret GOVBOT_STORE_ACCESS_KEY."
  type        = string
  sensitive   = true
}

variable "store_secret_key" {
  description = "The store key's secret key (AWS_SECRET_ACCESS_KEY); in CI from the secret GOVBOT_STORE_SECRET_KEY."
  type        = string
  sensitive   = true
}

variable "llm_base_url" {
  type    = string
  default = "https://api.scaleway.ai/v1"
}

variable "llm_model" {
  description = "GOVBOT_LLM_MODEL: the default model; the facts agent uses it."
  type        = string
  default     = "mistral-medium-3.5-128b"
}

variable "agent_llm_model" {
  description = "GOVBOT_AGENT_LLM_MODEL: the model that answers in the chat, which the website names."
  type        = string
  default     = "qwen3.5-397b-a17b"
}

variable "llm_api_key" {
  description = "The Generative APIs key (GOVBOT_LLM_API_KEY); in CI from the secret GOVBOT_LLM_API_KEY."
  type        = string
  sensitive   = true
}

variable "trusted_proxies" {
  description = <<-EOT
    GOVBOT_TRUSTED_PROXIES. Every request reaches the container through Scaleway's edge, which adds
    the client's address to X-Forwarded-For followed by two internal hops in the shared address
    space 100.64.0.0/10. The container's peer is a proxy on loopback inside the container, as the
    untrusted_proxy log showed, so loopback counts too, with every private and shared range; the
    website skips those from the right (docs/deploy.md, "Client address").
  EOT
  type        = string
  default     = "100.64.0.0/10,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7,127.0.0.0/8,::1/128"
}

variable "plausible_script" {
  description = "GOVBOT_PLAUSIBLE_SCRIPT: the Plausible script that counts visits; empty counts none."
  type        = string
  default     = "https://plausible.io/js/pa-H1dgZinD1xnp4O4OlUxKL.js"
}

variable "plausible_dashboard" {
  description = "GOVBOT_PLAUSIBLE_DASHBOARD: the public Plausible dashboard the About page links to; empty links none."
  type        = string
  default     = "https://plausible.io/gov-bot.org"
}

variable "council" {
  description = <<-EOT
    GOVBOT_COUNCIL: true lets the agent, /mcp/council and the developers page use the council
    server of municipalities, provinces and water boards, and shows them on the site. On
    since the release that brought them; false turns it all off again.
  EOT
  type        = bool
  default     = true
}
