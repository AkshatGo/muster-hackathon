output "database_endpoint" {
  description = "Postgres endpoint for the Helm release."
  value       = aws_db_instance.muster.address
}

output "redis_endpoint" {
  description = "Redis primary endpoint."
  value       = aws_elasticache_replication_group.muster.primary_endpoint_address
}

output "payload_bucket" {
  description = "Object store for large payloads."
  value       = aws_s3_bucket.payloads.bucket
}

output "secret_arn" {
  description = "Secret holding the database URL and the signing keys."
  value       = aws_secretsmanager_secret.muster.arn
}

output "kms_key_arn" {
  description = "Key protecting the journal, the payloads and the tool credentials."
  value       = aws_kms_key.muster.arn
}

output "helm_values" {
  description = "Paste into the Helm release, or render with terraform output -raw helm_values."
  sensitive   = false
  value = yamlencode({
    database = {
      existingSecret    = "${local.name}/app"
      existingSecretKey = "url"
    }
    redis = {
      url = "rediss://${aws_elasticache_replication_group.muster.primary_endpoint_address}:6379/0"
    }
    secrets = {
      existingSecret = "${local.name}/app"
    }
    config = {
      environment = var.environment
    }
  })
}
