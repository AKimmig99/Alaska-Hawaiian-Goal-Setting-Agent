# SuccessFactors tokens: the provider interface and the Key Vault-signed SAML fallback (Track 3)

> **This fallback does not fix R98.** Key Vault makes the signing key non-exportable, but the app's
> identity can still ask Key Vault to sign an assertion for **any** user. It moves the key; it
> doesn't bound it. The only bound is SuccessFactors' **Bind to Users** with the pilot's IDs,
> configured by Alaska. Never present Key Vault signing to Kerry Bremer as the answer to R98.
> The primary path (Track 1, IAS principal propagation) is the one that holds no key able to mint a
> token for an arbitrary person.

This is a switched-off fallback behind the same interface as Track 1. Mock mode stays the default.

## The interface

`SuccessFactorsTokenProvider.get_token(session) -> per-user access token`
(`backend/app/connectors/successfactors/provider.py`). There is no technical-user path (CON18).

| `SF_TOKEN_FLOW` | Provider | State |
| --- | --- | --- |
| `ias` | `IasPrincipalPropagationProvider` | Track 1 phase A: exchanges the session's IAS token at IAS with a private-key JWT ([`docs/sf-auth/ias.md`](ias.md)). Live needs `SF_IAS_*`; until sign-in through IAS exists (phase A2) no session holds an IAS token, so a live read fails closed with `no-ias-token`. |
| `saml-keyvault` | `SamlBearerProvider` (`token.py`) | Built here. |

Mock mode (the default for the whole connector) ignores the flow: the in-process fake verifies the
real signer's assertion, signed with a throwaway in-memory key.

**Cache** (the same for every provider): keyed by user id **and** session id; lifetime capped at
min(token expiry, session expiry); dropped on logout or session end (`end_session`); in memory in
one process only, never shared, persisted or logged. A test proves a second user's session never
gets the first user's token. Until sign-in (LLD-01) exists, the demo's identity is stubbed, so each
persona gets a fixed stub session (`SfSession.stub`, id `stub-<user>`, TODO for LLD-01). It is mock-only:
`SuccessFactorsAccess.client` refuses it when live (tested), so it can't survive into the SSO wiring. Nothing calls `end_session` yet because there
is no logout route.

**CON18.** The refresh job (cron) can never build a provider:

- `refresh.main()` calls `con18.startup_check_cron()` first. It refuses to start if a token
  credential setting (`SF_KEYVAULT_KEY_ID`; phase A adds its own to `con18.CREDENTIAL_ENV`) is set or
  any SuccessFactors module is loaded, and it marks the process so any provider constructor refuses.
- Tests: the refresh entrypoint imports no `successfactors` or `azure` code; after the check, building
  a provider raises; only `successfactors/web.py` constructs providers.
- **Deployment rule: the Key Vault Crypto User role goes only to the web workload identity**, never to
  the CronJobs' identity. The code check is a second line behind that.

## How the assertion is built and signed

`SamlBearerProvider` follows SAP's "Generating a SAML Assertion": NameID = the SuccessFactors user
ID; Recipient = `https://<api-server>/oauth/token`; a non-empty Audience; a bearer
SubjectConfirmation; valid for at most 10 minutes (we use 5 plus 1 minute of clock skew); the
`api_key` attribute; an Issuer. It POSTs `grant_type=urn:ietf:params:oauth:grant-type:saml2-bearer`,
`company_id`, `client_id`, `assertion` (base64) to `/oauth/token`. `/oauth/idp` is never used.

**Signing uses a library** (`signing.py`), not hand-built XML-DSig:

- **signxml's official remote-key extension point.** signxml 5.3.0 (pinned) has
  `ExternalSigningKey(public_key, signer)`: `XMLSigner.sign(key=...)` builds and canonicalizes
  SignedInfo, then calls our callback with `SigningRequest(data, signature_algorithm)`. The callback
  (`RemoteRsaSha256Key`) refuses anything but rsa-sha256, hashes `data` locally with SHA-256 and sends
  only the 32-byte digest to `CryptographyClient.sign(RS256, digest)` (`azure-keyvault-keys`,
  `DefaultAzureCredential`); signxml verifies the returned signature against the public key. There is
  no `cryptography` `RSAPrivateKey` subclass: that ABC breaks at construction whenever cryptography adds
  an abstract method. No python-xmlsec fallback was needed.
- Enveloped signature, exclusive c14n, SHA-256 digest, **rsa-sha256**. KeyInfo carries the public
  certificate. SHA-1 is impossible: `sign_assertion` has no algorithm parameter, and the adapters
  the callback refuses every method but rsa-sha256 (test included).
- `LocalTestSigner` is for unit tests and refuses to load unless pytest is running.
- `self_signed_certificate(key, cn)` makes the public certificate for the Key Vault key using one
  `sign` call, so only Key Vault Crypto Officer (create the key) and Crypto User (sign) are needed.

## No secrets or assertions in logs

