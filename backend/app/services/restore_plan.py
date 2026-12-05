"""修复方案领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

“按普查签收单接收发现并编制工艺”的新增动作桥接到 census_flow 领域服务，
工艺依据锁定签收时的实测值（如鼎足 3 毫米），修订值另走施工复核链路。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.census_flow import CensusError, census_flow_service


class RestorePlanService(BaseModuleService):
    MODULE = "restore_plan"
    ENTITY = "方案文档"
    OPERATION_TERM = "编制方案"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联藏品", "修复目标", "修复工艺", "所用材料", "操作步骤", "编制人", "编制日期", "备注说明"]
    REQUIRED_FIELDS = ["关联藏品", "修复目标", "修复工艺"]
    STATUS_ORDER = ["编制中", "已审批", "执行中", "已调整", "已完结"]
    ACTION_RULES = {"编制方案": "已审批", "提交审批": "执行中", "执行修复": "已调整", "方案调整": "已完结"}
    NEGATIVE_ACTIONS = []

    _CENSUS_CRAFT_ACTIONS = {
        "按普查签收单编制", "按签收单编制", "签收接收发现", "按普查签收接收",
        "普查签收编制", "接收普查签收", "from-signoff",
    }

    def run_action(self, entry_id: int, action: str,
                    values: dict[str, Any] | None = None):
        values = values or {}
        if action in self._CENSUS_CRAFT_ACTIONS:
            try:
                resp = census_flow_service.create_craft(values)
                return resp, resp["message"]
            except CensusError as exc:
                return None, str(exc)
        return super().run_action(entry_id, action, values)
