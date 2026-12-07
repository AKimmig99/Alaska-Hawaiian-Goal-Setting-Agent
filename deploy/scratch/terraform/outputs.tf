# Read by ../render.py to fill the Kubernetes templates. None of these is a secret: ids, names and URLs only.

output "resource_group" { value = local.rg }
output "aks_name" { value = azurerm_kubernetes_cluster.aks.name }
output "acr_name" { value = azurerm_container_registry.acr.name }
output "acr_login_server" { value = azurerm_container_registry.acr.login_server }
output "namespace" { value = var.namespace }
output "tenant_id" { value = data.azurerm_client_config.current.tenant_id }

output "workload_client_ids" {
  description = "Client id per workload, for the service account annotation azure.workload.identity/client-id."
  value       = { for k, v in azurerm_user_assigned_identity.wl : local.workloads[k] => v.client_id }
}

output "sf_signing_key_id" {
  description = "Versioned key id: SF_KEYVAULT_KEY_ID for goals-web ONLY (never on a CronJob, CON18)."
  value       = azurerm_key_vault_key.sf_signing.id
}

output "sql_server_fqdn" { value = azurerm_mssql_server.sql.fully_qualified_domain_name }
output "sql_database" { value = azurerm_mssql_database.db.name }

output "db_grants_sql" {
  description = "T-SQL creating one contained user per workload identity (web, refresh, nudge, migrate) with its roles. Run once as the Entra admin, before the migration Job."
  value       = local.db_grants_sql
}

output "db_post_migration_sql" {
  description = "T-SQL denying UPDATE and DELETE on audit_events to the app identities. Run once as the Entra admin, after the migration Job."
  value       = local.db_post_migration_sql
}
