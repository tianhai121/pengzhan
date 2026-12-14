def meaningful_agt_errors(errors):
    """过滤 AGT 响应中的空字符串和空对象占位，仅保留可诊断的真实错误。"""
    if not errors:
        return []
    candidates = errors if isinstance(errors, (list, tuple)) else [errors]
    meaningful = []
    for error in candidates:
        if isinstance(error, str):
            error = error.strip()
            if error:
                meaningful.append(error)
        elif isinstance(error, dict):
            if any(value not in (None, False, "", [], {}) for value in error.values()):
                meaningful.append(error)
        elif error:
            meaningful.append(error)
    return meaningful
