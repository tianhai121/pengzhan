import os


EXPLICIT_TRUE_VALUES = {"1", "true", "yes", "on"}
PRODUCTION_ENABLE_VARIABLE = "PENGZHAN_AGT_UPLOAD_ENABLED"


def evaluate_environment_gate(runtime_environment, environ=None, *, invoice_upload=False):
    """非 production 实例默认用于测试；HML 无需开关，PRD 仍须正式实例及显式放行。"""
    environment = os.environ if environ is None else environ
    if runtime_environment == "production" and environment.get("ODOO_ENV") != "production":
        return False, "instance_not_production"
    production_enabled = (
        environment.get(PRODUCTION_ENABLE_VARIABLE) or ""
    ).strip().lower() in EXPLICIT_TRUE_VALUES
    if runtime_environment == "production":
        return (True, False) if production_enabled else (False, "production_disabled")
    if runtime_environment == "test":
        return True, False
    return False, "environment_invalid"
