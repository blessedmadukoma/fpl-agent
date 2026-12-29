#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
git pull --ff-only
docker compose -f deploy/compose.yml up --detach --build --wait --wait-timeout 180
docker image prune --force
