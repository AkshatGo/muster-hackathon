# Redis: leases, queues and counters.
#
# Nothing here is a source of truth. Line consumption is an atomic conditional UPDATE
# in Postgres and the journal allocates its sequence under a row lock, so losing Redis
# costs throughput and tidiness -- never correctness.

resource "aws_elasticache_subnet_group" "muster" {
  name       = "${local.name}-cache"
  subnet_ids = var.private_subnet_ids
  tags       = local.tags
}

resource "aws_security_group" "cache" {
  name        = "${local.name}-cache"
  description = "Redis for Muster leases. Reachable only from the data plane."
  vpc_id      = var.vpc_id
  tags        = local.tags
}

resource "aws_vpc_security_group_ingress_rule" "cache" {
  for_each = toset(var.allowed_security_group_ids)

  security_group_id            = aws_security_group.cache.id
  referenced_security_group_id = each.value
  from_port                    = 6379
  to_port                      = 6379
  ip_protocol                  = "tcp"
  description                  = "Muster pods only"
}

resource "aws_elasticache_replication_group" "muster" {
  replication_group_id = "${local.name}-leases"
  description          = "Muster leases, queues and counters"

  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = var.cache_node_type
  num_cache_clusters         = var.multi_az ? 2 : 1
  automatic_failover_enabled = var.multi_az
  multi_az_enabled           = var.multi_az

  subnet_group_name  = aws_elasticache_subnet_group.muster.name
  security_group_ids = [aws_security_group.cache.id]

  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  kms_key_id                 = aws_kms_key.muster.arn

  maintenance_window = "sun:05:00-sun:06:00"
  apply_immediately  = false

  tags = local.tags
}
