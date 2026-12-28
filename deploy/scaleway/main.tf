# Govbot on Scaleway Serverless (docs/deploy.md): one container, the refresh jobs, the one-off
# index builds, and the bucket the SQLite files sync through (store.tf).

locals {
  image = "${scaleway_registry_namespace.govbot.endpoint}/govbot:${var.image_tag}"

  store = {
    GOVBOT_STORE_URL      = "s3://${scaleway_object_bucket.store.name}"
    GOVBOT_STORE_ENDPOINT = "https://s3.${var.region}.scw.cloud"
  }
}

# registry namespace and bucket names are global across Scaleway, hence the project prefix
resource "scaleway_registry_namespace" "govbot" {
  name      = "govbot-b05dbfee"
  is_public = false
}

resource "scaleway_container_namespace" "govbot" {
  name = "govbot"
}

# The website, the four MCP servers (nl and eu laws and parliament) and the facts agent, in one
# process. The servers listen on 127.0.0.1 only, so the one way in from outside is the website's
# rate-limited /mcp/{server} proxy.
resource "scaleway_container" "govbot" {
  name         = "govbot"
  namespace_id = scaleway_container_namespace.govbot.id
  image        = local.image
  command      = ["govbot-backend"]
  args         = ["--web", "--host", "0.0.0.0", "--port", "8080", "--facts-every", "3600"]
  port         = 8080

  cpu_limit          = var.cpu
  memory_limit_bytes = var.memory_mb * 1024 * 1024
  # decimal GB: Scaleway caps the disk at about 4 x the memory in its own MB (4292 MB at 1073 MB),
  # so 4 GiB is just over the cap at 1 GB memory and 4 GB is under it
  local_storage_limit_bytes = var.disk_gb * 1000 * 1000 * 1000
  min_scale                 = 1
  # the rate limits live in the process's memory, and it is the only writer of facts.sqlite
  max_scale = 1
  # a chat answer streams for longer than the default 300 seconds now and then
  timeout                = 900
  https_connections_only = true

  # at start it downloads the indexes from the store before it answers
  startup_probe {
    http {
      path = "/healthz"
    }
    # Scaleway allows failure_threshold 3 to 50: 30 checks every 20s keep a 10-minute start window.
    failure_threshold = 30
    interval          = "20s"
    timeout           = "5s"
  }
  liveness_probe {
    http {
      path = "/healthz"
    }
    failure_threshold = 3
    interval          = "30s"
    timeout           = "10s"
  }

  environment_variables = merge(local.store, {
    GOVBOT_AGENT               = "govbot.agent:answer"
    GOVBOT_PUBLIC_URL          = var.domain == "" ? "" : "https://${var.domain}"
    GOVBOT_TRUSTED_PROXIES     = var.trusted_proxies
    GOVBOT_FACTS_DB            = "/facts/facts.sqlite"
    GOVBOT_LLM_BASE_URL        = var.llm_base_url
    GOVBOT_LLM_MODEL           = var.llm_model
    GOVBOT_AGENT_LLM_MODEL     = var.agent_llm_model
    GOVBOT_PLAUSIBLE_SCRIPT    = var.plausible_script
    GOVBOT_PLAUSIBLE_DASHBOARD = var.plausible_dashboard
    GOVBOT_READ_FILES          = "1"
    GOVBOT_COUNCIL             = var.council ? "1" : "0"
  })
  secret_environment_variables = {
    AWS_ACCESS_KEY_ID     = var.store_access_key
    AWS_SECRET_ACCESS_KEY = var.store_secret_key
    GOVBOT_LLM_API_KEY    = var.llm_api_key
  }
}

resource "scaleway_container_domain" "govbot" {
  count        = var.domain == "" ? 0 : 1
  container_id = scaleway_container.govbot.id
  hostname     = var.domain
}
