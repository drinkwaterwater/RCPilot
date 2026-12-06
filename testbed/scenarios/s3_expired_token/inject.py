"""s3_expired_token 场景注入：worker 凭据过期 + DB 配额预置高水位。"""
from __future__ import annotations

from testbed.inject import expire_token, set_db_quota, set_db_usage


def apply() -> None:
    """token 置为 5 分钟前过期；配额 120KB、预置 100KB，重试风暴很快写满。"""
    expire_token(expired_ago_s=300)                    # 真实根因：凭据过期 → 401 无限重试
    set_db_quota(120 * 1024)                           # 次生现象舞台：小配额
    set_db_usage(100 * 1024)                           # 预置高水位，retry_log 数十秒内写满
