# Atlas

Docker-compose service environment inspired by my HDS environment, only more streamlined.


# Before starting:
# First make sure Docker is properly installed and configured

## Install docker

### Debian distros

Install the `docker.io` package.
```bash
sudo apt install docker.io
```


### Arch based distros

Install the `docker` package.
``` bash
sudo pacman -S docker
```

---

Start the Docker service and enable it at boot.
```bash
sudo systemctl start docker
sudo systemctl enable docker
```


Add the current user to the docker group
```bash
sudo usermod -a -G docker $USER
```
The effects are only visible after the user logs out and back in again.

---

## Install docker-compose

Download the `docker-compose` service
```bash
sudo curl -L "https://github.com/docker/compose/releases/download/[VERSION]/docker-compose-$(uname -s)-$(uname -m)" -o /usr/local/bin/docker-compose
```

Apply the correct permissions for `docker-compose`.
```bash
sudo chmod +x /usr/local/bin/docker-compose
```

Verify `docker-compose` version.
```bash
docker-compose --version
```


# Data and backups

The Calendar, Tasks, Overview, Planner and Cookbook services, and Keycloak, store their data in the `postgres` service (`compose/compose-core.yaml`). Each service has its own database and login role, with the passwords from `.env`. PostgreSQL publishes no ports and is only reachable from the other containers.

Back up all six databases into one file:
```bash
docker exec postgres pg_dumpall -U postgres --clean --if-exists > atlas-backup.sql
```

Restore such a file over the current data:
```bash
docker stop calendar tasks overview planner cookbook oauth2-proxy keycloak
docker exec -i postgres psql -U postgres -q -o /dev/null < atlas-backup.sql
./start.sh
```
The two errors about the role `postgres` (it cannot be dropped and already exists) are expected.

## Moving Paperless to a new server

Paperless does not use PostgreSQL, so the backup above leaves it out. Its database and search index are in `PAPERLESS_DATA_DIR` and the documents are in `PAPERLESS_MEDIA_DIR` (both set in `scripts/.env`). To move Paperless, use its exporter and importer. They pack the documents, metadata, users, settings and workflows into one zip file. Move the other services with the database backup above.

Before you start:
- Run the same Paperless version on both servers, i.e. the image tag in `compose/compose-documents.yaml`. Do not update Paperless between the export and the import: the importer only warns about a version mismatch, but the import can then fail.
- Each server needs free space of about three times the size of `Storage/Paperless/Media`. The zip is built inside the container, copied out, and unpacked again for the import.
- The zip contains every document, so keep it as safe as the documents themselves. If Paperless fetches mail, add `--passphrase '<passphrase>'` to the export command so the mail account passwords are encrypted in the zip. The import then needs the same `--passphrase`.

### Export on the old server

Make sure `Storage/Paperless/Consume` is empty, because files waiting there are not exported. Do not add documents once the export has started: anything added after it stays on the old server.
```bash
docker exec paperless-ngx document_exporter /usr/src/paperless/export --zip --zip-name paperless-export
docker cp paperless-ngx:/usr/src/paperless/export/paperless-export.zip .
docker exec paperless-ngx rm /usr/src/paperless/export/paperless-export.zip
```
`/usr/src/paperless/export` is not mapped to a folder on the host, so `docker cp` copies the zip out of the container. The last command frees the space the zip took inside the container. Copy `paperless-export.zip` to the new server, for example with `scp`.

### Import on the new server

1. Set up the server as described at the top of this README, with a `.env`. Copying the old server's `.env` is easiest. Run `./start.sh`, wait until `paperless-ngx` is healthy (`docker ps`), and leave `Storage/Paperless/Consume` empty until the import is done.
2. Delete the admin account that Paperless created from `PAPERLESS_ADMIN_USER`. The importer restores the old server's users under their old database IDs. A same-named account with a different ID makes the import fail.
   ```bash
   docker exec -u paperless paperless-ngx python3 manage.py shell -c "from django.contrib.auth.models import User; User.objects.exclude(username__in=['consumer', 'AnonymousUser']).delete()"
   ```
3. Copy the zip into the container, import it, and delete it from the container again:
   ```bash
   docker cp paperless-export.zip paperless-ngx:/usr/src/paperless/export/
   docker exec paperless-ngx document_importer /usr/src/paperless/export/paperless-export.zip
   docker exec paperless-ngx rm /usr/src/paperless/export/paperless-export.zip
   ```
   The importer copies the documents into `Storage/Paperless/Media` and rebuilds the search index. The documents do not go through the consumer again, so OCR and the LLM enrichment are not repeated. If the importer warns about existing users or documents, the Paperless it imported into was not empty.
