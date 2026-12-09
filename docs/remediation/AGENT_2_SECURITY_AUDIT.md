# NIRA SPACE — Agent 2 Security, Auth & API Reliability Audit Report (Wave 1)

- **Agent:** Agent 2 (Security, Auth & API Reliability)
- **Branch:** `feature/remediation-wave-1-h200-foundation`
- **Status:** Remediation Implemented & Unit Verified

---

## 1. Remediated Findings & File Summary

| Finding ID | Severity | File(s) Modified / Created | Remediation Implemented |
|---|---|---|---|
| **SE-02** | P0 | `backend/app/gateway/middleware/rate_limit.py`, `backend/app/gateway/routes/auth.py` | Added `resolve_client_ip(request, settings)` parsing `request.client.host` via `ipaddress.ip_address`. `X-Forwarded-For` is inspected **only** when `request.client.host` falls inside `settings.trusted_proxy_networks` (walking right-to-left to the right-most untrusted hop). Untrusted peers (and non-IP hosts such as `testclient`) ignore `X-Forwarded-For` and key strictly by `request.client.host`. Also applied `resolve_client_ip` in `auth._client_ip`. |
| **SE-14** | P2 | `backend/app/gateway/middleware/rate_limit.py` | Extracted `_prune_stale_buckets` and `_increment_memory` in `RateLimiter`. When Redis raises an exception, `RateLimiter.check()` logs a sanitized warning (exception class only, never Redis URL/password) and uses `_increment_memory()` to prune expired minute buckets instead of leaking memory unboundedly. |
| **SE-03** | P0 | `backend/app/gateway/routes/auth.py` | Expanded `_PRIVILEGED_API_KEY_SCOPES` with `users:*`, `users:read`, `users:write`, `usage:*`, `usage:write`, `admin:*`, `auth:*` (plus prefix checks for `admin:`, `system:`, `users:`). In `create_api_key`, JWT actors remain authorized via `_USER_DEFAULT_SCOPES` + admin checks, while `actor.auth_type == "api_key"` now strictly requires `actor_has_scope(actor, "auth:keys")` and verifies every requested scope against `actor.scopes` (blocking `"*"` unless `"*"` is held by the caller key). Added `api_key_id` to `write_audit_log` for `auth.api_key.create` and `auth.api_key.revoke`. |
| **SE-05** | P1 | `backend/app/gateway/auth/security.py`, `backend/app/gateway/auth/dependencies.py`, `backend/app/gateway/routes/auth.py`, `backend/app/gateway/routes/admin_users.py` | Added optional `session_id: str | None = None` (`sid` claim) to `create_access_token()`, populated by `_issue_session_tokens` (`/register`, `/login`, `/refresh`, `/bootstrap-admin`). `get_current_actor` validates `Session` existence, ownership, `revoked_at is None`, and `expires_at > now` whenever `sid` is present. `refresh_session` now uses `.with_for_update()` on non-SQLite dialects plus an atomic conditional `UPDATE sessions SET revoked_at = :now WHERE id = :id AND revoked_at IS NULL`, invoking `_handle_refresh_reuse` on contention/reuse. `admin_users.update_admin_user` revokes all active `Session` and `ApiKey` rows in the same DB transaction when `is_active=False` or `role` changes. |
| **SE-15** | P2 | `backend/app/gateway/routes/auth.py` | Added constant-time dummy Argon2 `verify_password` execution in `POST /api/v1/auth/login` when `user is None` to mitigate email enumeration timing oracles. |
| **SE-04 / PL-01** | P1 | `backend/app/gateway/middleware/error_handlers.py`, `backend/app/gateway/auth/dependencies.py` | Sanitized `dependencies.py` JWT decode errors to `"Invalid or expired token"` (no `PyJWT` internal string). Created `register_exception_handlers(app)` returning structured JSON `{"detail": ..., "error_type": ..., "request_id": ...}` with `X-Request-ID` header for `StarletteHTTPException`, `RequestValidationError`, `SQLAlchemyError` (`503`), `MinioException`/`Urllib3HTTPError` (`503`), `ConnectionError`/`TimeoutError` (`503`), and generic `Exception` (`500`) without leaking stack traces, SQL strings, or internal URLs. |
| **SE-06** | P1 | `backend/app/gateway/routes/files.py` | Replaced full-buffer `await file.read()` with chunked streaming reads (`_UPLOAD_CHUNK_SIZE = 1 MiB`), aborting immediately with HTTP `413` once cumulative bytes exceed `_MAX_UPLOAD_BYTES` (`100 MiB`). Wrapped `artifacts.upload_file` and `artifacts.read_file_bytes` with explicit storage/MinIO exception handling returning `503` `"Object storage temporarily unavailable"` (preserving `404` on `FileNotFoundError` and MinIO `NoSuchKey`). |

---

## 2. Coordinator Wiring & Integration Notes (Stage D/E)

1. **`main.py` wiring (Coordinator-owned):**
   Call `register_exception_handlers(app)` from `app.gateway.middleware.error_handlers` inside `create_app()` in `backend/app/main.py` to activate global sanitized JSON error handling across all routes.
2. **Pre-existing test expectation conflict with `SE-05` in `backend/tests/unit/test_auth_and_ratelimit.py`:**
   In `test_register_login_refresh_api_keys_and_user_isolation` (`test_auth_and_ratelimit.py:87-117`), line 87 triggers refresh token reuse detection on `user@example.com` (which revokes all active sessions for `user@example.com`), and line 113 then attempts to authenticate as `user@example.com` using `refresh_res.json()["access_token"]` (expecting `404` on `DELETE /api/v1/auth/api-keys/{id}`). Because `SE-05` now revokes access JWTs immediately when their session is revoked by reuse detection, that revoked access token now correctly returns `401 Unauthorized` instead of continuing to authenticate.
   Per strict file ownership, Agent 2 did **not** modify `test_auth_and_ratelimit.py`. The Coordinator should update line 113 in Stage D/E to use `first_public.json()["access_token"]` (or re-login `user@example.com`) for the cross-user `404` isolation check.

---

## 3. Verification Summary

- `ruff check` on all 8 owned Python files (`rate_limit.py`, `error_handlers.py`, `security.py`, `dependencies.py`, `auth.py`, `admin_users.py`, `files.py`, `tests/unit/test_wave1_security.py`): **Passed (`All checks passed!`)**.
- `pytest tests/unit/test_wave1_security.py -v`: **9 passed in 5.47s** (covers `SE-02`, `SE-14`, `SE-03`, `SE-05` logout/reuse/admin-deactivation/role-change/concurrent-refresh/PyJWT-sanitization, `SE-15`, `SE-06`, and `SE-04` JSON envelope + `X-Request-ID`).
- Combined suite (`test_wave1_security.py`, `test_auth_and_ratelimit.py`, `test_security_p1.py`, `test_b2_identity_metering.py`, `test_b3_context_artifacts.py`): **28 passed, 1 failed in 25.25s** (9/9 `test_wave1_security.py`, 4/4 `test_security_p1.py`, 7/7 `test_b2_identity_metering.py`, 6/6 `test_b3_context_artifacts.py`, 2/3 `test_auth_and_ratelimit.py` — the sole failure is `test_register_login_refresh_api_keys_and_user_isolation` line 117 attempting to use `refresh_res.json()['access_token']` *after* line 87 triggered `auth.refresh.reuse_detected`, which `SE-05` now correctly rejects with `401` instead of `404`).
