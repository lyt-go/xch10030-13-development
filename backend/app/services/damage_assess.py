"""病害评估领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

普查批量签收属于同一次普查把已量过的病害一并交出的跨记录动作，
这里把新增的中文动作桥接到 census_flow 领域服务；标准评估动作仍走基类状态机。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.census_flow import (
    BATCH_ACTIONS,
    COMBINED_ACTIONS,
    CONFIRM_REVIEW_ACTIONS,
    REJECT_REVIEW_ACTIONS,
    REMEASURE_ACTIONS,
    REVISE_ACTIONS,
    START_ACTIONS,
    REASSIGN_ACTIONS,
    census_flow_service,
)


class DamageAssessService(BaseModuleService):
    MODULE = "damage_assess"
    ENTITY = "评估记录"
    OPERATION_TERM = "开始评估"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联藏品", "病害类型", "病害程度", "病害部位", "成因分析", "评估人", "评估日期", "备注说明"]
    REQUIRED_FIELDS = ["关联藏品", "病害类型", "病害程度"]
    STATUS_ORDER = ["待评估", "评估中", "已评估", "需复查"]
    ACTION_RULES = {"开始评估": "评估中", "完成评估": "已评估", "申请复查": "需复查", "复查完成": "待评估"}
    NEGATIVE_ACTIONS = []

    _CENSUS_ACTIONS = (BATCH_ACTIONS | REVISE_ACTIONS | REMEASURE_ACTIONS | CONFIRM_REVIEW_ACTIONS
                       | REJECT_REVIEW_ACTIONS | START_ACTIONS | COMBINED_ACTIONS | REASSIGN_ACTIONS)

    def run_action(self, entry_id: int, action: str,
                    values: dict[str, Any] | None = None):
        values = values or {}
        if action in self._CENSUS_ACTIONS:
            # 普查动作由 census_flow 自行管理事务，不能嵌套在 damage_assess 写事务里
            return census_flow_service.bridge_action(entry_id, action, values)
        return super().run_action(entry_id, action, values)