4. Sign in to Paperless with your account from the old server. Users, passwords and permissions come from the export, so `PAPERLESS_ADMIN_PASSWORD` no longer applies.
5. API tokens are not in the export, so create new ones:
   - In My Profile, generate a token, put it in `PAPERLESS_TOKEN` in `.env`, and run `./start.sh` again. Without this step the LLM enrichment cannot reach Paperless.
   - Give each Paperless app and integration a new token as well (see [Paperless apps](#paperless-apps)).

Keep the old server's `Storage/Paperless` until you have checked the documents on the new server.


# Sign-in

Every service behind Traefik requires a sign-in through Keycloak (`compose/compose-auth.yaml`). oauth2-proxy checks each request for Traefik (the `atlas-auth` middleware): a browser without a session is sent to the Keycloak login page, and the mobile app can send a Keycloak access token instead. Paperless apps use a Paperless API token (see [Paperless apps](#paperless-apps)). If oauth2-proxy is down, Traefik serves nothing rather than serving everything.

## First start

1. Add a DNS record for `KEYCLOAK_HOSTNAME` (e.g. `auth.your-domain.com`), pointing at the same address as `SERVER_DOMAIN`. The wildcard certificate already covers it.
2. Fill in the sign-in values in `.env` (`KEYCLOAK_*`, `OAUTH2_PROXY_*`) and run `./start.sh`. The first start creates the `atlas` realm from `resources/keycloak/atlas-realm.json`; later edits to that file are not applied to an existing realm.
3. From the LAN, open `https://<KEYCLOAK_HOSTNAME>:8443/admin/` and sign in as `KEYCLOAK_ADMIN_USER`. Keycloak marks that account as temporary: in the master realm, add a permanent admin (Users -> Add user, give it the `admin` role), sign in as that one, and delete the temporary account.
4. Switch to the `atlas` realm and add an account per person (Users -> Add user, then Credentials -> Set password, with "Temporary" on). At their first sign-in, each person picks a new password and sets up an authenticator app: a one-time code is required for every account.

Sessions last 30 days at most, and end after 7 days without use. A screen that stays open, like the planner tablet, signs in again about once a month.

## Admin console

Only the `atlas` realm's login and account pages are reachable on port 443. The admin console and the master realm are served on `TRAEFIK_LAN_PORT` (8443), which is published on `SERVER_LAN_IP` only, like the Traefik dashboard (8080) and Dozzle (8081). Forward only 443 (and optionally 80, which just redirects) on the router, never 8080, 8081 or 8443.

From the LAN, `KEYCLOAK_HOSTNAME` has to resolve to `SERVER_LAN_IP`. That is the case while the DNS record points there; once it points at your public address instead, add a local DNS override or a hosts entry for it.

## Signing out and account settings

`https://<SERVER_DOMAIN>/oauth2/sign_out` ends both the Atlas and the Keycloak session. Everyone manages their own password, authenticator and sessions at `https://<KEYCLOAK_HOSTNAME>/realms/atlas/account/`.

## Mobile app

Keycloak has a public client `atlas-mobile` for it: authorization code flow with PKCE (S256), redirect URI `atlas://oauth/callback` (change it in the admin console once the app's scheme is settled). The app calls the same URLs as the browser with `Authorization: Bearer <access token>`, e.g. `https://<SERVER_DOMAIN>/tasks/api/tasks/overview`. An invalid token gets a 403; no token on an `/api/` path gets a 401.

## Paperless apps

Paperless's own apps and integrations (mobile apps, scan-to-Paperless apps, Home Assistant, ...) cannot sign in through Keycloak. They use a Paperless API token instead: sign in to Paperless in the browser, open My Profile and generate an API auth token, then give the app `https://<SERVER_DOMAIN>/paperless` and that token (choose token login, not username and password).

Requests to `/paperless/api/` with `Authorization: Token <token>` skip oauth2-proxy (the `paperless-token` router in `compose/compose-documents.yaml`). Traefik first asks Paperless whether the token is valid and answers a 401 itself if it is not, so nothing reaches Paperless without either an Atlas session or a valid token. Signing in to Paperless with a username and password (`/paperless/api/token/`, Basic auth) still requires an Atlas session, as it would otherwise allow guessing passwords without the one-time code. Generating a new token in My Profile revokes the old one.

The post-consume enrichment (`resources/llm/enrich.py`) is not affected: it calls Paperless, Ollama and the calendar directly on the Docker network, never through Traefik.

## Adding a service

Put `atlas-auth@docker` first in the service's Traefik router middlewares (see the existing services in `compose/compose-services.yaml`). A router without it is reachable by anyone. The only exception is `paperless-token`, which Paperless's token check guards instead (see above).

Do not give the router any `tls` labels. The `https` entrypoint already enables TLS with the Let's Encrypt certificate for every router on it, and Traefik skips those defaults for a router with TLS settings of its own: such a router gets Traefik's self-signed certificate.
