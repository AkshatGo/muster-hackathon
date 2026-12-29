# Muster's data plane infrastructure.
#
# Scoped on purpose: this module creates the database, the cache, the payload store and
# the secret material, and expects the network and the Kubernetes cluster to already
# exist. In a hybrid deployment every resource here lives in the customer's account,
# which is what lets them say credentials and customer data never left it.

terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

locals {
  name = "${var.name_prefix}-${var.environment}"

  tags = merge(
    {
      "muster.dev/component"   = "data-plane"
      "muster.dev/environment" = var.environment
      # Journal data is evidence, and evidence has a retention obligation. Tagging it
      # means a cost-cutting sweep cannot quietly delete an audit trail.
      "muster.dev/data-class" = "journal-evidence"
      "ManagedBy"             = "terraform"
    },
    var.tags,
  )
}
