"""s1_cascade 场景注入：连接池耗尽 + CPU 假象 + 发布标记误导。"""
from __future__ import annotations

import time

from testbed.inject import append_log, set_config, set_cpu_spin


def apply() -> None:
    """先落发布标记，再改连接池配置（时间线可区分），并给 user 制造 CPU 假象。"""
    append_log("order", "RELEASE v2.3.1 发布上线（文案与静态资源更新）")
    time.sleep(1.0)                                    # 配置修改晚于发布标记，留时间线证据
    set_config("order", {"db_pool_size": 2})           # 真实根因：连接池 20 → 2
    set_cpu_spin("user")                               # 红鲱鱼：user CPU 偏高但响应仍快
