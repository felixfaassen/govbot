output "web_url" {
  description = "The website: the custom domain once attached, else the container's own address."
  value       = var.domain == "" ? "https://${scaleway_container.govbot.public_endpoint}" : "https://${var.domain}"
}

output "dns_record" {
  description = "The record to set at TransIP before GOVBOT_DOMAIN is set (docs/deploy.md, \"DNS\")."
  value       = "gov-bot.org.  ALIAS  ${scaleway_container.govbot.public_endpoint}."
}

output "registry" {
  description = "Where CI pushes the image."
  value       = scaleway_registry_namespace.govbot.endpoint
}

output "region" {
  value = var.region
}

output "index_jobs" {
  description = "The one-off index builds for first-run.sh, as name=id."
  value       = join(" ", [for name, job in scaleway_job_definition.build : "${name}=${trimprefix(job.id, "${var.region}/")}"])
}
