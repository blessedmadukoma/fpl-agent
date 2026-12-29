#!/bin/sh
set -eu

run() {
    git checkout --quiet --force --detach "$1"
    docker compose -f deploy/compose.yml up --detach --build --wait --wait-timeout 300
}

main() {
    cd "$(dirname "$0")/.."
    failed=.git/failed-deploy
    git fetch --quiet origin main
    old=$(git rev-parse HEAD)
    new=$(git rev-parse origin/main)

    [ "$old" != "$new" ] || exit 0
    [ "$(cat "$failed" 2>/dev/null)" != "$new" ] || exit 0

    if run "$new"; then
        docker image prune --force
        echo "Deployed $new"
    else
        echo "$new" > "$failed"
        run "$old"
        echo "Deploy of $new failed, still on $old" >&2
        exit 1
    fi
}

main
exit
