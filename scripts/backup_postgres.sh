#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $# -ne 2 ]]; then
  printf 'Uso: %s ARQUIVO_ENV DIRETORIO_BACKUP\n' "$0" >&2
  exit 2
fi

env_file=$(realpath "$1")
backup_dir=$2
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_root=$(cd -- "$script_dir/.." && pwd)

if [[ ! -f "$env_file" ]]; then
  printf 'Arquivo de ambiente não encontrado: %s\n' "$env_file" >&2
  exit 2
fi

mkdir -p -- "$backup_dir"
chmod 700 -- "$backup_dir"
backup_file="$backup_dir/nexus-$(date -u +%Y%m%dT%H%M%SZ).dump"
umask 077

# pg_dump roda dentro do container para evitar instalar cliente PostgreSQL no host.
docker compose \
  --project-directory "$repo_root" \
  --env-file "$env_file" \
  -f "$repo_root/compose.yaml" \
  exec -T db sh -c 'pg_dump --format=custom --username="$POSTGRES_USER" "$POSTGRES_DB"' \
  > "$backup_file"

if [[ ! -s "$backup_file" ]]; then
  rm -f -- "$backup_file"
  printf 'O backup gerado está vazio.\n' >&2
  exit 1
fi

printf 'Backup criado: %s\n' "$backup_file"
