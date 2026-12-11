terraform {
  required_version = ">= 1.8"

  required_providers {
    scaleway = {
      source  = "scaleway/scaleway"
      version = "2.94.1"
    }
  }

  # The state bucket is made once by hand (docs/deploy.md, "Bootstrap"); the keys come from
  # AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, the same Scaleway API key as the provider.
  backend "s3" {
    bucket                      = "govbot-tofu-state-b05dbfee"
    key                         = "govbot.tfstate"
    region                      = "fr-par"
    endpoints                   = { s3 = "https://s3.fr-par.scw.cloud" }
    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_s3_checksum            = true
    use_lockfile                = true
  }
}

provider "scaleway" {
  region          = var.region
  zone            = "${var.region}-1"
  project_id      = var.project_id
  organization_id = var.organization_id
}
