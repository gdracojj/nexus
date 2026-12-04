#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $# -ne 2 ]]; then
  printf 'Uso: %s ARQUIVO_ENV ARQUIVO_BACKUP\n' "$0" >&2
  exit 2
fi

env_file=$(realpath "$1")
backup_file=$(realpath "$2")
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_root=$(cd -- "$script_dir/.." && pwd)

if [[ ! -f "$env_file" || ! -s "$backup_file" ]]; then
  printf 'Informe um arquivo de ambiente existente e um backup não vazio.\n' >&2
  exit 2
fi

compose=(docker compose --project-directory "$repo_root" --env-file "$env_file" -f "$repo_root/compose.yaml")
database_name=$("${compose[@]}" exec -T db printenv POSTGRES_DB | tr -d '\r\n')
printf 'A restauração substituirá objetos do banco "%s".\n' "$database_name"
read -r -p "Digite RESTAURAR $database_name para continuar: " confirmation
if [[ "$confirmation" != "RESTAURAR $database_name" ]]; then
  printf 'Restauração cancelada; o banco não foi alterado.\n' >&2
  exit 1
fi

# O prompt exige confirmação do banco alvo porque --clean remove objetos existentes.
"${compose[@]}" exec -T db sh -c \
  'pg_restore --clean --if-exists --no-owner --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' \
  < "$backup_file"

printf 'Restauração concluída para o banco "%s".\n' "$database_name"
