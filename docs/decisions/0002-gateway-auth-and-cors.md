# Decision record 0002: where tokens are checked, and CORS

**Squad / author:** Platform  
**Status:** accepted

## Context
Every browser call goes through the nginx gateway. The platform service issues JWTs; the other four services must
reject calls without a valid token, and enforce roles. The console also has to work from the Vite dev server
(`localhost:5173`), which is a different origin.

## Options considered
1. Verify the token in the gateway only (nginx `auth_request` to the platform). One place, but the services trust
   anything that reaches them, and every request costs an extra hop.
2. Each service verifies the token itself with the shared `JWT_SECRET` (HS256), and checks roles per endpoint.
3. A separate auth proxy in front of every service.

## Decision
Option 2. The verify-only code is in `services/_template/app/core/security.py` and copied into each service; a service
called directly (tests, other services, a misrouted request) still refuses an anonymous call. Admin passes every role
check. All errors use one envelope `{code, message, request_id}`; the gateway sets `X-Request-ID` and returns the same
envelope (503) when a service is not running. `resolver_timeout 1s` makes that answer arrive in about a second.

CORS: the production console is served by the gateway itself (same origin), so it needs no CORS. Each service adds
`CORSMiddleware` with an allow-list from `CORS_ORIGINS` (default `http://localhost:5173`), no credentials, and only
the methods and headers the API uses.

## Consequences
- Rotating `JWT_SECRET` means restarting all services together.
- A token stays valid until it expires (8 hours); there is no revocation list. Acceptable for the MVP.
