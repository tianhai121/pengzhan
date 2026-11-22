# 默认锁定本次验证的官方 19.0-20261112 镜像；日常模块发布不构建此镜像。
ARG ODOO_BASE=odoo@sha256:03a47921f9eef2c225ded1167fe7828465d2b3177883f30d173bb1c3c792949b
FROM ${ODOO_BASE}
USER root
COPY --from=enterprise --chown=odoo:odoo . /opt/odoo/enterprise/
COPY entrypoint.py /opt/pengzhan/entrypoint.py
RUN test -f /opt/odoo/enterprise/web_enterprise/__manifest__.py \
    && python3 -c "import cbor2, psycopg2; import odoo.release; assert odoo.release.version_info[:2] == (19, 0)"
USER odoo
ENTRYPOINT ["python3", "/opt/pengzhan/entrypoint.py"]
CMD ["odoo"]
