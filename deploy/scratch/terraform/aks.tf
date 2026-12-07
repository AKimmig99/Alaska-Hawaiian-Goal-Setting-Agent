# THROWAWAY: the cluster and registry. Alaska's platform provides the cluster; these exist only so the workload
# identity split and the app can be proven somewhere we control. The two settings that DO matter, and that Alaska's
# cluster must have: oidc_issuer_enabled and workload_identity_enabled.

resource "azurerm_container_registry" "acr" {
  name                = "acrgoals${local.suffix}"
  location            = local.location
  resource_group_name = local.rg
  sku                 = "Basic"
  admin_enabled       = false # pulls use the kubelet identity (AcrPull below), never a registry password
  tags                = var.tags
}

# The control plane's own identity, so it can be given Network Contributor on our subnet only.
resource "azurerm_user_assigned_identity" "aks" {
  name                = "id-aks-goals-${local.suffix}"
  location            = local.location
  resource_group_name = local.rg
  tags                = var.tags
}

resource "azurerm_role_assignment" "aks_subnet" {
  scope                = azurerm_subnet.aks.id
  role_definition_name = "Network Contributor"
  principal_id         = azurerm_user_assigned_identity.aks.principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_kubernetes_cluster" "aks" {
  name                = "aks-goals-${local.suffix}"
  location            = local.location
  resource_group_name = local.rg
  dns_prefix          = "goals-${local.suffix}"
  sku_tier            = "Free"

  # Workload identity: the two settings that matter.
  oidc_issuer_enabled       = true
  workload_identity_enabled = true

  # Sign in to the cluster with Entra only (kubelogin); no static admin kubeconfig.
  local_account_disabled            = true
  role_based_access_control_enabled = true
  azure_active_directory_role_based_access_control {
    azure_rbac_enabled = true
    tenant_id          = data.azurerm_client_config.current.tenant_id
  }

  default_node_pool {
    name                        = "system"
    vm_size                     = var.node_vm_size
    node_count                  = 1
    vnet_subnet_id              = azurerm_subnet.aks.id
    temporary_name_for_rotation = "systemtmp"
    upgrade_settings {
      max_surge = "10%"
    }
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.aks.id]
  }

  network_profile {
    network_plugin      = "azure"
    network_plugin_mode = "overlay"
    network_data_plane  = "cilium"
    network_policy      = "cilium" # enforces k8s/20-networkpolicy.yaml
    load_balancer_sku   = "standard"
    pod_cidr            = "192.168.0.0/16"
    service_cidr        = "10.240.0.0/16"
    dns_service_ip      = "10.240.0.10"
  }

  tags       = var.tags
  depends_on = [azurerm_role_assignment.aks_subnet]
}

resource "azurerm_role_assignment" "kubelet_acr_pull" {
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_kubernetes_cluster.aks.kubelet_identity[0].object_id
  principal_type       = "ServicePrincipal"
}

# You, as cluster admin through Entra (kubectl via kubelogin).
resource "azurerm_role_assignment" "deployer_aks_admin" {
  scope                = azurerm_kubernetes_cluster.aks.id
  role_definition_name = "Azure Kubernetes Service RBAC Cluster Admin"
  principal_id         = data.azurerm_client_config.current.object_id
}
