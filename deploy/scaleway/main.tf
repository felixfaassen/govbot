# Govbot on Scaleway Serverless (docs/deploy.md): two containers (web and backend), the refresh
# jobs, the one-off index builds, and the bucket the SQLite files sync through (store.tf).

locals {
  image = "${scaleway_registry_namespace.govbot.endpoint}/govbot:${var.image_tag}"

  store = {
    GOVBOT_STORE_URL      = "s3://${scaleway_object_bucket.store.name}"
    GOVBOT_STORE_ENDPOINT = "https://s3.${var.region}.scw.cloud"
  }
  store_keys = {
    AWS_ACCESS_KEY_ID     = scaleway_iam_api_key.store.access_key
    AWS_SECRET_ACCESS_KEY = scaleway_iam_api_key.store.secret_key
  }
  llm = {
    GOVBOT_LLM_BASE_URL = var.llm_base_url
    GOVBOT_LLM_MODEL    = var.llm_model
  }

  # the backend serves every MCP server on one port, at /<pack>/<server>/mcp
  backend = "${can(regex("^https?://", scaleway_container.backend.private_endpoint)) ? "" : "http://"}${scaleway_container.backend.private_endpoint}"
}

# registry namespace and bucket names are global across Scaleway, hence the project prefix
resource "scaleway_registry_namespace" "govbot" {
  name      = "govbot-b05dbfee"
  is_public = false
}

resource "scaleway_container_namespace" "govbot" {
  name = "govbot"
}

# web reaches the backend here, at its private endpoint; the backend has no public endpoint, so
# the only way in from outside is web's rate-limited /mcp/{server} proxy.
resource "scaleway_vpc" "govbot" {
  name = "govbot"
}

resource "scaleway_vpc_private_network" "govbot" {
  name   = "govbot"
  vpc_id = scaleway_vpc.govbot.id
}

# The four MCP servers (nl and eu laws and parliament) and the facts agent, in one process. Its
# disk holds the three indexes (650, 125 and 40 MB) plus a new copy of the largest while it
# downloads (docs/deploy.md, "Sizes").
resource "scaleway_container" "backend" {
  name         = "backend"
  namespace_id = scaleway_container_namespace.govbot.id
  image        = local.image
  command      = ["govbot-backend"]
  args         = ["--host", "0.0.0.0", "--port", "8080", "--facts-every", "3600"]
  port         = 8080

  cpu_limit                 = 1120
  memory_limit_bytes        = 2048 * 1024 * 1024
  local_storage_limit_bytes = 3 * 1024 * 1024 * 1024
  min_scale                 = 1
  max_scale                 = 1 # the only writer of facts.sqlite

  # at start it downloads the indexes from the store before it answers
  startup_probe {
    http {
      path = "/healthz"
    }
    failure_threshold = 60
    interval          = "10s"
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

  private_network_id             = scaleway_vpc_private_network.govbot.id
  enable_private_endpoint        = true
  enable_default_public_endpoint = false

  environment_variables = merge(local.store, local.llm, {
    GOVBOT_FACTS_DB = "/facts/facts.sqlite"
    # the facts agent calls the servers in its own process
    GOVBOT_LAWS_URL       = "http://localhost:8080/nl/laws/mcp"
    GOVBOT_PARLIAMENT_URL = "http://localhost:8080/nl/parliament/mcp"
  })
  secret_environment_variables = merge(local.store_keys, { GOVBOT_LLM_API_KEY = var.llm_api_key })
}

resource "scaleway_container" "web" {
  name         = "web"
  namespace_id = scaleway_container_namespace.govbot.id
  image        = local.image
  command      = ["govbot-web"]
  args         = ["--host", "0.0.0.0", "--port", "8000"]
  port         = 8000

  cpu_limit          = 280
  memory_limit_bytes = 512 * 1024 * 1024
  min_scale          = 1
  max_scale          = 1 # the rate limits live in the process's memory
  # a chat answer streams for longer than the default 300 seconds now and then
  timeout = 900

  private_network_id     = scaleway_vpc_private_network.govbot.id
  https_connections_only = true

  environment_variables = merge(local.store, local.llm, {
    GOVBOT_AGENT             = "govbot.agent:answer"
    GOVBOT_PUBLIC_URL        = var.domain == "" ? "" : "https://${var.domain}"
    GOVBOT_TRUSTED_PROXIES   = var.trusted_proxies
    GOVBOT_FACTS_DB          = "/facts/facts.sqlite"
    GOVBOT_LAWS_URL          = "${local.backend}/nl/laws/mcp"
    GOVBOT_PARLIAMENT_URL    = "${local.backend}/nl/parliament/mcp"
    GOVBOT_EU_LAWS_URL       = "${local.backend}/eu/laws/mcp"
    GOVBOT_EU_PARLIAMENT_URL = "${local.backend}/eu/parliament/mcp"
  })
  secret_environment_variables = merge(local.store_keys, { GOVBOT_LLM_API_KEY = var.llm_api_key })
}

resource "scaleway_container_domain" "web" {
  count        = var.domain == "" ? 0 : 1
  container_id = scaleway_container.web.id
  hostname     = var.domain
}
