> **Sample of the report format.** Produced by `npm run sf:poc -- write-path --fake --write-consent "Lorence Alacar, 2026-12-01, Teams" --extended`: an in-process FAKE, so every name, number, status and the consent line below is invented. Shape only. Regenerate it the same way if the format changes.

# sf:poc `write-path`: 2026-12-02T20:46:00Z

- Mode: **FAKE (in-process, no network)**; token flow `saml-keyvault`; API host `api-poc-fake.mock.invalid`
- Test user (hashed): `h:888096f6cd`; goal plan(s): 7
- Write consent (who, date, channel): **Lorence Alacar, 2026-12-01, Teams**
- **Shape only.** Field names, types, MaxLength, statuses, counts, hashed ids. No tokens, assertions, keys or Authorization headers. Values appear only for goals this run created.

## Steps

| Step | Result | Detail |
|---|---|---|
| signing key | ok | Key Vault key found; the certificate is its public half |
| token | ok | SAML token issued for the configured test user; expires_in 86399 s |
| insert A: ASCII at the limit | ok | goal 1122: description 500 chars/500 bytes and measure 1000 chars/1000 bytes came back byte for byte |
| insert B: accented at the limit | ok | goal 1123: description 500 chars/930 bytes and measure 1000 chars/1885 bytes came back byte for byte |
| limit unit | ok | characters (the accented text, 500 chars / 930 bytes, round-tripped whole: a 500-byte limit would have cut it) |
| validation failure (bad state) | ok | refused as intended: HTTP 400, COE0018 |
| validation failure (over-length) | ok | refused as intended: HTTP 400, COE0021 |
| MERGE | ok | applied and read back |
| UPSERT | ok | applied and read back; per-record status 'OK' (HTTP 200) (upsert can hide a failure behind HTTP 200: the read-back is the proof) |
| $batch probe | ok | HTTP 200, multipart/mixed, 1 part(s) answered 200 (writes inside a batch were not tried) |
| cleanup | ok | every goal this run created is deleted; no goal tagged [sf:poc 960ae04b] is left |

## run marker

```json
"960ae04b"
```

## Exact-length round trips (KBA 3785922)

| label | http_status | sent | goal_id | modifier | returned | description_byte_for_byte | measure_byte_for_byte | description_first_difference_at_byte | measure_first_difference_at_byte | result |
|---|---|---|---|---|---|---|---|---|---|---|
| A: ASCII at the limit | 201 | {'description_chars': 500, 'description_bytes': 500, 'measure_chars': 1000, 'measure_bytes': 1000} | 1122 | noor | {'description_chars': 500, 'description_bytes': 500, 'measure_chars': 1000, 'measure_bytes': 1000} | True | True | None | None | identical |
| B: accented at the limit | 201 | {'description_chars': 500, 'description_bytes': 930, 'measure_chars': 1000, 'measure_bytes': 1885} | 1123 | noor | {'description_chars': 500, 'description_bytes': 930, 'measure_chars': 1000, 'measure_bytes': 1885} | True | True | None | None | identical |

## Does the limit count characters or bytes?

```json
"characters (the accented text, 500 chars / 930 bytes, round-tripped whole: a 500-byte limit would have cut it)"
```

## Validation failures (never an auth failure)

| probe | http_status | result |
|---|---|---|
| invalid state value | 400 | refused: HTTP 400, COE0018 |
| description of 5000 chars | 400 | refused: HTTP 400, COE0021 |

## Extended: Merge, Upsert, $batch

| op | http_status | applied | per_record_status | reply_shape | response_content_type | parts_answered_200 |
|---|---|---|---|---|---|---|
| MERGE | 204 | True |  |  |  |  |
| UPSERT | 200 | True | OK | {'key': 'string', 'status': 'string', 'editStatus': 'string', 'message': 'null', 'index': 'number', 'httpCode': 'number'} |  |  |
| $batch (read-only) | 200 |  |  |  | multipart/mixed | 1 |

## Cleanup

```json
{
  "goals_left_behind": []
}
```

## Goals this run created

```json
[
  {
    "description_sha256": "d47a0d42ef582aee",
    "goal_id": 1122,
    "label": "A: ASCII at the limit",
    "measure_sha256": "e6c5c39652cd41d1",
    "modifier": "noor",
    "plan": 7,
    "userId": "noor"
  },
  {
    "description_sha256": "c90b99a51d69f373",
    "goal_id": 1123,
    "label": "B: accented at the limit",
    "measure_sha256": "c9160c8907757f05",
    "modifier": "noor",
    "plan": 7,
    "userId": "noor"
  }
]
```

## Preview limitations seen (rate-limit, retry, version headers)

- `dataserviceversion: 2.0`
- `x-fake-ratelimit-remaining: 49`

## Calls (Authorization stripped; query values omitted except field lists)

| # | Method | Endpoint | Query | Status | Bytes |
|---|---|---|---|---|---|
| 1 | POST | `/oauth/token` |  | 200 | 97 |
| 2 | POST | `/odata/v2/Goal_7` | $format=json | 201 | 1862 |
| 3 | GET | `/odata/v2/Goal_7(<id>)` | $format=json, $select=id,userId,modifier,name,metric | 200 | 1862 |
| 4 | POST | `/odata/v2/Goal_7` | $format=json | 201 | 3177 |
| 5 | GET | `/odata/v2/Goal_7(<id>)` | $format=json, $select=id,userId,modifier,name,metric | 200 | 3177 |
| 6 | POST | `/odata/v2/Goal_7` | $format=json | 400 | 124 |
| 7 | POST | `/odata/v2/Goal_7` | $format=json | 400 | 124 |
| 8 | POST | `/odata/v2/Goal_7(<id>)` |  | 204 | 0 |
| 9 | GET | `/odata/v2/Goal_7(<id>)` | $format=json, $select=id,userId,modifier,name,metric | 200 | 982 |
| 10 | POST | `/odata/v2/upsert` | $format=json | 200 | 111 |
| 11 | GET | `/odata/v2/Goal_7(<id>)` | $format=json, $select=id,userId,modifier,name,metric | 200 | 982 |
| 12 | POST | `/odata/v2/$batch` |  | 200 | 1099 |
| 13 | DELETE | `/odata/v2/Goal_7(<id>)` |  | 200 | 21 |
| 14 | DELETE | `/odata/v2/Goal_7(<id>)` |  | 200 | 21 |
| 15 | GET | `/odata/v2/Goal_7` | $format=json, $filter=userId eq '<s>', $select=id,name | 200 | 757 |
