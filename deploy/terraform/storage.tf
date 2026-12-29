# Object storage for large payloads.
#
# The journal holds the decision; bulky content (an email body, a document) is stored
# here and referenced from it. Retention is explicit rather than forever: a customer who
# promised to delete customer data in 400 days needs the bucket to honour that.

resource "aws_s3_bucket" "payloads" {
  bucket = "${local.name}-payloads"
  tags   = local.tags
}

resource "aws_s3_bucket_versioning" "payloads" {
  bucket = aws_s3_bucket.payloads.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "payloads" {
  bucket = aws_s3_bucket.payloads.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.muster.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "payloads" {
  bucket                  = aws_s3_bucket.payloads.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "payloads" {
  bucket = aws_s3_bucket.payloads.id

  rule {
    id     = "journal-retention"
    status = "Enabled"

    filter {
      prefix = "journal/"
    }

    expiration {
      days = var.journal_retention_days
    }

    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}
