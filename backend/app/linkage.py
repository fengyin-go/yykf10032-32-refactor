"""跨模块联动共用层：统一受理、失败追查与再办理入口。

巡检记录审核、故障上报确认等动作触发的下游写入都走本模块：

- 受理（accept_linkage）：执行数据流前先登记联动回执，成功记「成功」，
  失败按实际回执记「失败」并保留原因，动作本身的成功与否不被联动失败掩盖；
- 追查（list_receipts / find_*_receipt）：回执台账记录每次联动的来源模块、
  来源记录、目标记录、来源类型（自动联动/手工补录/巡检补办）与失败原因；
- 再办理（retry_linkage）：已审核但下游写入失败时，可从原动作对应的回执
  补办；若主管已手工补录同一来源，则补办直接沿用手工登记的目标记录，
  不再重复产生新单据。

回执保存在内存仓库的 linkage_receipt 表中，随 store 重置而清空。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from app.store import store

RECEIPT_MODULE = "linkage_receipt"

# 回执状态
RECEIPT_PENDING = "受理中"
RECEIPT_SUCCESS = "成功"
RECEIPT_FAILED = "失败"
RECEIPT_RECOVERED = "已补做"

# 来源类型
ORIGIN_AUTO = "自动联动"
ORIGIN_MANUAL = "手工补录"
ORIGIN_RETRY = "巡检补办"


class LinkageWriteError(RuntimeError):
    """下游联动写入失败：异常信息以实际联动回执为准向上抛出。"""


# -----------------------------------------------------------------------------
# 故障注入闸门：仅对下一次指定数据流生效一次，用于模拟联动写入失败
# -----------------------------------------------------------------------------

_pending_failures: dict[str, str] = {}


def arm_next_failure(flow_key: str, reason: str = "下游模块写入失败") -> None:
    """安排指定数据流的下一次受理失败（测试/演练用，一次性生效）。"""
    _pending_failures[flow_key] = reason


def consume_failure(flow_key: str) -> str | None:
    """取出并清除某条数据流的待注入失败原因，没有安排则返回 None。"""
    return _pending_failures.pop(flow_key, None)


def reset_failures() -> None:
    """清空全部待注入失败。"""
    _pending_failures.clear()


# -----------------------------------------------------------------------------
# 回执台账
# -----------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _receipt_rows() -> list[dict[str, Any]]:
    return store.rows(RECEIPT_MODULE)


def _new_receipt(flow_key: str, source_module: str, source_id: int,
                 target_module: str, origin: str) -> dict[str, Any]:
    rows = _receipt_rows()
    receipt: dict[str, Any] = {
        "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        "flow_key": flow_key,
        "source_module": source_module,
        "source_id": int(source_id),
        "target_module": target_module,
        "target_id": None,
        "status": RECEIPT_PENDING,
        "origin": origin,
        "error": "",
        "attempts": 0,
        "recovery": "",
        "created_at": _now(),
        "updated_at": _now(),
    }
    rows.append(receipt)
    return receipt


def list_receipts(
    *,
    flow_key: str | None = None,
    source_module: str | None = None,
    source_id: int | None = None,
    target_module: str | None = None,
    target_id: int | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """按条件追查联动回执，最新登记的排在前面。"""
    rows = _receipt_rows()
    matched: list[dict[str, Any]] = []
    for row in rows:
        if flow_key is not None and row.get("flow_key") != flow_key:
            continue
        if source_module is not None and row.get("source_module") != source_module:
            continue
        if source_id is not None and int(row.get("source_id", 0)) != int(source_id):
            continue
        if target_module is not None and row.get("target_module") != target_module:
            continue
        if target_id is not None and row.get("target_id") != target_id:
            continue
        if status is not None and row.get("status") != status:
            continue
        matched.append(row)
    return list(reversed(matched))


def find_auto_receipt(flow_key: str, source_module: str,
                      source_id: int) -> dict[str, Any] | None:
    """查找某次自动联动的主回执（手工补录回执除外）。"""
    for row in list_receipts(flow_key=flow_key, source_module=source_module,
                             source_id=source_id):
        if row.get("origin") != ORIGIN_MANUAL:
            return row
    return None


def find_manual_receipt(flow_key: str, source_module: str,
                        source_id: int) -> dict[str, Any] | None:
    """查找同一来源下主管手工补录且已落地的回执。"""
    for row in list_receipts(flow_key=flow_key, source_module=source_module,
                             source_id=source_id, status=RECEIPT_SUCCESS):
        if row.get("origin") == ORIGIN_MANUAL:
            return row
    return None


def register_manual_receipt(flow_key: str, source_module: str, source_id: int,
                            target_module: str, target_id: int,
                            detail: str = "") -> dict[str, Any]:
    """手工登记落地后登记一条「手工补录」回执，用于与自动联动回执核对来源。"""
    receipt = _new_receipt(flow_key, source_module, source_id, target_module,
                           ORIGIN_MANUAL)
    receipt["status"] = RECEIPT_SUCCESS
    receipt["target_id"] = int(target_id)
    receipt["attempts"] = 1
    receipt["recovery"] = detail
    receipt["updated_at"] = _now()
    return receipt


# -----------------------------------------------------------------------------
# 统一受理
# -----------------------------------------------------------------------------

def accept_linkage(
    flow_key: str,
    source_entry: dict[str, Any],
    *,
    target_module: str,
    dispatch: Callable[[dict[str, Any]], dict[str, Any] | None],
    applicable: Callable[[dict[str, Any]], bool],
    target_entry: dict[str, Any] | None = None,
    origin: str = ORIGIN_AUTO,
) -> dict[str, Any] | None:
    """统一受理一次跨模块联动。

    成功返回更新后的回执；该数据流对此记录不适用时返回 None（不登记回执）；
    写入失败时回执保留失败原因并抛出 LinkageWriteError，由调用方按实际
    回执组织提示，不得谎报联动成功。

    target_entry 非空时表示沿用已手工登记的目标记录，不再执行触发函数。
    已有「成功/已补做」回执时幂等返回，避免重复产生下游单据。
    """
    source_module = str(source_entry.get("_module", "")) or _guess_source_module(flow_key)
    source_id = int(source_entry.get("id", 0))

    existing = find_auto_receipt(flow_key, source_module, source_id)
    if existing is not None and existing.get("status") in (RECEIPT_SUCCESS,
                                                            RECEIPT_RECOVERED):
        return existing
    if not applicable(source_entry):
        return None

    # 原联动失败后主管已手工补录同次来源：无论从补办入口还是重放原动作进入，
    # 都沿用手工登记的目标记录，保证同一来源不会产生两张正式单据。
    if target_entry is None and existing is not None:
        manual = find_manual_receipt(flow_key, source_module, source_id)
        if manual is not None:
            manual_target = store.find(str(manual["target_module"]),
                                       int(manual["target_id"]))
            if manual_target is None:
                raise LinkageWriteError(
                    f"手工补录回执指向的{manual['target_module']}"
                    f"#{manual['target_id']}已不存在")
            target_entry = manual_target

    receipt = existing or _new_receipt(flow_key, source_module, source_id,
                                       target_module, origin)
    receipt["attempts"] = int(receipt.get("attempts", 0)) + 1
    receipt["updated_at"] = _now()

    try:
        if target_entry is not None:
            target = target_entry
        else:
            target = dispatch(source_entry)
    except LinkageWriteError as exc:
        receipt["status"] = RECEIPT_FAILED
        receipt["error"] = str(exc)
        receipt["updated_at"] = _now()
        raise
    except Exception as exc:  # 实际联动回执为准：任何异常都落失败回执
        receipt["status"] = RECEIPT_FAILED
        receipt["error"] = f"{type(exc).__name__}: {exc}"
        receipt["updated_at"] = _now()
        raise LinkageWriteError(receipt["error"]) from exc

    if target is None:
        # 触发函数判定无需产出（如正常审核不创建故障），撤掉预登记回执
        _receipt_rows().remove(receipt)
        return None

    was_retry = receipt["attempts"] > 1 or origin == ORIGIN_RETRY
    receipt["target_id"] = int(target.get("id", 0))
    receipt["error"] = ""
    receipt["status"] = RECEIPT_RECOVERED if was_retry else RECEIPT_SUCCESS
    receipt["updated_at"] = _now()
    if target_entry is not None:
        receipt["recovery"] = f"再办理沿用手工补录的{target_module}#{receipt['target_id']}"
    elif was_retry:
        receipt["recovery"] = "再办理重新触发数据流成功"
    return receipt


def _guess_source_module(flow_key: str) -> str:
    from app.services.data_flow import DATA_FLOWS

    flow = DATA_FLOWS.get(flow_key)
    return str(flow["source"]) if flow else ""


# -----------------------------------------------------------------------------
# 再办理
# -----------------------------------------------------------------------------

def retry_linkage(
    flow_key: str,
    source_module: str,
    source_id: int,
    source_entry: dict[str, Any],
    *,
    target_module: str,
    dispatch: Callable[[dict[str, Any]], dict[str, Any] | None],
    applicable: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    """从原动作的失败回执补办联动。

    若同一巡检来源已存在主管手工补录的正式记录，则补办只把原失败回执
    关联到该记录（标记已补做），不重复建单；否则重新触发一次数据流。
    """
    receipt = find_auto_receipt(flow_key, source_module, source_id)
    if receipt is None:
        raise LinkageWriteError(
            f"{source_module}#{source_id} 没有可补办的联动回执")
    if receipt.get("status") in (RECEIPT_SUCCESS, RECEIPT_RECOVERED):
        return receipt

    # 手工补录的沿用由 accept_linkage 统一处理（重放原动作与补办入口一致）
    recovered = accept_linkage(
        flow_key,
        source_entry,
        target_module=target_module,
        dispatch=dispatch,
        applicable=applicable,
        origin=ORIGIN_RETRY,
    )
    if recovered is None:
        raise LinkageWriteError("补办条件已不满足，数据流未产出目标记录")
    return recovered
