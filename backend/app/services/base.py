"""模块服务基类：共享查询、登记、动作和统计骨架，业务差异留在各模块文件。"""
from __future__ import annotations

from typing import Any

from app.linkage import (
    RECEIPT_FAILED,
    LinkageWriteError,
    accept_linkage,
    find_auto_receipt,
    retry_linkage,
)
from app.services.data_flow import (
    DATA_FLOWS,
    dispatch_flow,
    find_receipt_flow_keys,
    flow_applies,
)
from app.store import store


class BaseModuleService:
    MODULE = ""
    ENTITY = ""
    LIST_FIELDS: list[str] = []
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER: list[str] = []
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(self.MODULE))
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [
                    row for row in rows
                    if expected.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return store.find(self.MODULE, entry_id)

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        entry["status"] = target
        entry["pending"] = target != self.STATUS_ORDER[-1]
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    # ------------------------------------------------------------------
    # 共用联动入口：受理、失败追查与再办理
    # ------------------------------------------------------------------

    def linkage_flow_keys(self) -> list[str]:
        """本模块接入统一回执台账的数据流，子类可覆盖。"""
        return find_receipt_flow_keys(self.MODULE)

    def run_linkages(self, entry: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        """受理本动作触发的全部联动，返回（成功回执列表，失败说明列表）。

        每条联动都以实际回执为准：成功有成功回执，失败有失败回执和原因，
        调用方不得把失败计入联动成功。
        """
        successes: list[dict[str, Any]] = []
        failures: list[str] = []
        scoped = dict(entry)
        scoped["_module"] = self.MODULE
        for flow_key in self.linkage_flow_keys():
            flow_def = DATA_FLOWS[flow_key]
            try:
                receipt = accept_linkage(
                    flow_key,
                    scoped,
                    target_module=str(flow_def["target"]),
                    dispatch=lambda e, key=flow_key: dispatch_flow(key, e),
                    applicable=lambda e, key=flow_key: flow_applies(key, e),
                )
            except LinkageWriteError as exc:
                failures.append(f"{flow_def['name']}联动失败（{exc}）")
                continue
            if receipt is not None:
                successes.append(receipt)
        return successes, failures

    @staticmethod
    def linkage_message(successes: list[dict[str, Any]],
                        failures: list[str]) -> str:
        """把受理结果拼成动作提示后缀；全部失败时不得出现联动成功字样。"""
        parts: list[str] = []
        if successes:
            parts.append(f"已联动触发{len(successes)}条跨模块数据流")
        if failures:
            parts.append("；".join(failures))
            parts.append("可从联动回执追查并补办")
        return "，".join(parts)

    def retry_linkage(self, entry_id: int, flow_key: str) -> tuple[dict[str, Any] | None, str]:
        """再办理入口：从原动作的失败回执重新受理一条联动。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        flow_def = DATA_FLOWS.get(flow_key)
        if flow_def is None or flow_def["source"] != self.MODULE:
            return None, f"数据流 {flow_key} 不属于{self.MODULE}的联动范围"
        existing = find_auto_receipt(flow_key, self.MODULE, entry_id)
        if existing is None:
            return None, f"{self.ENTITY} {entry_id} 没有可补办的联动回执"
        if existing.get("status") != RECEIPT_FAILED:
            return existing, f"{flow_def['name']}回执状态为{existing.get('status')}，无需补办"
        scoped = dict(entry)
        scoped["_module"] = self.MODULE
        try:
            receipt = retry_linkage(
                flow_key,
                self.MODULE,
                entry_id,
                scoped,
                target_module=str(flow_def["target"]),
                dispatch=lambda e: dispatch_flow(flow_key, e),
                applicable=lambda e: flow_applies(flow_key, e),
            )
        except LinkageWriteError as exc:
            return None, f"{flow_def['name']}补办失败（{exc}），失败原因已更新到联动回执"
        return receipt, f"{flow_def['name']}已补办，目标{flow_def['target']}#{receipt.get('target_id')}"

    def domain_snapshot(self) -> dict[str, Any]:
        """返回本模块的状态统计与业务对象，供其他模块读取。"""
        rows = store.rows(self.MODULE)
        by_status = {
            status: sum(1 for row in rows if row.get("status") == status)
            for status in self.STATUS_ORDER
        }
        return {
            "module": self.MODULE,
            "entity": self.ENTITY,
            "artifact": f"{self.ENTITY}状态记录",
            "count": len(rows),
            "by_status": by_status,
            "abnormal": sum(1 for row in rows if row.get("abnormal")),
        }
