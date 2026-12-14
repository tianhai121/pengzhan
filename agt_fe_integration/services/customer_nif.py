"""客户税号格式与 Fatima 一致；本地校验不访问网络、不修改凭证。"""
import re

ANONYMOUS_NIFS = ("/", "999999999")
NIF_PATTERN = re.compile(r"(?:999999999|5[0-9]{9}|[0-9]{9}[A-Z]{2}[0-9]{3})\Z")


def normalize_customer_nif(value, country="AO", upload=False):
    """统一客户税号比较格式；原资料不变，仅上传时将斜杠转换为匿名税号。"""
    value = (value or "").strip().upper()
    # 国家不改变客户格式；只有真正的空值使用匿名税号。
    value = value or "999999999"
    if value.startswith("AO"):
        value = value[2:]
    if upload and value == "/":
        value = "999999999"
    return value


def valid_customer_nif(value, country="AO"):
    """统一检查客户企业/个人格式，不设置外国税号豁免，也不联网查验。"""
    if value is not False and value is not None and not isinstance(value, str):
        return False
    value = normalize_customer_nif(value, country)
    if not value or len(value) > 50 or not value.isprintable():
        return False
    return value == "/" or bool(NIF_PATTERN.fullmatch(value))
