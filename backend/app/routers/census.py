"""普查批量签收路由：批量签收单、回查、测量修订、施工复核、现场工单与改派。

路由层只做参数搬运与异常转换，业务规则全部在 app.services.census_flow。
同一组处理函数挂了多组路径别名，便于不同调用方（前端/验收脚本/通用动作桥接）接入。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from app.services.census_flow import CensusError, census_flow_service

census_router = APIRouter(tags=["普查批量签收"])


def _q(request: Request, *names: str, default: str | None = None) -> str | None:
    for name in names:
        value = request.query_params.get(name)
        if value not in (None, ""):
            return value
    return default


def _params(request: Request) -> dict[str, Any]:
    return dict(request.query_params)


def _error(exc: CensusError) -> dict[str, Any]:
    return {"ok": False, "message": str(exc)}


# ── 总览 / 轮次 ───────────────────────────────────────────────────────


@census_router.get("")
@census_router.get("/")
def census_overview() -> dict[str, Any]:
    return census_flow_service.overview()


@census_router.post("/rounds")
def create_round(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.create_round(body)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/rounds")
def list_rounds() -> dict[str, Any]:
    return census_flow_service.list_rounds()


@census_router.get("/rounds/{census_no}")
def get_round(census_no: str) -> dict[str, Any]:
    try:
        return census_flow_service.get_round(census_no)
    except CensusError as exc:
        return _error(exc)


# ── 普查发现与测量 ──────────────────────────────────────────────────


@census_router.post("/findings")
def create_finding(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.create_finding(body)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/findings")
def list_findings(request: Request) -> dict[str, Any]:
    return census_flow_service.list_findings(_params(request))


@census_router.get("/findings/{ref}")
def get_finding(ref: str) -> dict[str, Any]:
    try:
        return census_flow_service.get_finding(ref)
    except CensusError as exc:
        return _error(exc)


@census_router.post("/findings/{ref}/measurements")
@census_router.post("/findings/{ref}/revisions")
@census_router.post("/findings/{ref}/revision")
def add_measurement(ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.add_measurement(ref, body, "修订")
    except CensusError as exc:
        return _error(exc)


@census_router.post("/findings/{ref}/remeasure")
@census_router.post("/findings/{ref}/retest")
def remeasure(ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.remeasure(ref, body)
    except CensusError as exc:
        return _error(exc)


# ── 批量签收 / 签收单 / 回执 / 待办 ─────────────────────────────────


@census_router.post("/signoffs/batch")
@census_router.post("/batch-sign")
@census_router.post("/batch-signoff")
@census_router.post("/batch_signoff")
@census_router.post("/sign/batch")
@census_router.post("/batch")
def batch_sign(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.batch_sign(body)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/signoffs")
@census_router.get("/sheets")
def list_sheets(request: Request) -> dict[str, Any]:
    return census_flow_service.list_sheets(_params(request))


@census_router.get("/signoffs/{ref}")
@census_router.get("/sheets/{ref}")
def get_sheet(ref: str) -> dict[str, Any]:
    try:
        return census_flow_service.get_sheet(ref)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/receipts")
def list_receipts(request: Request) -> dict[str, Any]:
    return census_flow_service.list_receipts(_params(request))


@census_router.get("/receipts/{ref}")
def get_receipt(ref: str) -> dict[str, Any]:
    try:
        return census_flow_service.get_receipt(ref)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/todos")
def list_todos(request: Request) -> dict[str, Any]:
    return census_flow_service.list_todos(_params(request))


# ── 修复方案按签收单接收（工艺依据） ─────────────────────────────────


@census_router.post("/crafts")
@census_router.post("/plans/from-signoff")
@census_router.post("/plans/from_signoff")
@census_router.post("/plans")
def create_craft(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.create_craft(body)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/crafts")
@census_router.get("/plans")
def list_crafts() -> dict[str, Any]:
    return census_flow_service.list_crafts()


@census_router.get("/crafts/{ref}")
def get_craft(ref: str) -> dict[str, Any]:
    try:
        return census_flow_service.get_craft(ref)
    except CensusError as exc:
        return _error(exc)


# ── 凭普查号 + 部位回查（原值/修订值分开） ──────────────────────────


@census_router.get("/trace")
@census_router.get("/trace-lookup")
@census_router.get("/basis")
@census_router.get("/lookup")
def trace(request: Request) -> dict[str, Any]:
    try:
        return census_flow_service.trace(_params(request))
    except CensusError as exc:
        return _error(exc)


# ── 施工复核 ────────────────────────────────────────────────────────


@census_router.get("/reviews")
def list_reviews(request: Request) -> dict[str, Any]:
    return census_flow_service.list_reviews(_params(request))


@census_router.post("/reviews/{review_no}/confirm")
@census_router.post("/reviews/{review_no}/approve")
def confirm_review(review_no: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.confirm_review(review_no, body, "确认")
    except CensusError as exc:
        return _error(exc)


@census_router.post("/reviews/{review_no}/reject")
def reject_review(review_no: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.confirm_review(review_no, body, "驳回")
    except CensusError as exc:
        return _error(exc)


# ── 现场工单 / 开工 / 复合提交 / 接续判定 / 改派 ────────────────────


@census_router.post("/work-orders")
@census_router.post("/orders")
def create_order(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.create_order(body)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/work-orders")
@census_router.get("/orders")
def list_orders(request: Request) -> dict[str, Any]:
    return census_flow_service.list_orders(_params(request))


@census_router.get("/work-orders/{ref}")
@census_router.get("/orders/{ref}")
def get_order(ref: str) -> dict[str, Any]:
    try:
        return census_flow_service.get_order(ref)
    except CensusError as exc:
        return _error(exc)


@census_router.post("/work-orders/{ref}/start")
@census_router.post("/orders/{ref}/start")
def start_order(ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.start_order(ref, body)
    except CensusError as exc:
        return _error(exc)


@census_router.post("/work-orders/{ref}/submit-measure-and-start")
@census_router.post("/work-orders/{ref}/submit")
@census_router.post("/work-orders/{ref}/measure-and-start")
@census_router.post("/work-orders/{ref}/measure_and_start")
@census_router.post("/orders/{ref}/submit-measure-and-start")
def submit_measure_and_start(ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.submit_measure_and_start(ref, body)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/work-orders/{ref}/routing")
@census_router.get("/orders/{ref}/routing")
@census_router.get("/routing/{ref}")
def routing(ref: str) -> dict[str, Any]:
    try:
        return census_flow_service.routing(ref)
    except CensusError as exc:
        return _error(exc)


@census_router.post("/work-orders/{ref}/reassign")
@census_router.post("/orders/{ref}/reassign")
def reassign(ref: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.issue_reassignment(ref, body)
    except CensusError as exc:
        return _error(exc)


@census_router.get("/reassignments")
def list_reassignments() -> dict[str, Any]:
    return census_flow_service.list_reassignments()


@census_router.get("/reassignments/{no}")
def get_reassignment(no: str) -> dict[str, Any]:
    items = census_flow_service.list_reassignments()["items"]
    rec = next((r for r in items if r.get("reassign_no") == no), None)
    if rec is None:
        return {"ok": False, "message": f"改派单不存在：{no}"}
    return {"ok": True, "reassignment": rec, "改派单": rec}


# ── 补测 / 复测入口 ─────────────────────────────────────────────────


@census_router.get("/retests")
def list_retests(request: Request) -> dict[str, Any]:
    return census_flow_service.list_retests(_params(request))


@census_router.post("/retests")
def create_retest(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.create_retest(body)
    except CensusError as exc:
        return _error(exc)


@census_router.post("/retests/{retest_no}/submit")
def submit_retest(retest_no: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return census_flow_service.submit_retest(retest_no, body)
    except CensusError as exc:
        return _error(exc)


# ── 终检聚合：工艺回查 + 缺口复测入口 + 晚间接续判定 ─────────────────


@census_router.get("/scenario")
@census_router.get("/final-check")
def scenario_check() -> dict[str, Any]:
    return census_flow_service.final_check()


# ── 贴近既有模块路径的兼容入口（完整 /api 路径，在资源动态路由之前注册） ──

module_alias_router = APIRouter(tags=["普查签收-模块兼容入口"])
module_alias_router.add_api_route(
    "/api/damage_assess/batch-sign", batch_sign, methods=["POST"])
module_alias_router.add_api_route(
    "/api/damage_assess/batch_signoff", batch_sign, methods=["POST"])
module_alias_router.add_api_route(
    "/api/damage_assess/batch-signoff", batch_sign, methods=["POST"])
module_alias_router.add_api_route(
    "/api/damage_assess/trace", trace, methods=["GET"])
module_alias_router.add_api_route(
    "/api/restore_plan/from-signoff", create_craft, methods=["POST"])
module_alias_router.add_api_route(
    "/api/restore_plan/from_signoff", create_craft, methods=["POST"])
