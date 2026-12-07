# CARRIES OVER (the concept): one Azure identity PER WORKLOAD, each federated to exactly one Kubernetes service
# account. A pod only gets an identity's token if it runs as that service account in that namespace, so what a
# workload may do is decided here, not by application code. LLD-04 open question: does Alaska's platform operator
# allow one identity per workload? If not, CON18 falls back to code discipline alone: raise it with the platform team.

resource "azurerm_user_assigned_identity" "wl" {
  for_each            = local.workloads
  name                = "id-${each.value}-${local.suffix}"
  location            = local.location
  resource_group_name = local.rg
  tags                = var.tags
}

resource "azurerm_federated_identity_credential" "wl" {
  for_each            = local.workloads
  name                = "fic-${each.value}"
  resource_group_name = local.rg
  parent_id           = azurerm_user_assigned_identity.wl[each.key].id
  audience            = ["api://AzureADTokenExchange"]
  issuer              = azurerm_kubernetes_cluster.aks.oidc_issuer_url
  subject             = "system:serviceaccount:${var.namespace}:${each.value}"
}
