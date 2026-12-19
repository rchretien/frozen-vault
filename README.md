# FrozenVault

FrozenVault tracks fridge inventory, storage locations, and expiry dates.

## Current apps

- `apps/api`: FastAPI backend and server-rendered web application
- `apps/frontend`: frontend templates and static assets

## Backend development

Serve the backend app directly from the workspace root:

```sh
uv run poe api --dev
```

Run backend tests:

```sh
uv run poe test
```

Run backend linting:

```sh
uv run poe lint
```

If you want to target the backend project explicitly, use:

```sh
uv run --directory apps/api poe lint
```

## Containers

Start the backend container from the workspace root:

```sh
docker compose up app
```

## Raspberry Pi LAN Deployment

The production deployment is intended to run inside the local network only. It uses Nginx as the
reverse proxy, the FastAPI app container, and Supabase PostgreSQL as the persistent database.

Create `.env-prod` from `.env-prod.example` on the Raspberry Pi and fill in the Supabase database
connection values. Do not commit `.env-prod`.

Before deploying, create the photo directory from the Pi checkout. The API container runs as
UID/GID `1000:1000` and needs write access:

```sh
sudo install -d -o 1000 -g 1000 -m 0750 ./data/product-photos
```

Uploaded photos stay in `data/product-photos` on the Pi and survive API container replacement.
Back up this directory alongside the PostgreSQL database and restore them together.

To enable French product label suggestions, set `GEMINI_API_KEY` in `.env-prod` on the Pi
or in the API process environment for local development. When **Analyze label with Gemini**
is checked, the API sends a metadata-free copy of the selected photo to Google Gemini.
Manual entry and photo upload work without a key.

Run database migrations for the configured environment:

```sh
uv run poe migrate
```

Run production migrations through the app container:

```sh
uv run poe migrate-prod
```

Pull the production image and start the production stack. The API container runs migrations on
startup through its production command.

```sh
./scripts/pi-deploy.sh
```

When first deploying photo uploads or label analysis, recreate Nginx to apply the upload limits:

```sh
docker compose --env-file .env-prod -f docker-compose-prod.yml up -d --force-recreate nginx
```

Run a quick post-deploy check for the HTTPS proxy, static assets, and mixed-content URLs:

```sh
./scripts/pi-check.sh
```

The production stack serves the app through Nginx at `/frozen-vault`. Keep the Raspberry Pi behind
your router firewall and do not configure public port forwarding if the app should remain private.

Tailscale is optional. It is a private WireGuard-based VPN that lets your own devices reach the Pi
securely from outside your home network without exposing the app to the public internet.

## Notes

Within the Dev Container this is equivalent to:

```sh
poe api
```
- The backend Python package is `frozen_vault_backend`.
- Backend-specific setup, including PostgreSQL and Alembic instructions, lives in `apps/api/README.md`.
