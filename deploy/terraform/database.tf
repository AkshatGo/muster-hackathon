# Postgres: the journal's home.
#
# Two settings carry the specification's durability objective ("0 acknowledged entries
# lost"): synchronous commit, and a standby in another zone. Everything else here is
# ordinary hardening.

resource "aws_db_subnet_group" "muster" {
  name       = "${local.name}-db"
  subnet_ids = var.private_subnet_ids
  tags       = local.tags
}

resource "aws_security_group" "database" {
  name        = "${local.name}-db"
  description = "Postgres for the Muster journal. Reachable only from the data plane."
  vpc_id      = var.vpc_id
  tags        = local.tags
}

resource "aws_vpc_security_group_ingress_rule" "database" {
  for_each = toset(var.allowed_security_group_ids)

  security_group_id            = aws_security_group.database.id
  referenced_security_group_id = each.value
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
  description                  = "Muster pods only"
}

resource "aws_db_parameter_group" "muster" {
  name   = "${local.name}-pg16"
  family = "postgres16"
  tags   = local.tags

  parameter {
    # An acknowledged journal entry must be on disk. This is the setting that makes the
    # hash chain trustworthy after a failover.
    name  = "synchronous_commit"
    value = "on"
  }

  parameter {
    name  = "log_min_duration_statement"
    value = "500"
  }

  parameter {
    # Row-level security is the second layer of tenant isolation, so a superuser
    # connection from the application would silently disable it.
    name  = "row_security"
    value = "on"
  }

  parameter {
    name  = "log_connections"
    value = "1"
  }
}

resource "random_password" "database" {
  length  = 48
  special = false
}

resource "aws_db_instance" "muster" {
  identifier     = "${local.name}-journal"
  engine         = "postgres"
  engine_version = "16"
  instance_class = var.database_instance_class

  db_name  = "muster"
  username = "muster_migrator"
  password = random_password.database.result

  allocated_storage     = var.database_allocated_storage_gb
  max_allocated_storage = var.database_max_allocated_storage_gb
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.muster.arn

  db_subnet_group_name   = aws_db_subnet_group.muster.name
  vpc_security_group_ids = [aws_security_group.database.id]
  parameter_group_name   = aws_db_parameter_group.muster.name
  publicly_accessible    = false

  multi_az                     = var.multi_az
  backup_retention_period      = var.backup_retention_days
  backup_window                = "02:00-03:00"
  maintenance_window           = "sun:03:30-sun:04:30"
  copy_tags_to_snapshot        = true
  deletion_protection          = var.deletion_protection
  skip_final_snapshot          = false
  final_snapshot_identifier    = "${local.name}-journal-final"
  performance_insights_enabled = true
  auto_minor_version_upgrade   = true

  enabled_cloudwatch_logs_exports = ["postgresql", "upgrade"]

  tags = local.tags

  lifecycle {
    # The journal is append-only evidence. Replacing the instance in place would be a
    # data-loss event, so Terraform must refuse rather than plan it.
    prevent_destroy = true
  }
}
