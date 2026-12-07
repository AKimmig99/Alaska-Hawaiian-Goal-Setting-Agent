# PARTLY CARRIES OVER. The engine is Azure SQL: Alaska selected it (D37 closed). What carries over is the AUTH
# PATTERN: Entra-only authentication (no SQL logins, no password anywhere), each workload logging in as its own
# identity (the app does it with the workload identity's token: backend/app/db_auth.py), with only the database roles it needs
# (grants: outputs `db_grants_sql`, then, after the migration has run, `db_post_migration_sql`; both run by you as the Entra admin).

resource "azurerm_mssql_server" "sql" {
  name                          = "sql-goals-${local.suffix}"
  location                      = local.location
  resource_group_name           = local.rg
  version                       = "12.0"
  minimum_tls_version           = "1.2"
  public_network_access_enabled = true # reachable only from the AKS subnet and (optionally) your IP, below
  azuread_administrator {
    login_username              = var.sql_admin_display_name
    object_id                   = data.azurerm_client_config.current.object_id
    tenant_id                   = data.azurerm_client_config.current.tenant_id
    azuread_authentication_only = true # no SQL authentication at all
  }
  tags = var.tags
}

resource "azurerm_mssql_database" "db" {
  name      = "goalcoach"
  server_id = azurerm_mssql_server.sql.id
  # Serverless, smallest size, pauses after an hour idle: costs almost nothing when unused.
  sku_name                    = "GP_S_Gen5_1"
  min_capacity                = 0.5
  auto_pause_delay_in_minutes = 60
  max_size_gb                 = 5
  zone_redundant              = false
  storage_account_type        = "Local"
  tags                        = var.tags
}

resource "azurerm_mssql_virtual_network_rule" "aks" {
  name      = "allow-aks-subnet"
  server_id = azurerm_mssql_server.sql.id
  subnet_id = azurerm_subnet.aks.id
}

resource "azurerm_mssql_firewall_rule" "admin" {
  count            = var.admin_ip == "" ? 0 : 1
  name             = "deployer-laptop"
  server_id        = azurerm_mssql_server.sql.id
  start_ip_address = var.admin_ip
  end_ip_address   = var.admin_ip
}

locals {
  # Least privilege per workload. Schema changes are the migration Job's alone (LLD-05): only goals-migrate holds db_ddladmin (create
  # tables, indexes and the audit triggers). It also reads and writes, because the objects it creates are owned by dbo and it records
  # the revision in alembic_version. The app identities read and write; nudge only reads.
  db_roles = {
    web     = ["db_datareader", "db_datawriter"]
    refresh = ["db_datareader", "db_datawriter"]
    nudge   = ["db_datareader"]
    migrate = ["db_datareader", "db_datawriter", "db_ddladmin"]
  }
  # The audit log is append-only (LLD-05): triggers refuse UPDATE and DELETE (backend/app/dialects.py), and the app identities are
  # also DENIED them, so a compromised workload hits a permission error before it reaches the trigger. Run after the migration
  # has created the table.
  audit_deny_users = ["web", "refresh", "nudge"]
  db_grants_sql = join("\n", flatten([
    "-- Run ONCE against database '${azurerm_mssql_database.db.name}' as the Entra admin (you). Idempotent.",
    [for k, roles in local.db_roles : concat(
      ["IF DATABASE_PRINCIPAL_ID('${azurerm_user_assigned_identity.wl[k].name}') IS NULL CREATE USER [${azurerm_user_assigned_identity.wl[k].name}] FROM EXTERNAL PROVIDER;"],
      [for r in roles : "IF IS_ROLEMEMBER('${r}', '${azurerm_user_assigned_identity.wl[k].name}') = 0 ALTER ROLE ${r} ADD MEMBER [${azurerm_user_assigned_identity.wl[k].name}];"]
    )],
  ]))
  db_post_migration_sql = join("\n", flatten([
    "-- Run ONCE per database AFTER the migration Job has created dbo.audit_events, as the Entra admin (you). Idempotent.",
    [for k in local.audit_deny_users : "DENY UPDATE, DELETE ON OBJECT::dbo.audit_events TO [${azurerm_user_assigned_identity.wl[k].name}];"],
  ]))
}