Nothing in this path logs. A token exchange emits one span, `sf.token_exchange`, with only
`app.sf_flow`, `app.sf_mode`, `app.token_outcome` (issued, refused, unavailable, no_token, signing_error),
`app.duration_ms` and `error.type` (the class name), all on `allowlist.yaml`. The canary test
(`test_sf_token_exchange_leaks_no_assertion_signature_or_token`) puts the assertion XML, its base64,
its SignatureValue and the tokens through success, refusal and transport-error paths and finds none
of them in spans, logs, stdout or stderr. Each exchange (not a cache hit) also writes one fail-open audit row, `sf_token_exchange`, through
the single `audit.emit()` path (the span is the host: `telemetry.span(..., audit="sf_token_exchange",
audit_on_error=True)`). It is provider-neutral, so the IAS provider reuses it. Attributes, all on
`allowlist.yaml`: `app.sf_flow` (`ias` | `saml-keyvault`), `app.sf_mode` (`mock` | `live`: demo rows are marked, and still written so the audit path stays tested), `app.token_outcome`, `app.duration_ms`,
`error.type` (class name, on failure). No user id, session id, token or assertion. The canary test
checks every column of the audit table too.

## Settings

`SF_TOKEN_FLOW`, `SF_KEYVAULT_KEY_ID` (the key's full id with version), `SF_SAML_CERT_PATH` (the
public certificate; startup refuses if it isn't the key's public half), plus the existing `SF_*`.
`SF_SAML_PRIVATE_KEY_PATH` is gone: a private key file on disk is what this fallback replaces.

## `connectors:ping --as <userId>` mints a token for any user ID you type

With `SF_TOKEN_FLOW=saml-keyvault`, `npm run connectors:ping -- --as <userId>` signs an assertion for
whatever user ID is typed. That is R66 by design (the same property as R98): **run it only against the
preview tenant**, and note that **anyone holding the Key Vault Crypto User role can do the same**,
with or without this tool. Bind to Users is the only bound.

## Still open: the real acceptance test

Passing xmlsec1 doesn't prove SuccessFactors accepts the assertion. Done means **one token from the
Rizing preview tenant**, which needs Alaska to register our certificate on an OAuth client:

1. Create the Key Vault key (RSA 2048, sign) and note its full key id (with version).
2. Make the public certificate from it (`self_signed_certificate`, a few lines in `docs/sf-auth/keyvault_proof.py`), or have Alaska's CA
   sign a CSR. Send Alaska **only the public certificate**.
3. Alaska registers an OAuth client in SuccessFactors (Admin Center > Manage OAuth2 Client
   Applications), with that certificate, and sends us its **API key** (`SF_CLIENT_ID`).
4. Alaska confirms the **Issuer** and **Audience** values SuccessFactors expects (SAP's guide
   contradicts itself on both, p.26-27 vs p.259) and the `company_id`, API server host.
5. Alaska turns on Bind to Users with the pilot's IDs (the only bound on this fallback), and
   grants the pilot users the API login permission.
6. Set `SF_MODE=live`, `SF_TOKEN_FLOW=saml-keyvault`, `SF_KEYVAULT_KEY_ID`, `SF_SAML_CERT_PATH`,
   `SF_SAML_ISSUER`, `SF_SAML_AUDIENCE`, run with a Key Vault Crypto User identity for one pilot
   user. Record the result: one token for one user, and a refusal for a user outside the pilot.

## Real Key Vault proof

**Key Vault's RS256 contract is the only part of the path not exercised here.** Rakesh's separate proof
covers it if he used `sign(RS256, digest)`; that is being confirmed with Alexander (pending
confirmation). The unit contract test asserts our side: Key Vault receives exactly
SHA-256(c14n(SignedInfo)), 32 bytes, algorithm RS256.

**Status.** This PR's own real-Key-Vault proof was **blocked by the subscription's required-tag
policy**: in `qa-eus-subxn-iglab-001`, `az group create` was denied (`RequestDisallowedByPolicy`:
RequireApplication, RequireApplicationOwner, RequireEnvironment, RequireIAC, RequireProvisionedBy,
RequireTier). Nothing was created; see `keyvault-proof-log.txt`. Key Vault signing was **confirmed
separately in Rakesh's experiment, per Alexander, 2026-11-24**. This branch's adapter itself was
verified in xmlsec1 with `LocalTestSigner` only (and in unit tests with a fake `CryptographyClient`),
not against a real vault.

To rerun later in a compliant resource group, `docs/sf-auth/keyvault_proof.py` makes a throwaway
vault, signs, verifies with xmlsec1, shows the key can't be exported, and always cleans up. It
creates its own resource group, so it needs the required tags added to its `az group create` call
(and `az keyvault create`), or a pre-compliant group to be used instead.

## Costed fallbacks, in case Python can't do this cleanly

Python can sign (the adapter works), so these aren't needed on the evidence so far. Costed without
a recommendation (Kristian's call):

| | A small .NET signing service called by the Python backend | Port the backend to .NET |
| --- | --- | --- |
| Effort | About 1 to 2 weeks: a minimal service (sign endpoint), its own deployment, auth between the services, tests. | Months: every router, the coach, the connectors, telemetry and 470 tests are Python. |
| Risk | A new network hop that can sign for any user is a bigger R98 surface than a library call; extra service to secure and run. | Regression and schedule risk across the whole product; no gain for this problem. |

(Estimates are rough and unvalidated.)
