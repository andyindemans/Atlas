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

The Calendar, Tasks, Overview and Planner services store their data in the `postgres` service (`compose/compose-core.yaml`). Each service has its own database and login role, with the passwords from `.env`. PostgreSQL publishes no ports and is only reachable from the other containers.

Back up all four databases into one file:
```bash
docker exec postgres pg_dumpall -U postgres --clean --if-exists > atlas-backup.sql
```

Restore such a file over the current data:
```bash
docker stop calendar tasks overview planner
docker exec -i postgres psql -U postgres -q -o /dev/null < atlas-backup.sql
./start.sh
```
The two errors about the role `postgres` (it cannot be dropped and already exists) are expected.
