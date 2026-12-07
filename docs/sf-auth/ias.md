# SuccessFactors tokens: IAS principal propagation (Track 1, phase A)

The primary path. The app trades the **signed-in person's IAS token** at IAS and calls SuccessFactors OData with
the result. It holds a private key for **client authentication only**: it can act for a person only while it holds
that person's IAS token, so there is no key that mints a token for an arbitrary employee. (The saml-keyvault
fallback has no such bound: see [README.md](README.md) and R98.) The provider interface, the cache and CON18 are
Track 3's, described there; this file is the IAS side.

## What's built (phase A)

- `successfactors/ias_exchange.py`: the exchange. `POST <IAS tenant>/oauth2/token`, form-encoded:
  `grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer`, `assertion=<the person's id_token>`,
  `resource=urn:sap:identity:application:provider:name:<dependency name>`, `client_id`, and
  `client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer` with `client_assertion` = a **private-key JWT**
  (RS256; `iss` = `sub` = the client, `aud` = the **token endpoint** `<tenant>/oauth2/token`, 60 s, `nbf` = `iat` - 5 s, a fresh `jti`). The key is an unencrypted RSA PEM
  **read from a file** (`SF_IAS_PRIVATE_KEY_PATH`; Key Vault later). **There is no client secret anywhere.** The reply must be
  `token_type` Bearer and the access token **a JWT** (`not-jwt` otherwise: Alaska sets Access Token Format = JWT). The
  cache lifetime is the shorter of `expires_in` and the JWT's `exp`.
- `provider.py`: `IasPrincipalPropagationProvider` (flow `ias`). Gets the person's IAS token for a session from a
  `UserTokenSource`; no token means `no-ias-token`, without calling IAS. Caching is the shared `TokenCache` (user and
  session, min(token, session), dropped on logout, memory only). One extension: `put(..., margin_s)`, because an IAS token
  can live as little as a minute and a fixed 10-minute margin would cache nothing; the IAS provider uses min(10 min, 10% of the lifetime).
