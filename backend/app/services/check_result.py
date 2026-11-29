"""巡检记录领域服务：审核通过后触发跨模块数据流，异常时自动创建故障上报。

联动受理统一走 app.linkage 共用层：
- 正常审核不创建故障，也不登记故障联动回执；
- 异常审核仍按原字段生成故障上报草稿，成功/失败都有联动回执；
- 已审核但故障写入失败时，可凭失败回执从原动作补办（retry_linkage）。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class CheckResultService(BaseModuleService):
    MODULE = "check_result"
    ENTITY = "巡检记录"
    OPERATION_TERM = "审核结果"
    LIST_FIELDS = ["关联任务", "巡检项目", "检查结果", "异常描述", "检查时间", "检查人员", "现场照片", "备注说明"]
    REQUIRED_FIELDS = ["关联任务", "巡检项目", "检查结果"]
    STATUS_ORDER = ["草稿", "待审核", "审核通过", "已整改"]
    ACTION_RULES = {"审核结果": "审核通过", "退回重检": "草稿", "发起整修": "已整改"}
    NEGATIVE_ACTIONS = ["发起整修"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super().run_action(entry_id, action)
        if entry is not None and action == "审核结果":
            successes, failures = self.run_linkages(entry)
            suffix = self.linkage_message(successes, failures)
            if suffix:
                message += f"，{suffix}"
        return entry, message
