# The private bucket the SQLite files sync through (GOVBOT_STORE_URL). Its key belongs to the IAM
# application govbot-store, made by hand in the bootstrap (docs/deploy.md). IAM gives it bucket
# read and object read and write on the whole project; a request needs both that and a bucket
# policy that admits it. This policy admits it; the state bucket's policy leaves it out.

resource "scaleway_object_bucket" "store" {
  name = var.store_bucket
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
        Principal = { SCW = "application_id:${var.store_application_id}" }
        Action    = ["s3:GetObject", "s3:PutObject", "s3:ListBucket"]
        Resource  = [scaleway_object_bucket.store.name, "${scaleway_object_bucket.store.name}/*"]
      },
      {
        Sid       = "the deploy key"
        Effect    = "Allow"
        Principal = { SCW = "application_id:${var.deploy_application_id}" }
        Action    = ["*"]
        Resource  = [scaleway_object_bucket.store.name, "${scaleway_object_bucket.store.name}/*"]
      },
    ]
  })
}
