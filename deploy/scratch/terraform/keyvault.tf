# CARRIES OVER: the Key Vault and the SuccessFactors signing key exactly as the Track 3 spike proved
# (docs/sf-auth/keyvault_proof.py): RSA 2048, operations sign + verify only, never exported. The app hashes the
# SAML SignedInfo locally and sends only the 32-byte digest to Key Vault's `sign` (successfactors/signing.py).
#
# Authorization is Azure RBAC (no access policies). Exactly ONE workload identity gets a role on the key: goals-web.
# The CronJobs' identities get nothing here, so even a compromised job pod can't sign an assertion (CON18 / G-10).

resource "azurerm_key_vault" "kv" {
  name                       = "kv-goals-${local.suffix}"
  location                   = local.location
  resource_group_name        = local.rg
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  soft_delete_retention_days = 7
  # Scratch only. Alaska's vault: purge protection ON and public network access OFF (private endpoint).
  purge_protection_enabled      = false
  public_network_access_enabled = true
  tags                          = var.tags
}

# The deployer (you) creates the key, so you need Crypto Officer on this vault. You get no sign permission
# through this: goals-web is the only signer. Delete this assignment once the key exists if you want zero standing access.
resource "azurerm_role_assignment" "deployer_crypto_officer" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Crypto Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

# Azure RBAC takes a minute or two to reach Key Vault's data plane; without this the key creation 403s.
resource "time_sleep" "rbac_propagation" {
  depends_on      = [azurerm_role_assignment.deployer_crypto_officer]
  create_duration = "90s"
}

resource "azurerm_key_vault_key" "sf_signing" {
  name         = "sf-saml-signing"
  key_vault_id = azurerm_key_vault.kv.id
  key_type     = "RSA"
  key_size     = 2048
  # Only what the app needs. No encrypt/decrypt/wrap/unwrap. Key Vault never returns the private half of a key
  # created here (export needs an `exportable` HSM key with a release policy; this key has neither).
  key_opts   = ["sign", "verify"]
  tags       = var.tags
  depends_on = [time_sleep.rbac_propagation]
}

# Option "custom": only what the code calls. keys/read returns the PUBLIC key (KeyVaultKey reads it to build the
# public key signxml checks against); keys/sign/action is the remote signature. Nothing else.
resource "azurerm_role_definition" "sign_only" {
  count       = var.sign_role == "custom" ? 1 : 0
  name        = "Goal Coach SF assertion signer (${local.suffix})"
  scope       = data.azurerm_resource_group.rg.id
  description = "Read the public half of, and sign with, the SuccessFactors SAML signing key. Nothing else."
  permissions {
    actions = []
    data_actions = [
      "Microsoft.KeyVault/vaults/keys/read",
      "Microsoft.KeyVault/vaults/keys/sign/action",
    ]
  }
  assignable_scopes = [data.azurerm_resource_group.rg.id]
}

# THE assignment that makes CON18 structural. Scoped to the one key (not the vault), to goals-web only.
resource "azurerm_role_assignment" "web_sign" {
  scope                = azurerm_key_vault_key.sf_signing.resource_versionless_id
  role_definition_name = var.sign_role == "builtin" ? "Key Vault Crypto User" : null
  role_definition_id   = var.sign_role == "custom" ? azurerm_role_definition.sign_only[0].role_definition_resource_id : null
  principal_id         = azurerm_user_assigned_identity.wl["web"].principal_id
  principal_type       = "ServicePrincipal"
}
