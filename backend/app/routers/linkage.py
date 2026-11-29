"""联动回执路由：失败追查与再办理（补办）入口。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.linkage import list_receipts
from app.schemas import ActionResult
from app.services import service_for

router = APIRouter(prefix="/api/linkage-receipts", tags=["联动回执"])


class RetryPayload(BaseModel):
    source_module: str
    source_id: int
    flow_key: str


@router.get("", response_model=list[dict])
def query_receipts(
    flow_key: str | None = None,
    source_module: str | None = None,
    source_id: int | None = None,
    target_module: str | None = None,
    target_id: int | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """追查联动回执：可按数据流、来源记录、目标记录、回执状态筛选。"""
    return list_receipts(
        flow_key=flow_key,
        source_module=source_module,
        source_id=source_id,
        target_module=target_module,
        target_id=target_id,
        status=status,
    )


@router.post("/retry", response_model=ActionResult)
def retry_receipt(payload: RetryPayload) -> ActionResult:
    """从原动作的失败回执再办理一次联动。"""
    service = service_for(payload.source_module)
    if service is None:
        return ActionResult(ok=False,
                            message=f"未知业务模块：{payload.source_module}")
    receipt, message = service.retry_linkage(payload.source_id, payload.flow_key)
    return ActionResult(ok=receipt is not None, message=message, entry=receipt)
