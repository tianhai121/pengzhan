#!/usr/bin/env bash
set -Eeuo pipefail
# 证书续期成功后只检查并重载测试 TLS 入口，不重启 Odoo 或其他环境。
docker exec pengzhan-test-tls-nginx-1 nginx -t
docker exec pengzhan-test-tls-nginx-1 nginx -s reload
