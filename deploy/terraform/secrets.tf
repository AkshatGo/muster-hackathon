# Keys and secrets.
#
# The data plane is the only thing that holds a downstream credential, so the key that
# protects them lives beside it and rotates on a schedule. Nothing here is readable by
# the agents: they authenticate to Muster with a workspace API key instead.

resource "aws_kms_key" "muster" {
  description             = "Muster data plane: journal, payloads and tool credentials"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  tags                    = local.tags
}

resource "aws_kms_alias" "muster" {
  name          = "alias/${local.name}"
  target_key_id = aws_kms_key.muster.key_id
}

resource "random_password" "signing" {
  for_each = toset(["secret_key", "webhook_signing_key", "export_signing_key"])

  length  = 64
  special = false
}

resource "aws_secretsmanager_secret" "muster" {
  name        = "${local.name}/app"
  description = "Muster application secrets. Consumed by the Helm release."
  kms_key_id  = aws_kms_key.muster.arn
  tags        = local.tags
}

resource "aws_secretsmanager_secret_version" "muster" {
  secret_id = aws_secretsmanager_secret.muster.id

  secret_string = jsonencode({
    url               = "postgresql+asyncpg://muster_migrator:${random_password.database.result}@${aws_db_instance.muster.address}:5432/muster"
    secretKey         = random_password.signing["secret_key"].result
    webhookSigningKey = random_password.signing["webhook_signing_key"].result
    exportSigningKey  = random_password.signing["export_signing_key"].result
  })

  lifecycle {
    # Rotating the export signing key invalidates the signature on exports a customer
    # has already taken away, so it is a deliberate act, not a Terraform side effect.
    ignore_changes = [secret_string]
  }
}
