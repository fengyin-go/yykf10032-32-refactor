"""联动受理、失败追查与再办理回归测试。

覆盖场景：滚筒裂纹巡检审核成功但故障写入失败 → 主管手工补录同次异常 →
巡检人员从原回执补做 → 再办理确认故障，同次巡检最多一张正式故障派单。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import linkage
from app.schemas import EntryPayload
from app.seed import SEED_ROWS
from app.services import service_for
from app.store import store

FAULT_FLOW = "check_result_to_fault_report"
TASK_FLOW = "check_result_to_patrol_task"
REPAIR_FLOW = "fault_to_repair_order"


def _reset():
    """重置数据仓库与故障注入闸门。"""
    store._tables = {
        name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()
    }
    linkage.reset_failures()


def _crack_check_values() -> dict[str, str]:
    return {
        "关联任务": "EQUI-0007",
        "巡检项目": "输送带滚筒裂纹",
        "检查结果": "异常",
        "异常描述": "滚筒表面发现裂纹",
        "检查时间": "2026-09-25",
        "检查人员": "李四",
        "现场照片": "IMG-CRACK.jpg",
        "备注说明": "滚筒裂纹待处理",
    }


def _manual_fault_values() -> dict[str, str]:
    return {
        "故障设备": "EQUI-0007",
        "故障现象": "输送带滚筒裂纹",
        "发现时间": "2026-09-25",
        "上报人员": "主管王",
        "故障等级": "严重",
        "影响范围": "G区包装线",
        "紧急程度": "紧急",
        "备注说明": "手工登记同次巡检异常",
    }


class TestReviewAcceptanceAndReceipts:
    """巡检审核受理：正常不建故障、异常建草稿、失败留回执。"""

    def test_normal_review_creates_no_fault_and_no_fault_receipt(self):
        _reset()
        svc = service_for("check_result")
        entry, msg = svc.run_action(3, "审核结果")  # seed id=3 正常
        assert entry is not None and entry["status"] == "审核通过"
        assert len(store.rows("fault_report")) == 8
        assert linkage.list_receipts(flow_key=FAULT_FLOW) == []

    def test_abnormal_review_creates_original_field_draft_with_receipt(self):
        _reset()
        svc = service_for("check_result")
        entry, msg = svc.run_action(5, "审核结果")  # seed id=5 异常
        assert entry["status"] == "审核通过"
        fault = store.rows("fault_report")[-1]
        # 原有字段与数据流产物保持不变
        assert fault["status"] == "草稿"
        assert fault["故障等级"] == "一般"
        assert fault["故障现象"].startswith("巡检发现异常：")
        receipt = linkage.find_auto_receipt(FAULT_FLOW, "check_result", 5)
        assert receipt is not None
        assert receipt["status"] == linkage.RECEIPT_SUCCESS
        assert receipt["origin"] == linkage.ORIGIN_AUTO
        assert receipt["target_id"] == fault["id"]

    def test_failed_linkage_first_time_must_not_report_success(self):
        """审核本身成功、故障写入失败：提示不得谎报联动成功，回执记失败。"""
        _reset()
        svc = service_for("check_result")
        check, _ = svc.create_entry(_crack_check_values())
        cid = check["id"]

        linkage.arm_next_failure(FAULT_FLOW, "故障单写入通道异常")
        entry, msg = svc.run_action(cid, "审核结果")

        # 动作本身成功
        assert entry["status"] == "审核通过"
        # 第一次不能报告联动成功
        assert "已联动触发" not in msg
        assert "联动失败" in msg and "补办" in msg
        # 没有故障单落地
        assert len(store.rows("fault_report")) == 8
        receipt = linkage.find_auto_receipt(FAULT_FLOW, "check_result", cid)
        assert receipt["status"] == linkage.RECEIPT_FAILED
        assert "故障单写入通道异常" in receipt["error"]

    def test_other_flow_still_succeeds_when_one_flow_fails(self):
        """同动作的另一条联动不受失败影响，按实际回执各自记录。"""
        _reset()
        svc = service_for("check_result")
        check, _ = svc.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "下游异常")
        svc.run_action(cid, "审核结果")
        # EQUI-0007 没有巡检中任务，任务流不适用 → 无回执；故障流失败回执存在
        assert linkage.find_auto_receipt(FAULT_FLOW, "check_result", cid)["status"] == "失败"
        assert linkage.find_auto_receipt(TASK_FLOW, "check_result", cid) is None


class TestManualRegistrationSourceCheck:
    """主管手工补录：核对已有联动回执与手工登记是否指向同次巡检。"""

    def test_manual_entry_requires_failed_receipt_and_matching_device(self):
        _reset()
        cr = service_for("check_result")
        fr = service_for("fault_report")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "写入失败")
        cr.run_action(cid, "审核结果")

        # 设备不一致拒绝登记
        bad, err = fr.create_manual_entry(
            {**_manual_fault_values(), "故障设备": "EQUI-0001"}, cid)
        assert bad is None and "不一致" in err
        assert len(store.rows("fault_report")) == 8

        # 同设备同次巡检登记成功
        manual, err = fr.create_manual_entry(_manual_fault_values(), cid)
        assert manual is not None and err == ""
        manual_receipt = linkage.find_manual_receipt(FAULT_FLOW, "check_result", cid)
        assert manual_receipt is not None
        assert manual_receipt["origin"] == linkage.ORIGIN_MANUAL
        assert manual_receipt["status"] == linkage.RECEIPT_SUCCESS
        assert manual_receipt["target_id"] == manual["id"]

    def test_manual_entry_rejected_without_or_after_successful_receipt(self):
        _reset()
        cr = service_for("check_result")
        fr = service_for("fault_report")
        # 未审核的巡检不能按同次补录
        check, _ = cr.create_entry(_crack_check_values())
        none_entry, err = fr.create_manual_entry(_manual_fault_values(), check["id"])
        assert none_entry is None and "尚未审核通过" in err

        # 审核通过但没有异常联动回执（正常审核）也不能按同次补录
        cr.run_action(3, "审核结果")
        no_receipt, err = fr.create_manual_entry(
            {**_manual_fault_values(), "故障设备": "EQUI-0003"}, 3)
        assert no_receipt is None and "没有异常联动回执" in err

        # 已成功联动的同次巡检不得重复手工登记
        svc5 = service_for("check_result")
        svc5.run_action(5, "审核结果")
        dup, err = fr.create_manual_entry(
            {**_manual_fault_values(), "故障设备": "EQUI-0006"}, 5)
        assert dup is None and "已成功" in err

    def test_manual_entry_rejects_unreviewed_check(self):
        _reset()
        fr = service_for("fault_report")
        entry, err = fr.create_manual_entry(_manual_fault_values(), 2)  # seed 待审核
        assert entry is None and "尚未审核通过" in err


class TestRetryFromOriginalAction:
    """已审核但故障写入失败：从原动作补办。"""

    def test_retry_adopts_manual_fault_without_creating_second_one(self):
        _reset()
        cr = service_for("check_result")
        fr = service_for("fault_report")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "写入失败")
        cr.run_action(cid, "审核结果")

        manual, _ = fr.create_manual_entry(_manual_fault_values(), cid)
        before = len(store.rows("fault_report"))

        receipt, msg = cr.retry_linkage(cid, FAULT_FLOW)
        assert receipt["status"] == linkage.RECEIPT_RECOVERED
        assert receipt["target_id"] == manual["id"]
        assert "手工补录" in receipt["recovery"]
        # 沿用手工单，不再产生新故障
        assert len(store.rows("fault_report")) == before

        # 再次补办幂等
        again, again_msg = cr.retry_linkage(cid, FAULT_FLOW)
        assert again["status"] == linkage.RECEIPT_RECOVERED
        assert "无需补办" in again_msg

    def test_retry_without_manual_retriggers_flow_with_original_fields(self):
        _reset()
        cr = service_for("check_result")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "临时故障")
        cr.run_action(cid, "审核结果")
        assert len(store.rows("fault_report")) == 8

        receipt, msg = cr.retry_linkage(cid, FAULT_FLOW)
        assert receipt["status"] == linkage.RECEIPT_RECOVERED
        assert receipt["origin"] == linkage.ORIGIN_AUTO
        fault = store.find("fault_report", receipt["target_id"])
        # 再办理仍按既有数据流规则生成原字段草稿（故障设备沿用巡检项目）
        assert fault["status"] == "草稿"
        assert fault["故障设备"] == "输送带滚筒裂纹"
        assert fault["故障现象"] == "巡检发现异常：滚筒表面发现裂纹"
        assert fault["故障等级"] == "一般"
        assert fault["备注说明"] == f"由巡检记录 {cid} 审核通过后自动生成"

    def test_retry_without_receipt_is_rejected(self):
        _reset()
        cr = service_for("check_result")
        receipt, msg = cr.retry_linkage(3, FAULT_FLOW)  # 正常审核无回执
        assert receipt is None and "没有可补办的联动回执" in msg

    def test_rerun_original_action_after_manual_entry_adopts_manual_fault(self):
        """不走补办入口、直接重放原审核动作时，也必须沿用手工单，不得重复建单。"""
        _reset()
        cr = service_for("check_result")
        fr = service_for("fault_report")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "写入失败")
        cr.run_action(cid, "审核结果")
        manual, _ = fr.create_manual_entry(_manual_fault_values(), cid)
        before = len(store.rows("fault_report"))

        # 再次对同一条巡检记录执行审核结果动作
        entry, msg = cr.run_action(cid, "审核结果")
        assert entry["status"] == "审核通过"
        assert len(store.rows("fault_report")) == before
        receipt = linkage.find_auto_receipt(FAULT_FLOW, "check_result", cid)
        assert receipt["status"] == linkage.RECEIPT_RECOVERED
        assert receipt["target_id"] == manual["id"]

    def test_retry_failure_again_updates_receipt_reason(self):
        _reset()
        cr = service_for("check_result")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "第一次失败")
        cr.run_action(cid, "审核结果")
        # 补办时再次失败
        linkage.arm_next_failure(FAULT_FLOW, "第二次仍失败")
        receipt, msg = cr.retry_linkage(cid, FAULT_FLOW)
        assert receipt is None
        assert "补办失败" in msg
        stored = linkage.find_auto_receipt(FAULT_FLOW, "check_result", cid)
        assert stored["status"] == linkage.RECEIPT_FAILED
        assert "第二次仍失败" in stored["error"]
        assert stored["attempts"] == 2


class TestConfirmFaultDedupAndRepair:
    """确认故障：同次巡检最多一张正式故障继续派单，维修草稿规则不变。"""

    def _recovered_scenario(self):
        cr = service_for("check_result")
        fr = service_for("fault_report")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "写入失败")
        cr.run_action(cid, "审核结果")
        manual, _ = fr.create_manual_entry(_manual_fault_values(), cid)
        cr.retry_linkage(cid, FAULT_FLOW)
        return cid, manual

    def test_confirm_manual_fault_creates_repair_draft(self):
        _reset()
        cid, manual = self._recovered_scenario()
        fr = service_for("fault_report")
        entry, msg = fr.run_action(manual["id"], "确认故障")
        assert entry["status"] == "已确认"
        repairs = [r for r in store.rows("repair_order")
                   if r["关联故障"] == "EQUI-0007" and r["status"] == "草稿"]
        assert len(repairs) == 1  # 最多一张正式故障继续派单
        receipt = linkage.list_receipts(flow_key=REPAIR_FLOW,
                                        source_id=manual["id"])[0]
        assert receipt["status"] == linkage.RECEIPT_SUCCESS
        assert receipt["target_id"] == repairs[0]["id"]

    def test_second_fault_same_source_cannot_be_confirmed(self):
        _reset()
        cid, manual = self._recovered_scenario()
        fr = service_for("fault_report")
        fr.run_action(manual["id"], "确认故障")

        # 同来源再出现一张故障（模拟重复补录），确认必须被拒绝
        dup, _ = fr.create_entry({**_manual_fault_values(), "故障现象": "重复单"})
        linkage.register_manual_receipt(
            FAULT_FLOW, "check_result", cid, "fault_report", dup["id"],
            detail="测试重复来源")
        result, msg = fr.run_action(dup["id"], "确认故障")
        assert result is None
        assert "最多一张正式故障" in msg
        assert dup["status"] == "草稿"
        # 被拒绝的确认不得再产生维修单（只统计本次场景新建的草稿）
        new_repairs = [r for r in store.rows("repair_order")
                       if r["关联故障"] == "EQUI-0007" and r["status"] == "草稿"
                       and r["备注说明"].startswith("由故障上报")]
        assert len(new_repairs) == 1

    def test_unrelated_fault_confirms_as_before(self):
        """另外一张不相关的故障仍可照常确认并派单。"""
        _reset()
        self._recovered_scenario()
        fr = service_for("fault_report")
        entry, msg = fr.run_action(2, "确认故障")  # seed EQUI-0002
        assert entry["status"] == "已确认"
        assert "已联动触发" in msg

    def test_repair_linkage_failure_uses_real_receipt_and_can_retry(self):
        _reset()
        fr = service_for("fault_report")
        linkage.arm_next_failure(REPAIR_FLOW, "维修单写入失败")
        entry, msg = fr.run_action(2, "确认故障")
        assert entry["status"] == "已确认"  # 确认本身成功
        assert "已联动触发" not in msg and "联动失败" in msg
        receipt = linkage.find_auto_receipt(REPAIR_FLOW, "fault_report", 2)
        assert receipt["status"] == linkage.RECEIPT_FAILED
        # 再办理确认故障的维修联动
        retried, retry_msg = fr.retry_linkage(2, REPAIR_FLOW)
        assert retried["status"] == linkage.RECEIPT_RECOVERED
        assert store.find("repair_order", retried["target_id"])["status"] == "草稿"


class TestSourceRecordingAndRouter:
    """共用写法记录正式故障和补录各自来源；路由层可追查与补办。"""

    def test_two_origins_are_recorded_separately(self):
        _reset()
        cr = service_for("check_result")
        fr = service_for("fault_report")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "写入失败")
        cr.run_action(cid, "审核结果")
        manual, _ = fr.create_manual_entry(_manual_fault_values(), cid)
        cr.retry_linkage(cid, FAULT_FLOW)

        receipts = linkage.list_receipts(flow_key=FAULT_FLOW,
                                         source_module="check_result",
                                         source_id=cid)
        origins = {r["origin"]: r for r in receipts}
        assert linkage.ORIGIN_AUTO in origins   # 正式联动回执（已补做）
        assert linkage.ORIGIN_MANUAL in origins  # 手工补录回执（成功）
        assert origins[linkage.ORIGIN_AUTO]["target_id"] == manual["id"]
        assert origins[linkage.ORIGIN_MANUAL]["target_id"] == manual["id"]
        # 故障单也能反查到同次巡检来源
        assert fr.source_check_result_id(manual["id"]) == cid

    def test_router_query_and_retry_endpoints(self):
        from app.routers.linkage import query_receipts, retry_receipt, RetryPayload
        from app.routers.resource import create_entry

        _reset()
        cr = service_for("check_result")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "写入失败")
        cr.run_action(cid, "审核结果")

        # 手工补录走统一登记路由（linkage_ref 携带同次巡检）
        result = create_entry("fault_report",
                              EntryPayload(values=_manual_fault_values(),
                                           linkage_ref=cid))
        assert result.ok and "手工补录" in result.message
        manual_id = result.entry["id"]

        # 回执追查接口
        failed = query_receipts(status=linkage.RECEIPT_FAILED,
                                source_module="check_result", source_id=cid)
        assert len(failed) == 1 and failed[0]["flow_key"] == FAULT_FLOW

        # 补办接口
        retry_result = retry_receipt(RetryPayload(
            source_module="check_result", source_id=cid, flow_key=FAULT_FLOW))
        assert retry_result.ok
        assert retry_result.entry["status"] == linkage.RECEIPT_RECOVERED
        assert retry_result.entry["target_id"] == manual_id

    def test_router_manual_entry_device_mismatch_returns_not_ok(self):
        from app.routers.resource import create_entry

        _reset()
        cr = service_for("check_result")
        check, _ = cr.create_entry(_crack_check_values())
        cid = check["id"]
        linkage.arm_next_failure(FAULT_FLOW, "写入失败")
        cr.run_action(cid, "审核结果")

        result = create_entry(
            "fault_report",
            EntryPayload(values={**_manual_fault_values(), "故障设备": "EQUI-0001"},
                         linkage_ref=cid))
        assert not result.ok and "不一致" in result.message


class TestReceiptTableIsolation:
    """联动回执是内部台账，不泄漏为业务模块。"""

    def test_overview_and_module_names_exclude_receipt_table(self):
        _reset()
        # 先制造回执，触发 linkage_receipt 表懒加载
        svc = service_for("check_result")
        svc.run_action(5, "审核结果")
        assert "linkage_receipt" in store._tables
        assert "linkage_receipt" not in store.module_names()
        overview = store.overview()
        names = [item["name"] for item in overview["modules"]]
        assert "linkage_receipt" not in names
        # 业务模块计数仍为种子中的 20 个
        assert len(names) == 20
        assert overview["cards"][0] == {"label": "业务模块", "value": 20}
