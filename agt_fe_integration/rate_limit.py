"""AGT限流识别和等待时间解析；不发请求、不持久化数据。"""
import math
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


def is_rate_limit(code, message=''):
    """识别结构化429及旧HTTP包装错误，避免把单号或任意数字误认成限流。"""
    codes = re.split(r'[,;|\s]+', str(code or '').strip())
    if any(value in ('429', 'http_429') for value in codes):
        return all(value in ('429', 'http_429') for value in codes)
    return bool(re.search(r'(?:^429\s*:|\b(?:AGT\s+)?HTTP[\s_:]+429\b)', str(message or ''), re.I))


def rate_limit_delay(message='', retry_after=None, now=None):
    """取响应头及葡英等待提示中最长秒数，兼容AGT实际返回的mintutos拼写。"""
    delays = [0]
    header = str(retry_after or '').strip()
    if re.fullmatch(r'\d{1,9}', header):
        delays.append(int(header))
    elif header:
        try:
            until = parsedate_to_datetime(header)
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            delays.append(max(0, math.ceil((until - (now or datetime.now(timezone.utc))).total_seconds())))
        except (ValueError, TypeError, OverflowError):
            pass
    for amount, unit in re.findall(
            r'\b(?:em|in)\s+(\d{1,6}(?:[.,]\d+)?)\s*(mintutos?|minutos?|minutes?|segundos?|seconds?|horas?|hours?)\b',
            str(message or ''), re.I):
        multiplier = 60 if unit.lower().startswith('min') else 3600 if unit.lower().startswith(('hor', 'hour')) else 1
        delays.append(math.ceil(float(amount.replace(',', '.')) * multiplier))
    return max(delays)
