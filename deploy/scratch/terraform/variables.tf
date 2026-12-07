variable "subscription_id" {
  description = "The scratch subscription to deploy into."
  type        = string
}

variable "resource_group_name" {
  description = <<-EOT
    An EXISTING resource group (create it first with `az group create`). It is not created here because the
    role assignments in this stack need "Role Based Access Control Administrator" (or Owner) on it, which a
    subscription Contributor can't grant themselves: the subscription owner grants it on this group.
  EOT
  type        = string
}

variable "namespace" {
  description = "Kubernetes namespace of the three workloads. The federated credentials are bound to it."
  type        = string
  default     = "goals"
}

variable "node_vm_size" {
  description = "VM size of the single system node. Keep it small: this is a scratch cluster."
  type        = string
  default     = "Standard_D2s_v5"
}

variable "sign_role" {
  description = <<-EOT
    The role goals-web gets on the signing key (and nothing else gets any role on it):
      builtin  "Key Vault Crypto User", scoped to the one key (default; needs no custom role definition).
      custom   a custom role with only keys/read + keys/sign/action, scoped to the one key. Creating a role
               definition needs Owner or User Access Administrator on the resource group.
    Never "Key Vault Secrets User": the signing key is a KEY, not a secret (the mistake in the TAG diagram).
  EOT
  type        = string
  default     = "builtin"
  validation {
    condition     = contains(["builtin", "custom"], var.sign_role)
    error_message = "sign_role must be builtin or custom."
  }
}

variable "sql_admin_display_name" {
  description = "Display name recorded for the SQL server's Entra admin (you, the deployer). Not a credential."
  type        = string
  default     = "goals-scratch-deployer"
}

variable "admin_ip" {
  description = "Optional. Your public IP, to run the database grant script from your laptop. Empty = no rule."
  type        = string
  default     = ""
}

variable "tags" {
  type = map(string)
  default = {
    purpose = "goal-coach-scratch-infra"
    owner   = "fde"
    expires = "delete-after-infra-proof"
  }
}
