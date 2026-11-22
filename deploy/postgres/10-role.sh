#!/usr/bin/env bash
# 非可执行挂载脚本会被官方入口 source；子 shell 避免改变父入口的 shell 选项。
(
set -Eeuo pipefail
# 仅由运维首次初始化空数据卷时执行；应用角色不是超级用户且不能建库。
export APP_DB_PASSWORD
APP_DB_PASSWORD="$(cat /run/secrets/db_password)"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\getenv app_password APP_DB_PASSWORD
CREATE ROLE odoo LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'app_password';
CREATE DATABASE pengzhan OWNER odoo TEMPLATE template0 ENCODING 'UTF8';
SQL
unset APP_DB_PASSWORD
)
