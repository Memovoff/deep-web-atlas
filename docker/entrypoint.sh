#!/bin/sh
# Container entrypoint: optionally apply Alembic migrations, then exec the command.
set -eu

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
  echo "[entrypoint] applying database migrations: alembic upgrade head"
  alembic -c alembic.ini upgrade head
fi

exec "$@"
