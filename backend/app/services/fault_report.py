"""故障上报领域服务：确认故障后自动生成维修派单，并受理巡检侧的联动/补录。

来源核对与去重规则：
- 主管手工登记时可携带同次巡检记录 ID，服务核对设备与巡检来源一致，
  并写入「手工补录」联动回执；已有联动成功回执的同次巡检不得重复补录；
- 确认故障时按巡检来源去重：同一巡检来源最多一张故障单进入「已确认」
  （正式故障）并继续派单，重复确认直接拒绝；无巡检来源的故障不受影响；
- 确认后的维修派单联动同样走共用受理层，成功/失败以联动回执为准。
"""
from __future__ import annotations

from typing import Any

from app.linkage import (
    RECEIPT_RECOVERED,
    RECEIPT_SUCCESS,
    find_auto_receipt,
    list_receipts,
    register_manual_receipt,
)
from app.services.base import BaseModuleService
from app.store import store

FAULT_FLOW = "check_result_to_fault_report"
REPAIR_FLOW = "fault_to_repair_order"


class FaultReportService(BaseModuleService):
    MODULE = "fault_report"
    ENTITY = "故障单"
    OPERATION_TERM = "确认故障"
    LIST_FIELDS = ["故障设备", "故障现象", "发现时间", "上报人员", "故障等级", "影响范围", "紧急程度", "备注说明"]
    REQUIRED_FIELDS = ["故障设备", "故障现象", "发现时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已修复"]
    ACTION_RULES = {"确认故障": "已确认", "升级等级": "待确认", "标记修复": "已修复"}
    NEGATIVE_ACTIONS = ["升级等级"]

    # ------------------------------------------------------------------
    # 手工登记：核对同次巡检来源与已有联动回执
    # ------------------------------------------------------------------

    def create_manual_entry(
        self, values: dict[str, Any], check_result_id: int
    ) -> tuple[dict[str, Any] | None, str]:
        """主管从故障上报手工登记同次巡检的故障，并登记手工补录回执。"""
        check = store.find("check_result", int(check_result_id))
        if check is None:
            return None, f"巡检记录 {check_result_id} 不存在，无法核对同次巡检来源"
        if check.get("status") != "审核通过":
            return None, f"巡检记录 {check_result_id} 尚未审核通过，不能登记同次故障"

        device = str(values.get("故障设备", "")).strip()
        check_device = str(check.get("关联任务", "")).strip()
        if not device or device != check_device:
            return None, (
                f"手工登记设备「{device}」与巡检记录 {check_result_id} 的"
                f"设备「{check_device}」不一致，拒绝登记")

        auto_receipt = find_auto_receipt(FAULT_FLOW, "check_result",
                                         int(check_result_id))
        if auto_receipt is None:
            return None, (
                f"巡检记录 {check_result_id} 没有异常联动回执，"
                "不能按同次巡检补录；普通登记请直接登记故障单")
        if auto_receipt.get("status") in (RECEIPT_SUCCESS, RECEIPT_RECOVERED):
            return None, (
                f"巡检记录 {check_result_id} 的故障联动已成功"
                f"（故障单#{auto_receipt.get('target_id')}），不能重复手工登记")

        entry, missing = self.create_entry(values)
        if missing:
            return None, f"缺少必填字段：{'、'.join(missing)}"

        register_manual_receipt(
            FAULT_FLOW,
            "check_result",
            int(check_result_id),
            self.MODULE,
            int(entry["id"]),
            detail=(
                f"主管手工补录：巡检记录{check_result_id}原联动失败"
                f"（{auto_receipt.get('error', '未知原因')}），"
                f"登记故障单#{entry['id']}"),
        )
        return entry, ""

    # ------------------------------------------------------------------
    # 来源追查：故障单 -> 同次巡检记录
    # ------------------------------------------------------------------

    @staticmethod
    def source_check_result_id(fault_id: int) -> int | None:
        """返回故障单对应的巡检记录 ID（自动联动或手工补录回执均可）。"""
        for receipt in list_receipts(flow_key=FAULT_FLOW,
                                     target_module="fault_report",
                                     target_id=int(fault_id)):
            return int(receipt["source_id"])
        return None

    def _confirmed_fault_for_source(self, check_result_id: int,
                                    exclude_fault_id: int) -> dict[str, Any] | None:
        """同一巡检来源下已进入正式状态（已确认/已修复）的其他故障单。"""
        for receipt in list_receipts(flow_key=FAULT_FLOW,
                                     source_module="check_result",
                                     source_id=int(check_result_id)):
            target_id = receipt.get("target_id")
            if target_id is None or int(target_id) == int(exclude_fault_id):
                continue
            target = store.find(self.MODULE, int(target_id))
            if target is not None and target.get("status") in ("已确认", "已修复"):
                return target
        return None

    # ------------------------------------------------------------------
    # 确认故障：先做同次巡检去重，再走既有状态流转和维修草稿联动
    # ------------------------------------------------------------------

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "确认故障":
            source_id = self.source_check_result_id(entry_id)
            if source_id is not None:
                duplicate = self._confirmed_fault_for_source(source_id, entry_id)
                if duplicate is not None:
                    return None, (
                        f"同一次巡检（巡检记录{source_id}）已有正式故障单"
                        f"#{duplicate.get('id')}处于「{duplicate.get('status')}」，"
                        "最多一张正式故障可继续派单，本次确认被拒绝")

        entry, message = super().run_action(entry_id, action)
        if entry is not None and action == "确认故障":
            successes, failures = self.run_linkages(entry)
            suffix = self.linkage_message(successes, failures)
            if suffix:
                message += f"，{suffix}"
        return entry, message