- Settings: `SF_TOKEN_FLOW=ias` (no flow is the code's default: live mode requires `SF_TOKEN_FLOW`; the alpha uses saml-keyvault), `SF_IAS_URL`, `SF_IAS_CLIENT_ID`, `SF_IAS_PRIVATE_KEY_PATH`,
  `SF_IAS_DEPENDENCY_NAME`, optional `SF_IAS_KEY_ID`. The ias flow needs none of the SAML settings. Mock mode ignores the flow, as before.
- **CON18:** the key path is a web-identity credential. The cron startup check refuses `SF_IAS_PRIVATE_KEY_PATH`, the provider's constructor
  refuses in a cron-marked process, and `tests/test_sf_ias_provider.py` proves both.
- Telemetry and audit: the exchange's span and the provider-neutral audit row `sf_token_exchange` (outcome, flow, mode, duration, error class), through Track 3's
  `exchange_span()` (`app.sf_mode` = live|mock). New outcomes `not_jwt`, `no_user_token` and `subject_mismatch`.
- **Subject check:** a token is used only if the configured claim equals `session.user_id`, on the input id_token (before IAS is called) and on the result.
- `no-ias-token` is checked before the Goal_ budget is spent, makes no call and isn't retried. The canary test (`test_ias_token_exchange_leaks_no_token_assertion_or_key`) puts the person's IAS
  token, the client assertion, the exchanged token and the private key (PEM, body, DER) through success, a refusal that echoes the request,
  and a transport error, and finds none in spans, logs, stdout, stderr or the audit table.
- `ias_fake.py`: a fake IAS that enforces the shapes above (and authorization code + PKCE). `app/sfpoc` and `npm run sf:poc`:
  see [`backend/app/sfpoc/README.md`](../../backend/app/sfpoc/README.md).

## Not in phase A

- **Live use.** Nothing here calls a real IAS or SuccessFactors. Until sign-in through IAS (phase A2: authorization code + PKCE and a
  backend-for-frontend session, after Alaska confirms the route) the session holds no IAS token, so `ias` in live mode fails
  closed per request with `no-ias-token`. `identity.py` already refuses the demo persona header when SuccessFactors is live.
  `connectors:ping --as` can't use the ias flow for the same reason: run `npm run sf:poc` instead.
- **Refresh tokens and `max_exchange_period`.** An expired exchange needs a fresh IAS token from a new sign-in; not modelled.

## To confirm against a real IAS (the fake only proves we match our own reading)

1. **Does the exchange work from a non-BTP third-party app** with a private-key JWT client, and does IAS take private-key JWT here at all
   (vs X.509 / a client secret, which SAP's examples use)? Algorithm (RS256), `kid` / `x5t` expectations, how the public key is registered.
2. **aud: tenant vs token endpoint.** The client assertion's `aud`. We send the token endpoint URL (the OIDC default) and the fake accepts only that.
   Evidence: SAP's IAS pages we could find (JWT-bearer client, token endpoint for the authorization code flow, Cloud Identity Services claims) give an `aud`
   rule only for the *user's* assertion, not for a private-key-JWT client assertion, and the page bodies could not be fetched for a quote, only search
   excerpts. So this is unconfirmed: if IAS answers `invalid_client`, try the tenant URL (the issuer).
3. **id_token or access_token as the jwt-bearer assertion.** The SuccessFactors API guide (and SAP's worked example) uses the person's **id_token**; SAP KBA 3532791 passes the IAS **access_token**. We don't know which IAS accepts for this exchange. `npm run sf:poc -- --assertion-token id|access` (default `id`) tries each; the subject check reads the user claim from whichever token is the assertion, and the fake accepts either. Settle this on the first run. Related: the assertion's `aud`. SAP's excerpt says,
   for a same-tenant token, it must contain the **requesting application's client id**, so the fake requires exactly that; a separate PKCE test app
   (`[login] client_id`) would then fail the exchange and the login must use the same application. Confirm.
4. **Response shape:** `token_type` casing, `expires_in` present, any `scope`, `refresh_token`, `id_token` in the reply; and whether `expires_in` and the JWT `exp` agree.
5. **Token format and lifetime:** a JWT only with Access Token Format = JWT (we refuse opaque); the observed lifetime (default 60 min, range 1-720)
   and what `max_exchange_period` does; whether a re-exchange needs a fresh sign-in.
6. **Which claim names the SuccessFactors user** (`SF_IAS_USER_CLAIM`, default `login_name`; the fake uses it in both tokens). The app refuses any exchanged token whose
   claim isn't the session's `user_id`, and refuses a session whose id_token doesn't name it. IAS's `sub` is its own user id unless the application's Subject Name
   Identifier is the login name; the value must equal the SuccessFactors `userId` (the PeopleSoft id), or every live exchange is refused (fail closed).
   Also the other **claims of the access token:** `sub` (what identifies the person: IAS user id, email, login name?), `aud`, `azp`, any SuccessFactors-specific claim, and how SuccessFactors maps the IAS user to a `userId`.
7. **Error codes and statuses** for each failure (`sf:poc --expect-refused` records the one for a user outside the pilot group): bad assertion, expired or unknown user, wrong dependency (`invalid_target`?), unknown client, bad client assertion, replay, user outside the pilot group. We repeat only RFC 6749 codes.
8. **`resource`:** that `urn:sap:identity:application:provider:name:<name>` is accepted on the same jwt-bearer request and the dependency name is the right value.
9. **SuccessFactors side:** that the exchanged token is accepted on `/odata/v2/...`; the API permission business users need (ask 5); a refused call's code; that a goal create records the
   person as `modifier` and the audit history shows them; that a field outside the role's permission comes back empty or 403; that a user outside the pilot group is refused.
10. **Goal write fields:** which fields a goal plan requires on create (category, state values, dates), and the byte-vs-character truncation of OData v2 text.
