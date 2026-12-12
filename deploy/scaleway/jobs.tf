# The index writers, one per object (see "Object storage" in docs/architecture.md): the refreshes
# on a schedule, as compose.yaml runs them, and the one-off builds that first-run.sh starts. Each
# job downloads its file, runs, and uploads it. The facts agent, the other writer, runs in the
# backend container (main.tf). Jobs take secrets from Secret Manager only.

locals {
  # cron in Europe/Amsterdam. A refresh that finds no object in the store exits 0, so it stays
  # out of the way of the first build; run the builds only from first-run.sh, once.
  scheduled = {
    votes-refresh = {
      command  = ["govbot-parliament-index", "--country", "nl", "refresh"]
      schedule = "5 * * * *"
    }
    laws-refresh = {
      command  = ["govbot-laws-index", "--country", "nl", "refresh"]
      schedule = "15 3 * * *"
    }
    eu-laws-refresh = {
      command  = ["govbot-laws-index", "--country", "eu", "refresh"]
      schedule = "45 3 * * *"
    }
    # after Open Raadsinformatie's nightly import: about 320 requests, one every 2 s
    council-refresh = {
      command  = ["govbot-council-index", "--country", "nl", "refresh"]
      schedule = "30 5 * * *"
    }
  }
  builds = {
    laws-index    = ["govbot-laws-index", "--country", "nl", "build"]
    votes-index   = ["govbot-parliament-index", "--country", "nl", "build"]
    eu-laws-index = ["govbot-laws-index", "--country", "eu", "build"]
    # reads the whole export snapshot, about 1.3 GB: start it only with the maintainer's go
    council-index = ["govbot-council-index", "--country", "nl", "build"]
  }
}

resource "scaleway_secret" "store_secret_key" {
  name = "govbot-store-secret-key"
}

resource "scaleway_secret_version" "store_secret_key" {
  secret_id = scaleway_secret.store_secret_key.id
  data      = var.store_secret_key
}

resource "scaleway_job_definition" "scheduled" {
  for_each               = local.scheduled
  name                   = each.key
  image_uri              = local.image
  startup_command        = each.value.command
  cpu_limit              = 500
  memory_limit           = 1024
  local_storage_capacity = 2048
  timeout                = "3600s"
  env                    = merge(local.store, { AWS_ACCESS_KEY_ID = var.store_access_key })

  cron {
    schedule = each.value.schedule
    timezone = "Europe/Amsterdam"
  }

  secret_reference {
    secret_id      = scaleway_secret.store_secret_key.id
    secret_version = scaleway_secret_version.store_secret_key.revision
    environment    = "AWS_SECRET_ACCESS_KEY"
  }
}

resource "scaleway_job_definition" "build" {
  for_each               = local.builds
  name                   = each.key
  image_uri              = local.image
  startup_command        = each.value
  cpu_limit              = 500
  memory_limit           = 1024
  local_storage_capacity = 2048
  timeout                = "10800s"
  env                    = merge(local.store, { AWS_ACCESS_KEY_ID = var.store_access_key })

  secret_reference {
    secret_id      = scaleway_secret.store_secret_key.id
    secret_version = scaleway_secret_version.store_secret_key.revision
    environment    = "AWS_SECRET_ACCESS_KEY"
  }
}
