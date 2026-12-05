"""修复实施领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

现场工单的“提交新测量并开始操作 / 开始操作 / 施工复核 / 改派”等普查衔接动作
桥接到 census_flow 领域服务，开工闸门（复核确认过的工艺才能开工）在那里强制执行；
标准实施动作仍走基类状态机。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.census_flow import (
    COMBINED_ACTIONS,
    CONFIRM_REVIEW_ACTIONS,
    REJECT_REVIEW_ACTIONS,
    REASSIGN_ACTIONS,
    START_ACTIONS,
    REVISE_ACTIONS,
    census_flow_service,
)


class RestoreProcessService(BaseModuleService):
    MODULE = "restore_process"
    ENTITY = "实施记录"
    OPERATION_TERM = "开始实施"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联方案", "操作步骤", "使用材料", "操作效果", "前后影像", "操作人", "操作日期", "备注说明"]
    REQUIRED_FIELDS = ["关联方案", "操作步骤", "使用材料"]
    STATUS_ORDER = ["待实施", "实施中", "已完成", "需返工"]
    ACTION_RULES = {"开始实施": "实施中", "完成步骤": "已完成", "记录效果": "需返工", "返工重做": "待实施"}
    NEGATIVE_ACTIONS = []

    _CENSUS_ACTIONS = (COMBINED_ACTIONS | START_ACTIONS | CONFIRM_REVIEW_ACTIONS
                       | REJECT_REVIEW_ACTIONS | REASSIGN_ACTIONS | REVISE_ACTIONS)

    def run_action(self, entry_id: int, action: str,
                    values: dict[str, Any] | None = None):
        values = values or {}
        # 通用“开始实施”在普查现场工单语境下同样受复核闸门约束：
        # 若 values 指定了普查工单，或该实施记录带有 census_order_no，则桥接。
        census_ref = values.get("order_no") or values.get("工单编号") or values.get("census_order_no")
        row = self.get_entry(entry_id)
        if action in self._CENSUS_ACTIONS or (
            action == "开始实施" and (census_ref or (row and row.get("census_order_no")))
        ):
            if action == "开始实施":
                values.setdefault("order_no", census_ref or (row or {}).get("census_order_no") or "XG-WO-20261205-001")
                return census_flow_service.bridge_action(entry_id, "开始操作", values)
            return census_flow_service.bridge_action(entry_id, action, values)
        return super().run_action(entry_id, action, values)
