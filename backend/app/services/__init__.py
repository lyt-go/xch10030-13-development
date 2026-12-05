"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.artifact_register import ArtifactRegisterService
from app.services.damage_assess import DamageAssessService
from app.services.material_analysis import MaterialAnalysisService
from app.services.restore_plan import RestorePlanService
from app.services.restore_process import RestoreProcessService
from app.services.restore_accept import RestoreAcceptService
from app.services.env_monitor import EnvMonitorService
from app.services.pest_control import PestControlService
from app.services.exhibit_plan import ExhibitPlanService
from app.services.loan_out import LoanOutService
from app.services.transport_record import TransportRecordService
from app.services.insurance_policy import InsurancePolicyService
from app.services.digitize_project import DigitizeProjectService
from app.services.skill_training import SkillTrainingService
from app.services.research_pub import ResearchPubService
from app.services.annual_report import AnnualReportService
from app.services.equipment_calib import EquipmentCalibService
from app.services.standard_reg import StandardRegService
from app.services.census_flow import census_module_service

SERVICES: dict[str, BaseModuleService] = {
    "artifact_register": ArtifactRegisterService(),
    "damage_assess": DamageAssessService(),
    "material_analysis": MaterialAnalysisService(),
    "restore_plan": RestorePlanService(),
    "restore_process": RestoreProcessService(),
    "restore_accept": RestoreAcceptService(),
    "env_monitor": EnvMonitorService(),
    "pest_control": PestControlService(),
    "exhibit_plan": ExhibitPlanService(),
    "loan_out": LoanOutService(),
    "transport_record": TransportRecordService(),
    "insurance_policy": InsurancePolicyService(),
    "digitize_project": DigitizeProjectService(),
    "skill_training": SkillTrainingService(),
    "research_pub": ResearchPubService(),
    "annual_report": AnnualReportService(),
    "equipment_calib": EquipmentCalibService(),
    "standard_reg": StandardRegService(),
    "census_flow": census_module_service,
    # 同一普查签收领域的模块键别名，兼容按模块名分派的调用方
    "census_signoff": census_module_service,
    "census": census_module_service,
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
