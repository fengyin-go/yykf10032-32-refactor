"""跨模块业务编排：实现设备运维协作台六大核心数据流。

数据流按业务环节串联，每个流由触发器函数入口，读取跨模块数据并写入下游。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.store import store


# =============================================================================
# 数据流 1：巡检记录审核通过 → 异常时自动创建故障上报草稿
# =============================================================================

def flow_check_result_to_fault_report(check_result_entry: dict[str, Any]) -> dict[str, Any] | None:
    """巡检记录审核通过后，若检查结果为异常，则自动创建故障上报草稿。

    前提：check_result 状态已变为「审核通过」
    触发：检查结果字段含「异常」或 abnormal 为 True
    产物：在 fault_report 中新增一条草稿，关联巡检设备和异常描述
    """
    if check_result_entry.get("status") != "审核通过":
        return None

    # 判断是否异常：检查结果字段含"异常" 或 abnormal 标记
    check_value = str(check_result_entry.get("检查结果", ""))
    abnormal_desc = str(check_result_entry.get("异常描述", ""))
    is_abnormal = "异常" in check_value or "异常" in abnormal_desc or check_result_entry.get("abnormal")

    if not is_abnormal:
        return None

    fault_rows = store.rows("fault_report")
    new_id = max((int(row.get("id", 0)) for row in fault_rows), default=0) + 1

    # 从巡检记录提取故障信息
    equip_info = str(check_result_entry.get("巡检项目", "未知设备"))
    fault_entry: dict[str, Any] = {
        "id": new_id,
        "故障设备": equip_info,
        "故障现象": f"巡检发现异常：{abnormal_desc}",
        "发现时间": str(check_result_entry.get("检查时间", datetime.now().strftime("%Y-%m-%d"))),
        "上报人员": str(check_result_entry.get("检查人员", "系统自动")),
        "故障等级": "一般",
        "影响范围": str(check_result_entry.get("关联任务", "待确认")),
        "紧急程度": "普通",
        "备注说明": f"由巡检记录 {check_result_entry.get('id')} 审核通过后自动生成",
        "status": "草稿",
        "pending": True,
        "abnormal": True,
    }
    fault_rows.append(fault_entry)
    return fault_entry


# =============================================================================
# 数据流 2：故障上报确认后 → 自动生成维修派单草稿
# =============================================================================

def flow_fault_to_repair_order(fault_entry: dict[str, Any]) -> dict[str, Any] | None:
    """故障上报确认故障后，自动生成维修派单草稿。

    前提：fault_report 状态已变为「已确认」
    产物：在 repair_order 中新增一条草稿维修单
    """
    if fault_entry.get("status") != "已确认":
        return None

    repair_rows = store.rows("repair_order")
    new_id = max((int(row.get("id", 0)) for row in repair_rows), default=0) + 1

    now_str = datetime.now().strftime("%Y-%m-%d")
    estimate = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")

    repair_entry: dict[str, Any] = {
        "id": new_id,
        "关联故障": str(fault_entry.get("故障设备", "")),
        "维修班组": "维修一组",
        "维修人员": "待分配",
        "派单时间": now_str,
        "预计完成": estimate,
        "实际完成": "",
        "维修费用": 0,
        "备注说明": f"由故障上报 {fault_entry.get('id')} 确认后自动生成",
        "status": "草稿",
        "pending": True,
        "abnormal": True,
    }
    repair_rows.append(repair_entry)
    return repair_entry


# =============================================================================
# 数据流 3：维修派单完成 → 自动更新配件数量
# =============================================================================

def flow_repair_to_spare_part(repair_entry: dict[str, Any]) -> dict[str, Any] | None:
    """维修派单完工后，自动扣减关联配件的现有数量。

    前提：repair_order 状态已变为「已完工」
    产物：spare_part 中第一条正常状态配件的现有数量减 1
    """
    if repair_entry.get("status") != "已完工":
        return None

    spare_rows = store.rows("spare_part")
    # 找第一条「正常」状态的配件进行扣减
    target = None
    for row in spare_rows:
        if row.get("status") == "正常":
            target = row
            break

    if target is None:
        return None

    current_qty = int(target.get("现有数量", 0))
    if current_qty > 0:
        target["现有数量"] = current_qty - 1
    else:
        target["现有数量"] = 0

    target["最近盘点"] = datetime.now().strftime("%Y-%m-%d")
    target["备注说明"] = f"维修派单 {repair_entry.get('id')} 完工，自动扣减配件数量"
    target["pending"] = current_qty - 1 <= int(target.get("安全余量", 0))
    return target


# =============================================================================
# 数据流 4：仪表抄录异常标记 → 联动能耗分析报警
# =============================================================================

def flow_meter_to_energy_alarm(meter_entry: dict[str, Any]) -> dict[str, Any] | None:
    """仪表抄录审核通过后，若异常标记非空，则自动联动能耗分析申报异常。

    前提：meter_reading 状态已变为「已审核」
    触发：异常标记字段非空
    产物：energy_usage 中关联设备记录标记异常
    """
    if meter_entry.get("status") != "已审核":
        return None

    abnormal_tag = str(meter_entry.get("异常标记", "")).strip()
    if not abnormal_tag:
        return None

    # 在能耗分析中查找关联设备编号的记录
    meter_device = str(meter_entry.get("仪表编号", ""))
    energy_rows = store.rows("energy_usage")

    # 查找匹配设备编号的能耗记录
    matched = None
    for row in energy_rows:
        if str(row.get("设备编号", "")) == meter_device:
            matched = row
            break

    if matched is None:
        # 没有匹配记录，创建一条新的能耗报警记录
        new_id = max((int(row.get("id", 0)) for row in energy_rows), default=0) + 1
        now_str = datetime.now().strftime("%Y-%m")
        alarm_entry: dict[str, Any] = {
            "id": new_id,
            "设备编号": meter_device,
            "用电度数": "0",
            "用气立方": "0",
            "用水吨数": "0",
            "统计区间": now_str,
            "记录人员": str(meter_entry.get("抄录人员", "系统")),
            "同比变化": f"仪表异常报警：{abnormal_tag}",
            "备注说明": f"由仪表抄录 {meter_entry.get('id')} 异常标记自动联动",
            "status": "待签认",
            "pending": True,
            "abnormal": True,
        }
        energy_rows.append(alarm_entry)
        return alarm_entry

    # 更新匹配记录
    matched["同比变化"] = f"仪表异常报警：{abnormal_tag}"
    matched["备注说明"] = f"由仪表抄录 {meter_entry.get('id')} 异常标记自动联动"
    matched["abnormal"] = True
    matched["pending"] = True
    return matched


# =============================================================================
# 数据流 5：安全检查隐患确认 → 自动创建整修任务（保养记录）
# =============================================================================

def flow_safety_to_maintain_task(safety_entry: dict[str, Any]) -> dict[str, Any] | None:
    """安全检查隐患确认后，自动创建保养记录中的整修任务。

    前提：safety_check 状态已变为「已确认」
    产物：maintain_record 中新增一条隐患整修保养单
    """
    if safety_entry.get("status") != "已确认":
        return None

    maintain_rows = store.rows("maintain_record")
    new_id = max((int(row.get("id", 0)) for row in maintain_rows), default=0) + 1

    now_str = datetime.now().strftime("%Y-%m-%d")
    deadline = str(safety_entry.get("整改期限", ""))

    maintain_entry: dict[str, Any] = {
        "id": new_id,
        "设备编号": str(safety_entry.get("检查区域", "未知区域")),
        "保养类型": "隐患整修",
        "保养内容": f"安全检查隐患整改：{safety_entry.get('隐患描述', '')}",
        "计划日期": now_str,
        "完成日期": deadline if deadline else now_str,
        "保养人员": str(safety_entry.get("检查人员", "待分配")),
        "保养状态": "待执行",
        "备注说明": f"由安全检查 {safety_entry.get('id')} 隐患确认后自动生成整修任务",
        "status": "待确认",
        "pending": True,
        "abnormal": True,
    }
    maintain_rows.append(maintain_entry)
    return maintain_entry


# =============================================================================
# 数据流 6：设备校准过期 → 自动更新保养记录保养状态
# =============================================================================

def flow_calibration_to_maintain_status(calibration_entry: dict[str, Any]) -> dict[str, Any] | None:
    """设备校准标记过期后，自动更新关联设备的保养记录保养状态。

    前提：calibration 状态已变为「已过期」
    产物：maintain_record 中关联设备的保养单状态标记为「已过期」
    """
    if calibration_entry.get("status") != "已过期":
        return None

    cali_device = str(calibration_entry.get("设备编号", ""))
    maintain_rows = store.rows("maintain_record")

    updated = None
    for row in maintain_rows:
        if str(row.get("设备编号", "")) == cali_device and row.get("status") in ("待确认", "已确认", "草稿"):
            row["保养状态"] = "校准过期"
            row["status"] = "已过期"
            row["备注说明"] = f"设备校准 {calibration_entry.get('id')} 已过期，需重新安排保养"
            row["abnormal"] = True
            row["pending"] = False
            updated = row
            break

    return updated


# =============================================================================
# 数据流 7：巡检记录审核通过 → 更新关联巡检任务状态
# =============================================================================

def flow_check_result_to_patrol_task(check_result_entry: dict[str, Any]) -> dict[str, Any] | None:
    """巡检记录审核通过后，更新关联巡检任务的任务状态为已完成。

    前提：check_result 状态已变为「审核通过」
    产物：关联 patrol_task 状态更新
    """
    if check_result_entry.get("status") != "审核通过":
        return None

    task_name = str(check_result_entry.get("关联任务", ""))
    if not task_name:
        return None

    task_rows = store.rows("patrol_task")
    for row in task_rows:
        if str(row.get("巡检设备", "")) == task_name and row.get("status") == "巡检中":
            row["任务状态"] = "已完成"
            row["status"] = "已完成"
            row["pending"] = False
            return row

    return None


# =============================================================================
# 数据流 8：维修完工 → 更新关联故障状态为已修复
# =============================================================================

def flow_repair_to_fault_fixed(repair_entry: dict[str, Any]) -> dict[str, Any] | None:
    """维修派单完工后，自动将关联故障上报状态标记为已修复。

    前提：repair_order 状态已变为「已完工」
    产物：fault_report 中关联故障状态更新为「已修复」
    """
    if repair_entry.get("status") != "已完工":
        return None

    fault_device = str(repair_entry.get("关联故障", ""))
    if not fault_device:
        return None

    fault_rows = store.rows("fault_report")
    for row in fault_rows:
        if str(row.get("故障设备", "")) == fault_device and row.get("status") == "已确认":
            row["status"] = "已修复"
            row["pending"] = False
            return row

    return None


# =============================================================================
# 复合编排入口：用于外部 API 调用
# =============================================================================

DATA_FLOWS = {
    "check_result_to_fault_report": {
        "name": "巡检记录→故障上报",
        "desc": "巡检记录审核通过且异常时自动创建故障上报草稿",
        "source": "check_result",
        "target": "fault_report",
        "trigger": flow_check_result_to_fault_report,
    },
    "fault_to_repair_order": {
        "name": "故障上报→维修派单",
        "desc": "故障上报确认后自动生成维修派单草稿",
        "source": "fault_report",
        "target": "repair_order",
        "trigger": flow_fault_to_repair_order,
    },
    "repair_to_spare_part": {
        "name": "维修派单→配件管理",
        "desc": "维修派单完工时自动扣减配件数量",
        "source": "repair_order",
        "target": "spare_part",
        "trigger": flow_repair_to_spare_part,
    },
    "meter_to_energy_alarm": {
        "name": "仪表抄录→能耗分析",
        "desc": "仪表抄录异常标记自动联动能耗分析报警",
        "source": "meter_reading",
        "target": "energy_usage",
        "trigger": flow_meter_to_energy_alarm,
    },
    "safety_to_maintain_task": {
        "name": "安全检查→保养记录",
        "desc": "安全检查隐患确认后自动创建整修任务",
        "source": "safety_check",
        "target": "maintain_record",
        "trigger": flow_safety_to_maintain_task,
    },
    "calibration_to_maintain_status": {
        "name": "设备校准→保养记录",
        "desc": "设备校准过期时自动更新保养记录的保养状态",
        "source": "calibration",
        "target": "maintain_record",
        "trigger": flow_calibration_to_maintain_status,
    },
    "check_result_to_patrol_task": {
        "name": "巡检记录→巡检任务",
        "desc": "巡检记录审核通过后更新关联巡检任务为已完成",
        "source": "check_result",
        "target": "patrol_task",
        "trigger": flow_check_result_to_patrol_task,
    },
    "repair_to_fault_fixed": {
        "name": "维修派单→故障上报",
        "desc": "维修派单完工后标记关联故障为己修复",
        "source": "repair_order",
        "target": "fault_report",
        "trigger": flow_repair_to_fault_fixed,
    },
}


def run_all_flows_for_module(module: str, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """对指定模块的状态变更，触发所有以该模块为 source 的数据流。

    返回所有成功触发的下游产物列表。
    """
    results: list[dict[str, Any]] = []
    for flow_key, flow_def in DATA_FLOWS.items():
        if flow_def["source"] == module:
            try:
                result = flow_def["trigger"](entry)
                if result is not None:
                    results.append(result)
            except Exception:
                pass
    return results


# =============================================================================
# 共用联动层接入：统一分派与适用性判定
# =============================================================================

def dispatch_flow(flow_key: str, entry: dict[str, Any]) -> dict[str, Any] | None:
    """共用受理层调用的数据流分派入口。

    与 run_all_flows_for_module 的静默吞异常不同，这里失败直接抛出
    LinkageWriteError，由 app.linkage 落失败回执，异常处理以实际回执为准。
    """
    from app.linkage import LinkageWriteError, consume_failure

    flow_def = DATA_FLOWS.get(flow_key)
    if flow_def is None:
        raise LinkageWriteError(f"数据流 {flow_key} 未登记")

    reason = consume_failure(flow_key)
    if reason is not None:
        # 模拟下游写入失败：故障注入仅对下一次受理生效
        raise LinkageWriteError(f"{flow_def['name']}联动写入失败：{reason}")

    return flow_def["trigger"](entry)


def flow_applies(flow_key: str, entry: dict[str, Any]) -> bool:
    """判定某条数据流对当前记录是否适用（不适用则不登记回执、不建下游单）。"""
    if flow_key == "check_result_to_fault_report":
        check_value = str(entry.get("检查结果", ""))
        abnormal_desc = str(entry.get("异常描述", ""))
        return (
            entry.get("status") == "审核通过"
            and (
                "异常" in check_value
                or "异常" in abnormal_desc
                or bool(entry.get("abnormal"))
            )
        )
    if flow_key == "check_result_to_patrol_task":
        return entry.get("status") == "审核通过" and bool(
            str(entry.get("关联任务", "")).strip())
    if flow_key == "fault_to_repair_order":
        return entry.get("status") == "已确认"

    flow_def = DATA_FLOWS.get(flow_key)
    return flow_def is not None


def find_receipt_flow_keys(module: str) -> list[str]:
    """返回某来源模块接入共用回执层的数据流 key（保持登记顺序）。"""
    return [key for key, flow in DATA_FLOWS.items() if flow["source"] == module
            and key in _RECEIPT_ENABLED_FLOWS]


_RECEIPT_ENABLED_FLOWS = {
    "check_result_to_fault_report",
    "check_result_to_patrol_task",
    "fault_to_repair_order",
}