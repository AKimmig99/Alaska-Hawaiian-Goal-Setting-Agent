# THROWAWAY: the resource group lookup, naming, and network. Alaska's platform owns all of this.

data "azurerm_client_config" "current" {}

data "azurerm_resource_group" "rg" {
  name = var.resource_group_name
}

resource "random_string" "suffix" {
  length  = 5
  upper   = false
  special = false
}

locals {
  location = data.azurerm_resource_group.rg.location
  rg       = data.azurerm_resource_group.rg.name
  suffix   = random_string.suffix.result
  # The three workloads of LLD-04, plus the migration Job: one image, four service accounts, four Azure identities.
  # goals-migrate is the only identity with DDL rights on the database (sql.tf); it runs `python -m app.migrate` before the others.
  workloads = {
    web     = "goals-web"
    refresh = "goals-refresh"
    nudge   = "goals-nudge"
    migrate = "goals-migrate"
  }
}

resource "azurerm_virtual_network" "vnet" {
  name                = "vnet-goals-${local.suffix}"
  location            = local.location
  resource_group_name = local.rg
  address_space       = ["10.20.0.0/16"]
  tags                = var.tags
}

resource "azurerm_subnet" "aks" {
  name                 = "snet-aks"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = ["10.20.0.0/22"]
  # Lets the SQL server admit this subnet only (azurerm_mssql_virtual_network_rule), without "allow Azure services".
  service_endpoints = ["Microsoft.Sql"]
}
