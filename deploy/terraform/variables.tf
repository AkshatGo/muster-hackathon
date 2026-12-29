variable "name_prefix" {
  description = "Prefix for every resource name."
  type        = string
  default     = "muster"
}

variable "environment" {
  description = "Environment name, used in resource names and tags."
  type        = string

  validation {
    condition     = contains(["dev", "staging", "production"], var.environment)
    error_message = "environment must be dev, staging or production."
  }
}

variable "region" {
  description = "AWS region. For a regulated customer this is also the data residency."
  type        = string
}

variable "vpc_id" {
  description = "Existing VPC the data plane runs in."
  type        = string
}

variable "private_subnet_ids" {
  description = "Private subnets for the database and cache. At least two, in different zones."
  type        = list(string)

  validation {
    condition     = length(var.private_subnet_ids) >= 2
    error_message = "at least two subnets are required so the database can fail over."
  }
}

variable "allowed_security_group_ids" {
  description = "Security groups permitted to reach Postgres and Redis (the Muster pods)."
  type        = list(string)
}

variable "database_instance_class" {
  description = "Postgres instance class."
  type        = string
  default     = "db.r6g.large"
}

variable "database_allocated_storage_gb" {
  description = "Initial storage. The journal grows with decisions, so autoscaling is on."
  type        = number
  default     = 100
}

variable "database_max_allocated_storage_gb" {
  description = "Ceiling for storage autoscaling."
  type        = number
  default     = 1000
}

variable "backup_retention_days" {
  description = "Point-in-time recovery window. Evidence should outlive an incident."
  type        = number
  default     = 35

  validation {
    condition     = var.backup_retention_days >= 7
    error_message = "a journal needs at least a week of recoverability."
  }
}

variable "journal_retention_days" {
  description = "How long payloads stay in the object store before expiry."
  type        = number
  default     = 400
}

variable "cache_node_type" {
  description = "Redis node type. Leases and counters are small; this is about latency."
  type        = string
  default     = "cache.t4g.small"
}

variable "multi_az" {
  description = "Run the database and cache across zones. Required for the 99.9% objective."
  type        = bool
  default     = true
}

variable "deletion_protection" {
  description = "Refuse to destroy the database. Leave on wherever evidence matters."
  type        = bool
  default     = true
}

variable "tags" {
  description = "Extra tags for every resource."
  type        = map(string)
  default     = {}
}
