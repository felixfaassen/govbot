# Govbot on Scaleway Serverless (docs/deploy.md): six containers, the refresh jobs,
# the one-off index builds, and the bucket the SQLite files sync through (store.tf).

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

  # The MCP servers, as compose.yaml runs them. Sizes come in fixed pairs of memory and vCPU;
  # the ephemeral disk grows with memory. laws holds its 650 MB index and a new copy beside it
  # while one downloads, so it takes 1 GB; the others fit the 512 MB pair (docs/deploy.md, "Sizes").
  servers = {
    laws          = { command = ["govbot-laws", "--country", "nl"], port = 8001, memory = 1024 }
    parliament    = { command = ["govbot-parliament", "--country", "nl"], port = 8002, memory = 512 }
    eu-laws       = { command = ["govbot-laws", "--country", "eu"], port = 8003, memory = 512 }
    eu-parliament = { command = ["govbot-parliament", "--country", "eu"], port = 8004, memory = 512 }
  }
  # 280 mvCPU per 512 MB, the provider's pairs
  cpu = { 512 = 280, 1024 = 560 }

  # the private endpoints, as http://<container id>.<private network id>.internal
  mcp = { for name, c in scaleway_container.server :
    name => "${can(regex("^https?://", c.private_endpoint)) ? "" : "http://"}${c.private_endpoint}/mcp"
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

# web reaches the servers here, at their private endpoints; the servers have no public endpoint,
# so the only way in from outside is web's rate-limited /mcp/{server} proxy.
resource "scaleway_vpc" "govbot" {
  name = "govbot"
}

resource "scaleway_vpc_private_network" "govbot" {
  name   = "govbot"
  vpc_id = scaleway_vpc.govbot.id
}

resource "scaleway_container" "server" {
  for_each     = local.servers
  name         = each.key
  namespace_id = scaleway_container_namespace.govbot.id
  image        = local.image
  command      = each.value.command
  args         = ["--http", "--host", "0.0.0.0", "--port", tostring(each.value.port)]
  port         = each.value.port

  cpu_limit                 = local.cpu[each.value.memory]
  memory_limit_bytes        = each.value.memory * 1024 * 1024
  local_storage_limit_bytes = each.value.memory == 1024 ? 2 * 1024 * 1024 * 1024 : null
  min_scale                 = 1
  max_scale                 = 1

  private_network_id             = scaleway_vpc_private_network.govbot.id
  enable_private_endpoint        = true
  enable_default_public_endpoint = false

  environment_variables        = local.store
  secret_environment_variables = local.store_keys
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
    GOVBOT_LAWS_URL          = local.mcp["laws"]
    GOVBOT_PARLIAMENT_URL    = local.mcp["parliament"]
    GOVBOT_EU_LAWS_URL       = local.mcp["eu-laws"]
    GOVBOT_EU_PARLIAMENT_URL = local.mcp["eu-parliament"]
  })
  secret_environment_variables = merge(local.store_keys, { GOVBOT_LLM_API_KEY = var.llm_api_key })
}

resource "scaleway_container_domain" "web" {
  count        = var.domain == "" ? 0 : 1
  container_id = scaleway_container.web.id
  hostname     = var.domain
}

# The facts agent calls the laws and parliament servers, which only the Private Network reaches,
# and Serverless Jobs cannot join one; so it runs as a container that repeats itself every hour,
# as in compose.yaml. A container must listen on its port, so a bare HTTP server on an empty
# folder answers there, at a private endpoint only.
resource "scaleway_container" "facts" {
  name         = "facts"
  namespace_id = scaleway_container_namespace.govbot.id
  image        = local.image
  command      = ["sh", "-c"]
  args         = ["python -m http.server 8080 --directory \"$(mktemp -d)\" & exec govbot-facts --country nl --every 3600"]
  port         = 8080

  # it reads the laws index for its refresh reports, so it is sized like laws
  cpu_limit                 = 560
  memory_limit_bytes        = 1024 * 1024 * 1024
  local_storage_limit_bytes = 2 * 1024 * 1024 * 1024
  min_scale                 = 1
  max_scale                 = 1 # the only writer of facts.sqlite

  private_network_id             = scaleway_vpc_private_network.govbot.id
  enable_private_endpoint        = true
  enable_default_public_endpoint = false

  environment_variables = merge(local.store, local.llm, {
    GOVBOT_FACTS_DB       = "/facts/facts.sqlite"
    GOVBOT_LAWS_URL       = local.mcp["laws"]
    GOVBOT_PARLIAMENT_URL = local.mcp["parliament"]
  })
  secret_environment_variables = merge(local.store_keys, { GOVBOT_LLM_API_KEY = var.llm_api_key })
}
