# The private bucket the SQLite files sync through (GOVBOT_STORE_URL), and the key that reaches
# it: an IAM application of its own, allowed this bucket only.

resource "scaleway_object_bucket" "store" {
  name = var.store_bucket
}

resource "scaleway_iam_application" "store" {
  name        = "govbot-store"
  description = "The Govbot containers and jobs: reads and writes the SQLite files in the store bucket."
}

# IAM lists the buckets only; the objects come from the bucket policy below, so this key can read
# no other bucket, such as the state bucket with the secrets in it.
resource "scaleway_iam_policy" "store" {
  name           = "govbot-store"
  application_id = scaleway_iam_application.store.id
  rule {
    project_ids          = [var.project_id]
    permission_set_names = ["ObjectStorageBucketsRead"]
  }
}

resource "scaleway_iam_api_key" "store" {
  application_id     = scaleway_iam_application.store.id
  default_project_id = var.project_id
  description        = "GOVBOT_STORE_URL"
}

# A bucket with a policy admits only the principals the policy names; the deploy key stays in,
# so tofu keeps managing the bucket.
resource "scaleway_object_bucket_policy" "store" {
  bucket = scaleway_object_bucket.store.id
  policy = jsonencode({
    Version = "2023-04-17"
    Id      = "govbot-store"
    Statement = [
      {
        Sid       = "the containers and jobs"
        Effect    = "Allow"
        Principal = { SCW = "application_id:${scaleway_iam_application.store.id}" }
        Action    = ["s3:GetObject", "s3:PutObject", "s3:ListBucket"]
        Resource  = [scaleway_object_bucket.store.name, "${scaleway_object_bucket.store.name}/*"]
      },
      {
        Sid       = "the deploy key"
        Effect    = "Allow"
        Principal = { SCW = local.deployer }
        Action    = ["*"]
        Resource  = [scaleway_object_bucket.store.name, "${scaleway_object_bucket.store.name}/*"]
      },
    ]
  })
}

data "scaleway_iam_api_key" "deployer" {
  access_key = var.deploy_access_key
}

locals {
  # an application's key or a user's key
  deployer = try(
    "application_id:${coalesce(data.scaleway_iam_api_key.deployer.application_id)}",
    "user_id:${data.scaleway_iam_api_key.deployer.user_id}",
  )
}
