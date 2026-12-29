# Terraform

Provisions the infrastructure Muster needs, in the shape the specification's hybrid
deployment calls for: the data plane and its storage live in the customer's own cloud,
so credentials and payloads never leave their account.

```
main.tf        the module wiring and the provider versions
variables.tf   what a customer has to decide
database.tf    Postgres with a synchronous replica and point-in-time recovery
cache.tf       Redis for leases, queues and counters
storage.tf     an object store for large payloads, with a retention rule
secrets.tf     a KMS key and a secret per workspace, with rotation
outputs.tf     the values the Helm release needs
```

This is deliberately AWS-first and small. It is the module a design partner runs, not a
landing zone: it assumes the VPC, the subnets and the cluster already exist, because
those belong to the customer's platform team rather than to us.

```bash
terraform init
terraform plan  -var-file=partner.tfvars
terraform apply -var-file=partner.tfvars
```

Two defaults are load-bearing and should not be relaxed without a reason recorded
somewhere a future auditor can find it:

* `synchronous_commit` stays on, with a synchronous replica. The journal is the source
  of truth; an acknowledged entry that is later lost is a decision that cannot be
  proved.
* `deletion_protection` and `backup_retention_period` are set so a destroyed
  environment does not take the evidence with it.
