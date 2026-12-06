# LibreChat (optional, `LIBRECHAT=1`)

Web UI for LLM interaction at `/librechat/`. Pre-configured with all LiteLLM models and MCP tools. Uses MongoDB for conversation storage.

| Endpoint      | URL                          | Auth                     |
| ------------- | ---------------------------- | ------------------------ |
| Web UI        | `GET /librechat/`            | email/password (own auth)|
| API           | `/librechat/api/*`           | JWT (managed by LibreChat)|

### Authentication

LibreChat has its own email/password authentication, no basic auth (SPAs and basic auth are incompatible due to Authorization header collision). The first registered user automatically becomes admin. After creating your account, set `LIBRECHAT_ALLOW_REGISTRATION=false` in `.env` and restart to lock registration.

### Version and image

Aigate pins LibreChat `v0.8.9` from `ghcr.io/librechat-ai/librechat`. The project moved its images there: the older `ghcr.io/danny-avila/librechat` namespace has no build after `v0.8.8-rc4`.

Three settings in this stack follow from how LibreChat runs here:

- `secureImageLinks: false` in `librechat/librechat.yaml`. Nginx strips the `/librechat` prefix before it proxies, and LibreChat checks image requests against the base path of `DOMAIN_SERVER`. With secure image links on, every `/librechat/images/...` request is refused with 403. With the setting off, uploads are served as static files under unguessable names, as in earlier versions.
- `SCHEDULES_SINGLE_PROCESS=true` on the `librechat` service. Aigate runs one LibreChat replica and no shared stream store, and LibreChat refuses to arm its scheduler (scheduled chats) unless the deployment says so.
- An open-files limit of 64000 on the `librechat-mongodb` service (`ulimits.nofile`, MongoDB's recommended value). LibreChat v0.8.9 creates 76 collections on its first start where v0.8.4 created 29, which leaves MongoDB with about 650 open files instead of about 215. Where Docker starts containers with a soft limit of 1024, MongoDB runs out of file descriptors during index builds and goes down with a segmentation fault.

### Upgrade an existing install from v0.8.4

A new install needs nothing. An install that already has a v0.8.4 database must run LibreChat's index migration once. Until it runs, startup logs `Index build failed` for eight collections and points at `UPGRADING.md`. Chats, logins and uploads keep working in that state, but the new tenant-scoped unique indexes are missing.

```bash
# 1. Back up the database (the archive lands in the MongoDB data directory).
docker compose exec librechat-mongodb mongodump --db librechat --archive=/data/db/librechat-pre-0.8.9.archive

# 2. Stop LibreChat, preview the migration, then apply it. MongoDB stays up.
docker compose stop librechat
docker compose run --rm --no-deps -w /app librechat npm run migrate:tenant-indexes:dry-run
docker compose run --rm --no-deps -w /app librechat npm run migrate:tenant-indexes

# 3. Start LibreChat again and check that the log has no "Index build failed" lines.
docker compose up -d librechat
```

Run these with the same Compose profiles as the stack, for example `COMPOSE_PROFILES=librechat docker compose ...`. The migration builds the new indexes first, then drops only the superseded unique ones. It does not delete documents.

### Code Interpreter

LibreChat `v0.8.7` and later can run code in a sandbox through its [Code Interpreter](https://github.com/ClickHouse/code-interpreter) service. Aigate does not ship that service, and the `execute_code` agent capability stays off. This is separate from the gateway's own `execute_code` MCP tool, which this update does not touch. To try the LibreChat feature, run the Code Interpreter stack next to Aigate, set `LIBRECHAT_CODE_BASEURL` and the `CODEAPI_*` authentication variables on the `librechat` service from `docker-compose.override.yml` (see the Code Interpreter README for the values), and add `execute_code` to the agents `capabilities` in `librechat/librechat.yaml`.

### MCP tools integration

All MCP tools from the LiteLLM aggregated endpoint are available in LibreChat conversations. Connected via streamable-http with `apiKey.source: admin` (bypasses LibreChat's OAuth detection probe). Configuration in `librechat/librechat.yaml`.

### Environment variables

| Variable                              | Default                                  | Description                                  |
| ------------------------------------- | ---------------------------------------- | -------------------------------------------- |
| `LIBRECHAT_DOMAIN_CLIENT`             | `http://librechat:3080/librechat`        | Public URL for client (sets `<base href>`)   |
| `LIBRECHAT_DOMAIN_SERVER`             | `http://librechat:3080/librechat`        | Public URL for server API                    |
| `LIBRECHAT_CREDS_KEY`                 | Unset | Encryption key for stored credentials (64 hex chars) |
| `LIBRECHAT_CREDS_IV`                  | Unset | Encryption IV (32 hex chars)                 |
| `LIBRECHAT_JWT_SECRET`                | Unset | JWT signing secret                           |
| `LIBRECHAT_TITLE_MODEL`               | `groq-gpt-oss-120b`                      | Model for auto-titling conversations         |
| `LIBRECHAT_ALLOW_REGISTRATION`        | `true`                                   | Set to `false` after creating admin account  |
| `LIBRECHAT_ALLOW_EMAIL_LOGIN`         | `true`                                   | Enable email/password login                  |
| `LIBRECHAT_ALLOW_SOCIAL_LOGIN`        | `false`                                  | Enable social login providers                |
| `LIBRECHAT_ALLOW_UNVERIFIED_EMAIL_LOGIN` | `true`                                | Allow login without email verification       |
| `LIBRECHAT_DEBUG_LOGGING`             | `true`                                   | Enable debug-level logging                   |
| `LIBRECHAT_DEBUG_CONSOLE`             | `false`                                  | Log to console (in addition to file)         |
| `LIBRECHAT_MEM_LIMIT`                 | `512m`                                   | LibreChat container memory limit             |
| `LIBRECHAT_MEMSWAP_LIMIT`             | `1g`                                     | LibreChat container memory + swap limit      |
| `LIBRECHAT_CPUS`                      | `1.0`                                    | LibreChat CPU limit                          |
| `LIBRECHAT_MONGO_MEM_LIMIT`           | `512m`                                   | MongoDB container memory limit               |
| `LIBRECHAT_MONGO_MEMSWAP_LIMIT`       | `1g`                                     | MongoDB container memory + swap limit        |
| `LIBRECHAT_MONGO_CPUS`                | `0.5`                                    | MongoDB CPU limit                            |
| `TIMEOUT_LIBRECHAT`                   | `600s`                                   | Nginx proxy timeout                          |
| `LIBRECHAT_MAX_BODY_SIZE`             | `25m`                                    | Max upload size                              |
| `DATA_DIR_LIBRECHAT`                  | `${DATA_DIR}/librechat`                  | Data directory (MongoDB + uploads)           |

---


## Usage

### LibreChat Web UI

Enable with `LIBRECHAT=1` in `.env`. Access at `http://localhost:4000/librechat/`.

### First-time setup

1. Navigate to `http://localhost:4000/librechat/`
2. Register an account. The first user automatically becomes admin
3. Set `LIBRECHAT_ALLOW_REGISTRATION=false` in `.env` and restart (`docker compose restart librechat`) to lock registration

### What's pre-configured

- All LiteLLM models are available in the model selector (auto-fetched)
- All MCP tools (browser, storage, claudebox, image generation, TTS) are connected and available in conversations
- Conversations are stored in MongoDB and persist across restarts
- WebSocket streaming for real-time responses

### Configuration

All settings are customizable via `.env`. See [the LibreChat service page](librechat.md) for the full list of environment variables.

The LibreChat config file at `librechat/librechat.yaml` controls endpoints, MCP servers, and interface settings. Edit it directly for advanced customization (e.g. adding more MCP servers, changing interface options).

---

