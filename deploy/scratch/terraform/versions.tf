# SCRATCH SCAFFOLDING, NOT FOR ALASKA. Alaska supplies its own Terraform modules and a platform operator that
# builds the cluster resources from one microservice YAML (ADR-009). See ../README.md for what carries over.
#
# State is local (terraform.tfstate here, gitignored). It holds no password: every login in this stack is Entra.

terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    time = {
      source  = "hashicorp/time"
      version = "~> 0.12"
    }
  }
}

provider "azurerm" {
  subscription_id = var.subscription_id
  # The stack only uses providers that are already registered; don't try to register every namespace.
  resource_provider_registrations = "none"
  features {
    key_vault {
      # Scratch: let `terraform destroy` really remove the vault. Alaska's vault keeps purge protection on.
      purge_soft_delete_on_destroy = true
    }
  }
}
