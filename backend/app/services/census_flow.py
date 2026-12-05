"""普查批量签收 → 修复方案接收 → 测量修订 → 施工复核 → 现场工单开工 的领域服务。

业务规则（与任务场景一一对应）：
1. 同一次普查支持批量签收：把已经量过（有部位、有实测深度）的发现一并交出，
   按部位出具《普查签收单》和逐部位签收回执，交给修复方案编制人。
2. 缺少位置/部位或实测深度的发现不能进入本次签收，只登记为补测/复测条目。
3. 同一普查轮次里同一部位已签收后重送，幂等返回原签收单/回执，
   不会多生成一份施工待办（去重键：普查号 + 部位）。
4. 编制工艺时锁定的实测值（鼎足 3mm）凭“普查号 + 部位”可回查；
   迟到测量员的修订值（5mm）作为独立测量版本单独可见，不改写已锁定依据。
5. 修订进入实际施工复核；原值与新值都必须是合法测量。
6. 只有复核确认过的工艺才能在同一部位开工；在途现场工单可同时提交
   新测量与开始操作请求，开工闸门由复核状态决定。
7. 修订不足以撤销整项工艺时，晚间人员仍按原工单接续复核，无需领改派单；
   工艺被撤销/复核驳回且依据失效时才开具改派单。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

MODULE = "census_flow"

DEFAULT_CENSUS_NO = "PC-20261205-001"
DEFAULT_ORDER_NO = "XG-WO-20261205-001"
# 鼎足既有工艺适用的深度上限（毫米）：修订 3→5 仍在范围内，不撤整项工艺。
CRAFT_MAX_DEPTH_MM = 8.0

# 动作别名 → 内部动作
BATCH_ACTIONS = {"批量签收", "批量签收单", "普查批量签收", "签收普查", "批量交出", "batch-sign", "batch_sign"}
REVISE_ACTIONS = {"修订测量", "提交新测量", "测量修订", "迟到修订", "测量值修订", "revision"}
REMEASURE_ACTIONS = {"复测", "申请复测", "补测", "安排补测", "remeasure"}
CONFIRM_REVIEW_ACTIONS = {"复核确认", "施工复核确认", "复核通过", "确认复核", "review-confirm"}
REJECT_REVIEW_ACTIONS = {"复核驳回", "复核不通过", "驳回修订"}
START_ACTIONS = {"开始操作", "开始施工", "开始实施", "开工", "start"}
COMBINED_ACTIONS = {"提交新测量并开始操作", "新测量并开始操作", "测量并开始", "同时提交新测量和开始操作",
                   "submit-measure-and-start", "measure-and-start"}
REASSIGN_ACTIONS = {"开具改派单", "领改派单", "改派", "改派工单", "reassign"}


class CensusError(Exception):
    """业务校验错误：路由层统一转成 ok=False 的回执。"""


# ── 基础工具 ─────────────────────────────────────────────────────────


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def today_compact() -> str:
    return datetime.now().strftime("%Y%m%d")


def today_text() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def clean_mm(value: Any) -> int | float | None:
    """把 3 / "3" / "3mm" / "3毫米" / "0.5cm" 解析成毫米正数；非法返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        match = re.search(r"[-+]?\d+(?:\.\d+)?", text.replace(",", ""))
        if not match:
            return None
        num = float(match.group(0))
        low = text.lower()
        if "cm" in low or "厘米" in text or "公分" in text:
            num *= 10.0
    if not (num > 0) or num > 100000:
        return None
    return int(num) if float(num).is_integer() else round(num, 2)


def mm_text(value: Any) -> str:
    num = clean_mm(value)
    if num is None:
        return str(value if value is not None else "")
    return f"{num:g}毫米"


def pick(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """按候选键名取第一个非空值（兼容中英文字段）。"""
    for key in keys:
        if key in payload and payload[key] not in (None, "", [], {}):
            return payload[key]
    return default


def unwrap(payload: Any) -> dict[str, Any]:
    """兼容 {"values": {...}} 的登记包装与直接业务报文。"""
    if isinstance(payload, dict) and isinstance(payload.get("values"), dict) and len(payload) <= 3:
        inner = payload["values"]
        # 若外层同时带 action/remark，保留 action 供桥接判断
        merged = dict(inner)
        for k in ("action", "remark"):
            if k in payload and k not in merged:
                merged[k] = payload[k]
        return merged
    return payload if isinstance(payload, dict) else {}


def norm_part(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _records(rows: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [r for r in rows if r.get("kind") == kind]


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(r.get("id", 0)) for r in rows), default=0) + 1


def _next_biz_no(rows: list[dict[str, Any]], kind: str, field: str, prefix: str) -> str:
    """按同类记录已有序号生成业务单号，避免与种子单号冲突。"""
    max_seq = 0
    pattern = re.compile(r"(\d+)\s*$")
    for rec in _records(rows, kind):
        no = str(rec.get(field, "") or "")
        if no.startswith(prefix):
            match = pattern.search(no)
            if match:
                max_seq = max(max_seq, int(match.group(1)))
    return f"{prefix}{max_seq + 1:03d}"


def _find_by_ref(rows: list[dict[str, Any]], kind: str, ref: Any,
                 key_fields: tuple[str, ...] = ("no",)) -> dict[str, Any] | None:
    if ref is None:
        return None
    text = str(ref)
    for rec in _records(rows, kind):
        if str(rec.get("id")) == text:
            return rec
        for field in key_fields:
            for candidate in (rec.get(field), rec.get(field.replace("_no", "编号")),
                              rec.get(field.replace("no", "单号"))):
                if candidate is not None and str(candidate) == text:
                    return rec
    return None


# ── 领域服务 ────────────────────────────────────────────────────────


class CensusFlowService:
    MODULE = MODULE

    # ---------- 读取 ----------

    def _rows_now(self) -> list[dict[str, Any]]:
        return list(store.rows(MODULE))

    def overview(self) -> dict[str, Any]:
        rows = self._rows_now()
        findings = _records(rows, "finding")
        signed = [f for f in findings if f.get("signed")]
        complete = [f for f in findings if norm_part(f.get("part")) and clean_mm(f.get("depth_mm")) is not None]
        return {
            "ok": True,
            "modules": MODULE,
            "round_count": len(_records(rows, "round")),
            "census_rounds": [self.round_view(r) for r in _records(rows, "round")],
            "finding_count": len(findings),
            "depth_complete_count": len(complete),
            "signed_part_count": len(signed),
            "sheet_count": len(_records(rows, "sheet")),
            "receipt_count": len(_records(rows, "receipt")),
            "todo_count": len(_records(rows, "todo")),
            "craft_count": len(_records(rows, "craft")),
            "review_count": len(_records(rows, "review")),
            "pending_review_count": sum(1 for r in _records(rows, "review") if r.get("status") == "待复核"),
            "work_order_count": len(_records(rows, "work_order")),
            "in_transit_order_count": sum(1 for o in _records(rows, "work_order") if o.get("status") == "在途"),
            "reassignment_count": len(_records(rows, "reassignment")),
            "retest_count": len(_records(rows, "retest")),
            "retest_pending_count": sum(1 for r in _records(rows, "retest") if r.get("status") == "待复测"),
        }

    def round_view(self, r: dict[str, Any]) -> dict[str, Any]:
        return {k: r.get(k) for k in (
            "id", "kind", "status", "census_no", "普查号", "artifact", "关联藏品",
            "artifact_code", "藏品编号", "survey_date", "普查日期", "leader", "普查负责人",
            "batch_name", "普查批次", "remark", "is_default")}

    def list_rounds(self) -> dict[str, Any]:
        rounds = [self.round_view(r) for r in _records(self._rows_now(), "round")]
        return {"ok": True, "items": rounds, "total": len(rounds)}

    def get_round(self, census_no: str) -> dict[str, Any]:
        rows = self._rows_now()
        census = self._get_census(rows, census_no)
        if census is None:
            raise CensusError(f"普查号不存在：{census_no}")
        return {
            "ok": True,
            "round": self.round_view(census),
            "普查轮次": self.round_view(census),
            "findings": [self.finding_view(f) for f in _records(rows, "finding")
                         if f.get("census_no") == census.get("census_no")],
            "sheets": [self.sheet_view(s) for s in _records(rows, "sheet")
                       if s.get("census_no") == census.get("census_no")],
            "todos": [t for t in _records(rows, "todo") if t.get("census_no") == census.get("census_no")],
            "work_orders": [self.order_view(o) for o in _records(rows, "work_order")
                            if o.get("census_no") == census.get("census_no")],
            "retests": [r for r in _records(rows, "retest") if r.get("census_no") == census.get("census_no")],
        }

    def list_findings(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self._rows_now()
        census_no = pick(params, "census_no", "普查号")
        part = pick(params, "part", "部位")
        status = pick(params, "status")
        items = []
        for f in _records(rows, "finding"):
            if census_no and f.get("census_no") != str(census_no):
                continue
            if part and str(part) not in norm_part(f.get("part")) and str(part) not in norm_part(f.get("部位")):
                continue
            if status and f.get("status") != status:
                continue
            items.append(self.finding_view(f))
        return {"ok": True, "items": items, "total": len(items)}

    def get_finding(self, ref: str) -> dict[str, Any]:
        rows = self._rows_now()
        f = _find_by_ref(rows, "finding", ref, ("finding_no", "finding_id"))
        if f is None:
            # 允许用 普查号+部位 定位
            f = self._resolve_finding(rows, ref=None, census_no=DEFAULT_CENSUS_NO, part=ref)
        if f is None:
            raise CensusError(f"普查发现不存在：{ref}")
        return {"ok": True, "finding": self.finding_view(f), "发现": self.finding_view(f)}

    def finding_view(self, f: dict[str, Any]) -> dict[str, Any]:
        measurements = f.get("measurements") or []
        current = measurements[-1] if measurements else {}
        return {
            **f,
            "depth_mm": clean_mm(f.get("depth_mm")) if f.get("depth_mm") is not None else None,
            "实测深度": f.get("实测深度") or mm_text(f.get("depth_mm")) if f.get("depth_mm") is not None else (f.get("实测深度") or ""),
            "current_depth_mm": clean_mm(current.get("value_mm")) if current else clean_mm(f.get("depth_mm")),
            "measurement_versions": measurements,
            "version_count": len(measurements),
            "eligible_for_signoff": bool(norm_part(f.get("part") or f.get("部位"))
                                         and clean_mm(f.get("depth_mm")) is not None),
        }

    def list_sheets(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self._rows_now()
        census_no = pick(params, "census_no", "普查号")
        items = [self.sheet_view(s) for s in _records(rows, "sheet")
                 if not census_no or s.get("census_no") == str(census_no)]
        return {"ok": True, "items": items, "total": len(items)}

    def get_sheet(self, ref: str) -> dict[str, Any]:
        rows = self._rows_now()
        sheet = _find_by_ref(rows, "sheet", ref, ("sheet_no", "签收单号"))
        if sheet is None:
            sheet = self._get_sheet(rows, ref)
        if sheet is None:
            raise CensusError(f"普查签收单不存在：{ref}")
        return {"ok": True, "sheet": self.sheet_view(sheet), "签收单": self.sheet_view(sheet)}

    def sheet_view(self, s: dict[str, Any]) -> dict[str, Any]:
        lines = s.get("lines") or []
        return {
            **s,
            "line_count": len(lines),
            "part_count": len({norm_part(ln.get("part")) for ln in lines}),
            "groups": s.get("groups") or self._group_lines(lines),
        }

    def list_receipts(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self._rows_now()
        census_no = pick(params, "census_no", "普查号")
        part = pick(params, "part", "部位")
        items = []
        for r in _records(rows, "receipt"):
            if census_no and r.get("census_no") != str(census_no):
                continue
            if part and str(part) not in norm_part(r.get("part")):
                continue
            items.append(r)
        return {"ok": True, "items": items, "total": len(items)}

    def get_receipt(self, ref: str) -> dict[str, Any]:
        rows = self._rows_now()
        rec = _find_by_ref(rows, "receipt", ref, ("receipt_no", "回执编号"))
        if rec is None:
            raise CensusError(f"签收回执不存在：{ref}")
        return {"ok": True, "receipt": rec, "回执": rec}

    def list_todos(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self._rows_now()
        census_no = pick(params, "census_no", "普查号")
        part = pick(params, "part", "部位")
        items = [t for t in _records(rows, "todo")
                 if (not census_no or t.get("census_no") == str(census_no))
                 and (not part or str(part) in norm_part(t.get("part")))]
        return {"ok": True, "items": items, "total": len(items)}

    def list_crafts(self) -> dict[str, Any]:
        items = _records(self._rows_now(), "craft")
        return {"ok": True, "items": items, "total": len(items)}

    def get_craft(self, ref: str) -> dict[str, Any]:
        craft = _find_by_ref(self._rows_now(), "craft", ref, ("craft_no", "工艺编号"))
        if craft is None:
            raise CensusError(f"工艺依据不存在：{ref}")
        return {"ok": True, "craft": craft, "工艺": craft}

    def list_reviews(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self._rows_now()
        census_no = pick(params, "census_no", "普查号")
        part = pick(params, "part", "部位")
        order_no = pick(params, "order_no", "工单编号")
        items = [r for r in _records(rows, "review")
                 if (not census_no or r.get("census_no") == str(census_no))
                 and (not part or str(part) in norm_part(r.get("part")))
                 and (not order_no or r.get("order_no") == str(order_no))]
        return {"ok": True, "items": items, "total": len(items)}

    def list_orders(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self._rows_now()
        census_no = pick(params, "census_no", "普查号")
        part = pick(params, "part", "部位")
        items = [self.order_view(o) for o in _records(rows, "work_order")
                 if (not census_no or o.get("census_no") == str(census_no))
                 and (not part or str(part) in norm_part(o.get("part")))]
        return {"ok": True, "items": items, "total": len(items)}

    def get_order(self, ref: str) -> dict[str, Any]:
        order = self._resolve_order(self._rows_now(), ref)
        if order is None:
            raise CensusError(f"现场工单不存在：{ref}")
        return {"ok": True, "work_order": self.order_view(order), "工单": self.order_view(order)}

    def order_view(self, o: dict[str, Any]) -> dict[str, Any]:
        rows = self._rows_now()
        review = self._open_review_for_order(rows, o)
        routing = self._routing(rows, o)
        return {**o, "review": review, "routing": routing}

    def list_retests(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self._rows_now()
        census_no = pick(params, "census_no", "普查号")
        rtype = pick(params, "type", "类别")
        items = [r for r in _records(rows, "retest")
                 if (not census_no or r.get("census_no") == str(census_no))
                 and (not rtype or str(rtype) in str(r.get("type", "")))]
        return {"ok": True, "items": items, "total": len(items)}

    def list_reassignments(self) -> dict[str, Any]:
        items = _records(self._rows_now(), "reassignment")
        return {"ok": True, "items": items, "total": len(items)}

    # ---------- 普查轮次 / 发现登记 ----------

    def create_round(self, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            census_no = str(pick(p, "census_no", "普查号", "censusNo") or f"PC-{today_compact()}-{_next_id(rows):03d}")
            if self._get_census(rows, census_no) is not None:
                raise CensusError(f"普查号已存在：{census_no}")
            round_rec = {
                "id": _next_id(rows), "kind": "round", "status": str(pick(p, "status") or "普查进行中"),
                "census_no": census_no, "普查号": census_no,
                "artifact": str(pick(p, "artifact", "关联藏品", "藏品名称") or ""),
                "关联藏品": str(pick(p, "artifact", "关联藏品", "藏品名称") or ""),
                "artifact_code": pick(p, "artifact_code", "藏品编号") or "",
                "藏品编号": pick(p, "artifact_code", "藏品编号") or "",
                "survey_date": str(pick(p, "survey_date", "普查日期") or today_text()),
                "普查日期": str(pick(p, "survey_date", "普查日期") or today_text()),
                "leader": pick(p, "leader", "普查负责人") or "", "普查负责人": pick(p, "leader", "普查负责人") or "",
                "batch_name": pick(p, "batch_name", "普查批次") or "同批普查",
                "普查批次": pick(p, "batch_name", "普查批次") or "同批普查",
                "remark": pick(p, "remark", "备注说明") or "",
                "is_default": False,
            }
            rows.append(round_rec)
            return {"ok": True, "message": f"普查轮次 {census_no} 已登记",
                    "round": self.round_view(round_rec), "普查号": census_no}

    def create_finding(self, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            census_no = self._resolve_census_no(rows, p)
            round_rec = self._get_census(rows, census_no)
            if round_rec is None:
                round_rec = self._new_round(rows, census_no, p)
                rows.append(round_rec)
            finding = self._build_finding(rows, census_no, p)
            rows.append(finding)
            return {"ok": True, "message": f"普查发现 {finding['finding_no']} 已登记",
                    "finding": self.finding_view(finding), "发现": self.finding_view(finding),
                    "finding_no": finding["finding_no"]}

    # ---------- 批量签收（核心） ----------

    def batch_sign(self, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            census_no = self._resolve_census_no(rows, p)
            round_rec = self._get_census(rows, census_no)
            if round_rec is None:
                round_rec = self._new_round(rows, census_no, p)
                rows.append(round_rec)

            recipient = str(pick(p, "recipient", "接收人", "编制人", "方案编制人", "交给")
                            or round_rec.get("recipient") or "修复方案编制人")
            signer = str(pick(p, "signer", "签收人", "批量签收人") or round_rec.get("leader") or "普查组")

            selected = self._select_findings(rows, census_no, p)
            sheet = self._get_sheet(rows, census_no)
            if sheet is None:
                sheet = self._new_sheet(rows, round_rec, census_no, recipient, signer)
                rows.append(sheet)
            else:
                sheet["recipient"] = recipient
                sheet["接收人"] = recipient

            newly_signed: list[dict[str, Any]] = []
            resent: list[dict[str, Any]] = []
            deferred: list[dict[str, Any]] = []
            created_receipts: list[dict[str, Any]] = []
            created_todos: list[dict[str, Any]] = []

            for finding, inline in selected:
                if finding is None:
                    finding = self._build_finding(rows, census_no, inline or p)
                    rows.append(finding)
                part = norm_part(finding.get("part") or finding.get("部位") or finding.get("location_part"))
                depth = clean_mm(finding.get("depth_mm"))
                if not part:
                    deferred.append(self._defer_finding(rows, finding, "缺少病害部位/位置，不能在本次交给修复编制，须留待补测"))
                    continue
                if depth is None:
                    deferred.append(self._defer_finding(
                        rows, finding, f"缺少实测深度或深度非法（{finding.get('实测深度') or '空'}），须留待补测"))
                    continue

                line = self._find_line(sheet, finding, part)
                if line is not None:
                    # 同一轮次已签收部位重送：幂等返回，不新增待办
                    view = dict(line)
                    view.update({"resent": True, "duplicate": True, "newly_signed": False,
                                "message": "该部位本轮已签收，重送沿用原签收单与施工待办"})
                    resent.append(view)
                    continue

                receipt = self._make_receipt(rows, sheet, finding, census_no, recipient)
                rows.append(receipt)
                created_receipts.append(receipt)
                todo = self._make_todo(rows, finding, receipt, census_no)
                rows.append(todo)
                created_todos.append(todo)
                line = self._make_line(sheet, finding, receipt, todo)
                sheet.setdefault("lines", []).append(line)
                finding["status"] = "已签收"
                finding["signed"] = True
                finding["signed_at"] = now_text()
                finding["sheet_no"] = sheet["sheet_no"]
                finding["receipt_no"] = receipt["receipt_no"]
                finding["todo_no"] = todo["todo_no"]
                newly_signed.append(dict(line, newly_signed=True))

            sheet["groups"] = self._group_lines(sheet.get("lines") or [])
            sheet["status"] = "已出具"
            sheet["signed_at"] = sheet.get("signed_at") or now_text()
            sheet["updated_at"] = now_text()

            all_todos = [t for t in _records(rows, "todo") if t.get("census_no") == census_no]
            all_receipts = [r for r in _records(rows, "receipt") if r.get("census_no") == census_no]
            sheet_view = self.sheet_view(sheet)
            message = (f"批量签收完成：新签收 {len(newly_signed)} 个部位并按部位出具普查签收单；"
                       f"重送已签收部位 {len(resent)} 个（未重复生成施工待办）；"
                       f"缺位置/深度暂缓交付、留待补测 {len(deferred)} 项。")
            return {
                "ok": True,
                "message": message,
                "action": "批量签收",
                "census_no": census_no, "普查号": census_no,
                "sheet": sheet_view, "签收单": sheet_view,
                "sheet_no": sheet["sheet_no"], "签收单号": sheet["sheet_no"],
                "recipient": recipient, "交给": recipient,
                "signed": newly_signed, "newly_signed": newly_signed,
                "receipts": all_receipts, "本次回执": created_receipts,
                "resent": resent, "duplicates": resent, "重送": resent,
                "deferred": deferred, "补测": deferred, "暂缓交付": deferred,
                "todos": all_todos, "todos_created": created_todos,
                "todo_count": len(all_todos),
                "grouped_by_part": sheet_view["groups"],
                "counts": {"newly_signed": len(newly_signed), "resent": len(resent),
                           "deferred": len(deferred), "todo_total": len(all_todos)},
            }

    # ---------- 测量修订 / 复测 ----------

    def add_measurement(self, ref: str, payload: dict[str, Any], kind: str = "修订") -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            finding = self._resolve_finding(rows, ref=ref,
                                            census_no=pick(p, "census_no", "普查号"),
                                            part=pick(p, "part", "部位"))
            if finding is None:
                raise CensusError(f"普查发现不存在：{ref}")
            measurement = self._append_measurement(rows, finding, p, kind)
            review = None
            if kind == "修订":
                review = self._ensure_review(rows, finding, measurement, p)
            return {
                "ok": True,
                "message": f"{finding.get('part')} 部位测量{kind}已登记：{measurement['value_text']}"
                           + ("，已进入实际施工复核" if review else ""),
                "finding": self.finding_view(finding),
                "measurement": measurement, "新测量": measurement,
                "revision": measurement if kind == "修订" else None,
                "review": review, "施工复核": review,
                "trace": self._trace_payload(rows, finding.get("census_no"), finding.get("part")),
            }

    def remeasure(self, ref: str, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            finding = self._resolve_finding(rows, ref=ref,
                                            census_no=pick(p, "census_no", "普查号"),
                                            part=pick(p, "part", "部位"))
            if finding is None:
                raise CensusError(f"普查发现不存在：{ref}")
            retest = self._ensure_retest(rows, finding, rtype="复测",
                                         reason=str(pick(p, "reason", "复测原因") or "复测入口发起复测"))
            measurement = None
            if pick(p, "depth_mm", "实测深度", "value_mm", "depth") is not None:
                measurement = self._append_measurement(rows, finding, p, "复测")
                retest["status"] = "已复测"
                retest["measured_at"] = now_text()
                retest["measurement_no"] = measurement["measurement_no"]
            return {"ok": True,
                    "message": f"{finding.get('part')} 部位复测入口已受理（{retest['retest_no']}）",
                    "retest": retest, "复测单": retest,
                    "measurement": measurement,
                    "finding": self.finding_view(finding)}

    def submit_retest(self, retest_no: str, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            retest = _find_by_ref(rows, "retest", retest_no, ("retest_no", "复测单号"))
            if retest is None:
                raise CensusError(f"复测单不存在：{retest_no}")
            finding = self._resolve_finding(rows, ref=retest.get("finding_no"))
            measurement = None
            if finding is not None and pick(p, "depth_mm", "实测深度", "value_mm", "depth") is not None:
                measurement = self._append_measurement(rows, finding, p, "复测")
            retest["status"] = "已复测"
            retest["measured_at"] = now_text()
            retest["result"] = p.get("result") or (measurement["value_text"] if measurement else "")
            if measurement:
                retest["measurement_no"] = measurement["measurement_no"]
            return {"ok": True, "message": f"复测单 {retest_no} 已提交结果",
                    "retest": retest, "measurement": measurement}

    def create_retest(self, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            census_no = self._resolve_census_no(rows, p)
            finding = None
            ref = pick(p, "finding_no", "finding_id", "finding_ref")
            if ref:
                finding = self._resolve_finding(rows, ref=str(ref))
            part = norm_part(pick(p, "part", "部位"))
            if finding is None and part:
                finding = self._resolve_finding(rows, census_no=census_no, part=part)
            if finding is None:
                # 允许为尚未登记的部位建补测条目
                finding = {"census_no": census_no, "part": part or "未定位部位",
                           "disease_type": pick(p, "disease_type", "病害类型") or "未知病害",
                           "depth_mm": None, "measurements": []}
            rtype = str(pick(p, "type", "类别") or "补测")
            retest = self._ensure_retest(rows, finding, rtype=rtype,
                                        reason=str(pick(p, "reason", "原因") or f"{rtype}：位置或实测深度待补"))
            return {"ok": True, "message": f"{rtype}条目 {retest['retest_no']} 已建立",
                    "retest": retest, "复测单": retest}

    # ---------- 工艺编制接收签收 ----------

    def create_craft(self, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            census_no = self._resolve_census_no(rows, p)
            part = norm_part(pick(p, "part", "部位"))
            receipt_no = pick(p, "receipt_no", "回执编号", "签收单号")
            line = None
            if receipt_no:
                receipt = _find_by_ref(rows, "receipt", str(receipt_no), ("receipt_no", "回执编号"))
                if receipt is not None:
                    line = self._line_from_receipt(receipt)
            if line is None and part:
                line = self._find_line_by_part(rows, census_no, part)
            if line is None:
                raise CensusError("修复方案必须按普查签收单接收发现：请提供已签收的签收单号或普查号+部位")
            if not line.get("depth_mm"):
                raise CensusError("签收部位缺少实测深度，不能作为工艺编制依据")

            compiler = str(pick(p, "compiler", "编制人") or "徐志强")
            craft_name = str(pick(p, "craft_name", "修复工艺", "工艺名称")
                             or f"{line.get('disease_type')}修复工艺")
            craft_no = _next_biz_no(rows, "craft", "craft_no", f"GY-{today_compact()}-")
            basis_value = clean_mm(line.get("depth_mm"))
            craft = {
                "id": _next_id(rows), "kind": "craft", "status": str(pick(p, "status") or "已编制"),
                "craft_no": craft_no, "工艺编号": craft_no,
                "census_no": census_no, "普查号": census_no,
                "finding_no": line.get("finding_no"),
                "receipt_no": line.get("receipt_no"),
                "sheet_no": line.get("sheet_no") or self._sheet_no_for(rows, census_no),
                "artifact": pick(p, "artifact", "关联藏品") or "青铜鼎",
                "关联藏品": pick(p, "artifact", "关联藏品") or "青铜鼎",
                "plan_ref": pick(p, "plan_ref", "关联方案") or f"按普查签收单编制（{craft_no}）",
                "goal": str(pick(p, "goal", "修复目标") or f"修复{line.get('part')}的{line.get('disease_type')}"),
                "修复目标": str(pick(p, "goal", "修复目标") or f"修复{line.get('part')}的{line.get('disease_type')}"),
                "craft_name": craft_name, "修复工艺": craft_name,
                "materials": str(pick(p, "materials", "所用材料") or ""),
                "所用材料": str(pick(p, "materials", "所用材料") or ""),
                "steps": str(pick(p, "steps", "操作步骤") or ""),
                "操作步骤": str(pick(p, "steps", "操作步骤") or ""),
                "compiler": compiler, "编制人": compiler,
                "compiled_at": now_text(), "编制日期": today_text(),
                "basis": {"census_no": census_no, "普查号": census_no,
                          "part": line.get("part"), "部位": line.get("part"),
                          "receipt_no": line.get("receipt_no"),
                          "measurement_no": line.get("measurement_no"),
                          "value_mm": basis_value, "depth_mm": basis_value,
                          "text": mm_text(basis_value), "实测深度": mm_text(basis_value),
                          "source": "普查签收单实测值", "pinned": True},
                "basis_value_mm": basis_value, "basis_text": mm_text(basis_value),
                "applicable_max_depth_mm": float(pick(p, "max_depth_mm", "工艺适用深度上限") or CRAFT_MAX_DEPTH_MM),
                "confirmed": False, "review_state": "待施工复核",
                "confirmed_basis_value_mm": None,
                "versions": [{"version": 1, "craft_name": craft_name,
                              "basis_value_mm": basis_value, "basis_text": mm_text(basis_value),
                              "compiler": compiler, "at": now_text(),
                              "note": f"修复方案编制按普查签收单接收{line.get('part')}发现，采用回执实测值"}],
                "mirrored_plan_id": None,
                "remark": pick(p, "remark", "备注说明") or "",
            }
            rows.append(craft)

            # 关联同部位在途工单
            for order in _records(rows, "work_order"):
                if order.get("census_no") == census_no and norm_part(order.get("part")) == norm_part(line.get("part")):
                    order["craft_no"] = craft_no
                    order["receipt_no"] = line.get("receipt_no")
                    order["finding_no"] = line.get("finding_no")

            mirror_id = self._mirror_restore_plan(rows, craft)
            craft["mirrored_plan_id"] = mirror_id
            return {"ok": True,
                    "message": f"修复方案编制已按普查签收单接收 {line.get('part')} 发现，工艺依据锁定 {mm_text(basis_value)}",
                    "craft": craft, "工艺": craft, "craft_no": craft_no,
                    "basis": craft["basis"]}

    # ---------- 回查：普查号 + 部位 ----------

    def trace(self, params: dict[str, Any]) -> dict[str, Any]:
        rows = self._rows_now()
        census_no = str(pick(params, "census_no", "普查号") or DEFAULT_CENSUS_NO)
        part = norm_part(pick(params, "part", "部位"))
        finding = self._resolve_finding(rows, ref=pick(params, "finding_id", "finding_no", "finding_ref"),
                                        census_no=census_no, part=part)
        if finding is None and part:
            finding = self._resolve_finding(rows, ref=part)
        if finding is None:
            raise CensusError(f"未能凭普查号 {census_no} + 部位 {part} 定位普查发现")
        payload = self._trace_payload(rows, census_no, finding.get("part"))
        # 既保留 trace 嵌套对象，也把关键字段摊到顶层，方便不同调用方取值
        return {"ok": True, **payload, "trace": payload,
                "census_no": census_no, "普查号": census_no,
                "part": finding.get("part"), "部位": finding.get("part")}

    def _trace_payload(self, rows: list[dict[str, Any]], census_no: str, part: str) -> dict[str, Any]:
        finding = self._resolve_finding(rows, census_no=census_no, part=part)
        if finding is None:
            return {}
        fv = self.finding_view(finding)
        line = self._find_line_by_part(rows, census_no, part)
        receipt = self._find_receipt_for(rows, census_no, part, finding.get("finding_no"))
        craft = self._craft_for_part(rows, census_no, part, line or receipt)
        reviews = [r for r in _records(rows, "review")
                   if r.get("census_no") == census_no and norm_part(r.get("part")) == norm_part(part)]
        orders = [o for o in _records(rows, "work_order")
                  if o.get("census_no") == census_no and norm_part(o.get("part")) == norm_part(part)]
        retests = [r for r in _records(rows, "retest")
                   if r.get("census_no") == census_no and norm_part(r.get("part")) == norm_part(part)]
        measurements = finding.get("measurements") or []
        original = next((m for m in measurements if m.get("kind") == "初测"), measurements[0] if measurements else None)
        revisions = [m for m in measurements if m.get("kind") in ("修订", "复测")]
        signed_value = None
        if line:
            signed_value = {"value_mm": clean_mm(line.get("depth_mm")), "text": line.get("depth_text") or mm_text(line.get("depth_mm")),
                           "receipt_no": line.get("receipt_no"), "measurement_no": line.get("measurement_no"),
                           "signed_at": line.get("signed_at")}
        elif receipt:
            signed_value = {"value_mm": clean_mm(receipt.get("depth_mm")), "text": receipt.get("depth_text"),
                            "receipt_no": receipt.get("receipt_no"), "measurement_no": receipt.get("measurement_no"),
                            "signed_at": receipt.get("issued_at")}
        used_basis = None
        if craft:
            used_basis = {
                "craft_no": craft.get("craft_no"), "craft_name": craft.get("craft_name"),
                "修复工艺": craft.get("修复工艺"), "compiler": craft.get("compiler"), "编制人": craft.get("编制人"),
                "compiled_at": craft.get("compiled_at"),
                "basis_value_mm": (craft.get("basis") or {}).get("value_mm", craft.get("basis_value_mm")),
                "basis_text": (craft.get("basis") or {}).get("text", craft.get("basis_text")),
                "pinned": True, "confirmed": craft.get("confirmed"),
                "review_state": craft.get("review_state"),
                "confirmed_basis_value_mm": craft.get("confirmed_basis_value_mm"),
                "craft_versions": craft.get("versions"),
            }
        open_review = next((r for r in reviews if r.get("status") == "待复核"), None)
        order = orders[0] if orders else None
        return {
            "census_no": census_no, "普查号": census_no,
            "part": part, "部位": part,
            "artifact": finding.get("artifact"),
            "finding": fv,
            "signed_value": signed_value,
            "已签收实测值": signed_value,
            "original_measurement": original, "原值": original,
            "used_basis": used_basis, "已用于编制工艺的实测依据": used_basis,
            "measurements": measurements, "measurement_history": measurements,
            "revisions": revisions, "修订值": revisions, "修订记录单独可见": revisions,
            "current_value_mm": fv.get("current_depth_mm"),
            "review": open_review or (reviews[-1] if reviews else None),
            "reviews": reviews, "施工复核": reviews,
            "work_order": self.order_view(order) if order else None,
            "work_orders": [self.order_view(o) for o in orders],
            "retest_entries": retests, "复测入口": retests,
            "todo": next((t for t in _records(rows, "todo")
                          if t.get("census_no") == census_no and norm_part(t.get("part")) == norm_part(part)), None),
        }

    # ---------- 施工复核 ----------

    def confirm_review(self, review_no: str, payload: dict[str, Any], decision: str = "确认") -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            review = _find_by_ref(rows, "review", review_no, ("review_no", "复核单号"))
            if review is None:
                raise CensusError(f"施工复核单不存在：{review_no}")
            if review.get("status") != "待复核":
                raise CensusError(f"复核单 {review_no} 当前状态为 {review.get('status')}，不能重复确认")
            reviewer = str(pick(p, "reviewer", "复核人", "审核人") or "施工复核组")
            confirmed_value = clean_mm(pick(p, "confirmed_depth_mm", "确认深度", "confirmed_value_mm")
                                       or review.get("to_value_mm"))
            if decision == "驳回":
                review.update({"status": "已驳回", "decision": "驳回", "reviewer": reviewer,
                               "reviewed_at": now_text(),
                               "note": pick(p, "note", "意见") or "复核驳回修订测量"})
                craft = self._craft_for_part(rows, review.get("census_no"), review.get("part"))
                if craft is not None:
                    if pick(p, "withdraw_craft", "撤销工艺") in (True, "true", "True", "是"):
                        craft["status"] = "已撤销"
                        craft["review_state"] = "工艺已撤销"
                    else:
                        craft["confirmed"] = True
                        craft["review_state"] = "复核驳回修订，维持原工艺（原依据已确认）"
                        craft["confirmed_basis_value_mm"] = review.get("from_value_mm")
                for order in _records(rows, "work_order"):
                    if order.get("order_no") == review.get("order_no"):
                        order["review_status"] = "复核驳回"
                return {"ok": True, "message": f"复核单 {review_no} 已驳回",
                        "review": review, "施工复核": review,
                        "routing": self._routing(rows, self._resolve_order(rows, review.get("order_no")))}

            review.update({"status": "已确认", "decision": "确认", "reviewer": reviewer,
                           "reviewed_at": now_text(),
                           "confirmed_value_mm": confirmed_value,
                           "note": pick(p, "note", "复核意见")
                                   or f"复核确认修订测量值 {mm_text(confirmed_value)} 合法，工艺可用于同部位开工"})
            craft = self._craft_for_part(rows, review.get("census_no"), review.get("part"))
            if craft is not None:
                craft["confirmed"] = True
                craft["review_state"] = "复核确认通过"
                craft["confirmed_basis_value_mm"] = confirmed_value
                craft.setdefault("versions", []).append({
                    "version": len(craft.get("versions") or []) + 1,
                    "craft_name": craft.get("craft_name"),
                    "basis_value_mm": (craft.get("basis") or {}).get("value_mm", craft.get("basis_value_mm")),
                    "basis_text": (craft.get("basis") or {}).get("text", craft.get("basis_text")),
                    "confirmed_revision_value_mm": confirmed_value,
                    "review_no": review["review_no"], "reviewer": reviewer, "at": now_text(),
                    "note": f"施工复核确认修订值 {mm_text(confirmed_value)}；原编制依据 {craft.get('basis_text')} 保留可回查"})
                if pick(p, "dosage_adjustment", "用量调整"):
                    craft["materials"] = f"{craft.get('materials','')}；复核用量调整：{pick(p, 'dosage_adjustment', '用量调整')}"
                    craft["所用材料"] = craft["materials"]
            order = self._resolve_order(rows, review.get("order_no"))
            if order is not None:
                order["review_status"] = "已确认"
                order["pending_review_no"] = None
                order.setdefault("events", []).append(
                    {"at": now_text(), "type": "review_confirmed",
                     "note": f"施工复核 {review['review_no']} 确认，工艺满足同部位开工条件"})
            return {"ok": True,
                    "message": f"施工复核已确认（{mm_text(confirmed_value)}），对应工艺可用于同一部位开工",
                    "review": review, "施工复核": review,
                    "craft": craft, "routing": self._routing(rows, order)}

    # ---------- 现场工单 / 开工 / 复合提交 / 路由 / 改派 ----------

    def create_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            census_no = self._resolve_census_no(rows, p)
            part = norm_part(pick(p, "part", "部位"))
            line = self._find_line_by_part(rows, census_no, part) if part else None
            craft = self._craft_for_part(rows, census_no, part) if part else None
            order_no = str(pick(p, "order_no", "工单编号", "现场工单号")
                           or _next_biz_no(rows, "work_order", "order_no", f"XG-WO-{today_compact()}-"))
            if self._resolve_order(rows, order_no) is not None:
                raise CensusError(f"现场工单已存在：{order_no}")
            crew = str(pick(p, "crew", "班组", "crew_name") or "晚班修复一组")
            members = pick(p, "crew_members", "晚间人员", "人员") or ["徐志强", "周磊", "吴迪"]
            if isinstance(members, str):
                members = [m.strip() for m in re.split(r"[、,，/]", members) if m.strip()]
            order = {
                "id": _next_id(rows), "kind": "work_order",
                "status": str(pick(p, "status") or "在途"),
                "order_no": order_no, "工单编号": order_no, "现场工单号": order_no,
                "title": pick(p, "title") or f"青铜鼎{part}晚间修复现场工单",
                "census_no": census_no, "普查号": census_no,
                "part": part, "部位": part,
                "finding_no": (line or {}).get("finding_no") or (craft or {}).get("finding_no"),
                "craft_no": (craft or {}).get("craft_no") or pick(p, "craft_no", "工艺编号"),
                "receipt_no": (line or {}).get("receipt_no") or (craft or {}).get("receipt_no"),
                "artifact": pick(p, "artifact", "关联藏品") or "青铜鼎", "关联藏品": "青铜鼎",
                "plan_ref": pick(p, "plan_ref", "关联方案") or (craft or {}).get("plan_ref") or "青铜鼎修复方案",
                "crew": crew, "班组": crew, "crew_members": members, "晚间人员": members,
                "shift": pick(p, "shift", "班次") or "晚间",
                "班次": pick(p, "shift", "班次") or "2026-12-05 晚间班 20:00-24:00",
                "scheduled_at": pick(p, "scheduled_at", "计划时间") or f"{today_text()} 20:00",
                "dispatcher": pick(p, "dispatcher", "派工人", "编制人") or "徐志强（方案编制人）",
                "site": pick(p, "site", "现场地点") or "省博物馆青铜器修复室",
                "现场地点": pick(p, "site", "现场地点") or "省博物馆青铜器修复室",
                "dispatch_status": "已领取在途",
                "stage": "工单已领取，尚未开始操作",
                "picked_up": True, "picked_up_by": crew, "picked_up_at": now_text(),
                "created_at": now_text(),
                "review_status": "无修订", "pending_review_no": None, "reassignment_no": None,
                "started_at": None, "operator": None,
                "events": [{"at": now_text(), "type": "created", "note": "现场工单开具并由班组领取"}],
                "remark": pick(p, "remark", "备注说明") or "",
            }
            rows.append(order)
            return {"ok": True, "message": f"现场工单 {order_no} 已登记（状态：{order['status']}）",
                    "work_order": self.order_view(order), "工单": self.order_view(order)}

    def start_order(self, order_ref: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        p = unwrap(payload or {})
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            order = self._resolve_order(rows, order_ref)
            if order is None:
                raise CensusError(f"现场工单不存在：{order_ref}")
            return self._do_start(rows, order, p)

    def submit_measure_and_start(self, order_ref: str, payload: dict[str, Any]) -> dict[str, Any]:
        """同一请求内同时提交新测量（修订）与开始操作请求；原子处理。"""
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            order = self._resolve_order(rows, order_ref)
            if order is None:
                raise CensusError(f"现场工单不存在：{order_ref}")
            census_no = order.get("census_no") or self._resolve_census_no(rows, p)
            part = order.get("part") or norm_part(pick(p, "part", "部位"))
            finding = self._resolve_finding(rows, ref=pick(p, "finding_no", "finding_id"),
                                            census_no=census_no, part=part)
            measurement_resp = None
            review = None
            measure_payload = pick(p, "new_measurement", "measurement", "new_measure", "revision", "新测量")
            has_measure = measure_payload not in (None, {}, []) or pick(
                p, "depth_mm", "实测深度", "value_mm", "depth", "新实测深度") is not None
            if has_measure and finding is not None:
                mp = dict(measure_payload) if isinstance(measure_payload, dict) else {}
                # 允许扁平报文直接携带深度/测量人
                for k in ("depth_mm", "实测深度", "value_mm", "depth", "surveyor", "测量人",
                          "measured_at", "测量时间", "method", "测量方法", "instrument", "测量器具",
                          "measurement_no", "reason", "原因", "legal", "合法测量"):
                    if k in p and k not in mp:
                        mp[k] = p[k]
                measurement = self._append_measurement(rows, finding, mp, "修订")
                review = self._ensure_review(rows, finding, measurement, mp, order=order)
                measurement_resp = measurement
            elif has_measure and finding is None:
                raise CensusError("提交新测量失败：找不到工单对应的普查部位发现")

            start_payload = pick(p, "start_request", "start", "开始操作请求")
            sp = dict(start_payload) if isinstance(start_payload, dict) else {}
            for k in ("operator", "操作人", "operator_name", "remark", "备注"):
                if k in p and k not in sp:
                    sp[k] = p[k]
            start_resp = self._do_start(rows, order, sp, allow_register_only=True)

            routing = self._routing(rows, order)
            message = "已同时受理新测量与开始操作请求；"
            if measurement_resp:
                message += f"新测量 {measurement_resp['value_text']} 已登记并进入施工复核；"
            if start_resp.get("started"):
                message += "复核条件已满足，工单已开工。"
            else:
                message += f"开工请求暂未放行：{start_resp.get('reason')}"
            return {
                "ok": True, "message": message, "action": "同时提交新测量和开始操作请求",
                "order_no": order.get("order_no"), "工单编号": order.get("order_no"),
                "work_order": self.order_view(order), "工单": self.order_view(order),
                "measurement": measurement_resp, "新测量": measurement_resp,
                "review": review, "施工复核": review,
                "start": start_resp, "开始操作": start_resp,
                "started": bool(start_resp.get("started")),
                "start_blocked": bool(start_resp.get("blocked")),
                "routing": routing, "接续判定": routing,
            }

    def routing(self, order_ref: str) -> dict[str, Any]:
        rows = self._rows_now()
        order = self._resolve_order(rows, order_ref)
        if order is None:
            raise CensusError(f"现场工单不存在：{order_ref}")
        return {"ok": True, "routing": self._routing(rows, order),
                "work_order": self.order_view(order)}

    def issue_reassignment(self, order_ref: str, payload: dict[str, Any]) -> dict[str, Any]:
        p = unwrap(payload)
        with store.edit(MODULE):
            rows = store.rows(MODULE)
            order = self._resolve_order(rows, order_ref)
            if order is None:
                raise CensusError(f"现场工单不存在：{order_ref}")
            existing = next((r for r in _records(rows, "reassignment")
                             if r.get("original_order_no") == order.get("order_no")
                             and r.get("status") != "已撤销"), None)
            if existing is not None and not p.get("resend"):
                return {"ok": True, "message": f"改派单 {existing['reassign_no']} 已存在，无需重复开具",
                        "reassignment": existing, "改派单": existing, "duplicate": True}
            no = str(pick(p, "reassign_no", "改派单号")
                     or _next_biz_no(rows, "reassignment", "reassign_no", f"GP-{today_compact()}-"))
            rec = {
                "id": _next_id(rows), "kind": "reassignment", "status": "已开具",
                "reassign_no": no, "改派单号": no,
                "original_order_no": order.get("order_no"), "原工单编号": order.get("order_no"),
                "order_no": order.get("order_no"),
                "census_no": order.get("census_no"), "普查号": order.get("census_no"),
                "part": order.get("part"), "部位": order.get("part"),
                "reason": str(pick(p, "reason", "改派原因") or "测量依据变化/工艺需改派，晚间人员凭改派单接续"),
                "assignee": str(pick(p, "assignee", "新班组", "承接人") or "应急修复二组"),
                "new_crew_members": pick(p, "crew_members", "人员") or ["郑工", "冯工"],
                "issued_by": pick(p, "issued_by", "开具人") or "修复方案编制人",
                "issued_at": now_text(),
                "entry": {"method": "GET", "path": f"/api/census/reassignments/{no}"},
            }
            rows.append(rec)
            order["reassignment_no"] = no
            order.setdefault("events", []).append({"at": now_text(), "type": "reassigned",
                                                    "note": f"开具改派单 {no}，承接：{rec['assignee']}"})
            return {"ok": True, "message": f"改派单 {no} 已开具",
                    "reassignment": rec, "改派单": rec}

    def final_check(self) -> dict[str, Any]:
        """同一轮终检：已写工艺回查 + 缺口复测入口 + 晚间工单接续判定 一次核对。"""
        rows = self._rows_now()
        census_no = DEFAULT_CENSUS_NO
        dingzu = self._trace_payload(rows, census_no, "鼎足")
        notch = self._trace_payload(rows, census_no, "鼎口沿")
        order = self._resolve_order(rows, DEFAULT_ORDER_NO)
        routing = self._routing(rows, order) if order else None
        dingzu_todos = [t for t in _records(rows, "todo")
                        if t.get("census_no") == census_no and norm_part(t.get("part")) == "鼎足"]
        return {
            "ok": True,
            "census_no": census_no, "普查号": census_no,
            "artifact": "青铜鼎",
            "three_depth_parts": [
                {"part": t.get("part"), "depth_mm": (t.get("signed_value") or {}).get("value_mm")
                 or (t.get("finding") or {}).get("depth_mm")}
                for t in (dingzu, notch, self._trace_payload(rows, census_no, "鼎腹"))
            ],
            "dingzu_trace": dingzu,
            "已写工艺回查": {
                "census_no": census_no, "part": "鼎足",
                "craft_no": (dingzu.get("used_basis") or {}).get("craft_no"),
                "still_used_value_mm": (dingzu.get("used_basis") or {}).get("basis_value_mm"),
                "still_used_text": (dingzu.get("used_basis") or {}).get("basis_text"),
                "latest_revision": (dingzu.get("revisions") or [{}])[-1] if dingzu.get("revisions") else None,
            },
            "notch_retest_entry": notch.get("retest_entries"),
            "缺口复测入口": notch.get("retest_entries"),
            "work_order": self.order_view(order) if order else None,
            "evening_routing": routing, "晚间接续判定": routing,
            "dingzu_todo_count": len(dingzu_todos),
            "dingzu_todo_dedupe_keys": sorted({t.get("dedupe_key") for t in dingzu_todos}),
        }

    # ---------- 通用动作桥接（供 /api/{module}/{id}/actions 使用） ----------

    def bridge_action(self, entry_id: int | None, action: str, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        try:
            if action in BATCH_ACTIONS:
                resp = self.batch_sign(values)
                return resp, resp["message"]
            if action in REVISE_ACTIONS:
                ref = values.get("finding_no") or values.get("finding_id") or values.get("finding_ref") or entry_id \
                    or self._default_finding_ref(values, "鼎足")
                resp = self.add_measurement(str(ref), values, "修订")
                return resp, resp["message"]
            if action in REMEASURE_ACTIONS:
                if values.get("retest_no"):
                    resp = self.submit_retest(str(values["retest_no"]), values)
                else:
                    ref = values.get("finding_no") or values.get("finding_id") or entry_id or self._default_finding_ref(values)
                    resp = self.remeasure(str(ref), values)
                return resp, resp["message"]
            if action in CONFIRM_REVIEW_ACTIONS:
                review_no = values.get("review_no") or self._open_review_no(values)
                resp = self.confirm_review(str(review_no), values, "确认")
                return resp, resp["message"]
            if action in REJECT_REVIEW_ACTIONS:
                review_no = values.get("review_no") or self._open_review_no(values)
                resp = self.confirm_review(str(review_no), values, "驳回")
                return resp, resp["message"]
            if action in COMBINED_ACTIONS:
                order_ref = values.get("order_no") or values.get("工单编号") or values.get("order_ref") or entry_id or DEFAULT_ORDER_NO
                resp = self.submit_measure_and_start(str(order_ref), values)
                return resp, resp["message"]
            if action in START_ACTIONS:
                order_ref = values.get("order_no") or values.get("工单编号") or values.get("order_ref") or entry_id or DEFAULT_ORDER_NO
                resp = self.start_order(str(order_ref), values)
                if resp.get("blocked") or resp.get("started") is False:
                    # 闸门拦截：按通用动作契约返回 ok=False + 原因
                    return None, resp.get("reason") or "复核确认前不能开工"
                return resp, resp.get("message") or "现场工单已开始操作"
            if action in REASSIGN_ACTIONS:
                order_ref = values.get("order_no") or values.get("工单编号") or values.get("order_ref") or entry_id or DEFAULT_ORDER_NO
                resp = self.issue_reassignment(str(order_ref), values)
                return resp, resp["message"]
            return None, f"动作「{action}」不属于普查签收流程可执行范围"
        except CensusError as exc:
            return None, str(exc)

    def bridge_module_action(self, entry_id: int, action: str, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """census_flow 通用资源记录上的动作：entry_id 可能指向某条领域记录。"""
        rows = self._rows_now()
        rec = store.find(MODULE, entry_id)
        v = dict(values or {})
        if rec is not None:
            kind = rec.get("kind")
            if kind == "finding" and not v.get("finding_no"):
                v.setdefault("finding_no", rec.get("finding_no"))
            elif kind == "review" and not v.get("review_no"):
                v.setdefault("review_no", rec.get("review_no"))
            elif kind == "work_order" and not v.get("order_no"):
                v.setdefault("order_no", rec.get("order_no"))
            elif kind == "retest" and not v.get("retest_no"):
                v.setdefault("retest_no", rec.get("retest_no"))
            elif kind == "sheet" and not v.get("sheet_no"):
                v.setdefault("sheet_no", rec.get("sheet_no"))
        return self.bridge_action(entry_id, action, v)

    # ---------- 内部构造/规则 ----------

    def _resolve_census_no(self, rows: list[dict[str, Any]], p: dict[str, Any]) -> str:
        cn = pick(p, "census_no", "普查号", "censusNo", "census_id")
        if cn:
            return str(cn)
        default_round = next((r for r in _records(rows, "round") if r.get("is_default")), None)
        if default_round is None:
            rounds = _records(rows, "round")
            default_round = rounds[0] if rounds else None
        return str(default_round["census_no"]) if default_round else DEFAULT_CENSUS_NO

    def _get_census(self, rows: list[dict[str, Any]], census_no: str) -> dict[str, Any] | None:
        for r in _records(rows, "round"):
            if str(r.get("census_no")) == str(census_no) or str(r.get("普查号")) == str(census_no):
                return r
        return None

    def _new_round(self, rows: list[dict[str, Any]], census_no: str, p: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": _next_id(rows), "kind": "round", "status": "普查完成",
            "census_no": census_no, "普查号": census_no,
            "artifact": str(pick(p, "artifact", "关联藏品") or "青铜鼎"),
            "关联藏品": str(pick(p, "artifact", "关联藏品") or "青铜鼎"),
            "artifact_code": pick(p, "artifact_code", "藏品编号") or "ARTI-0001",
            "藏品编号": pick(p, "artifact_code", "藏品编号") or "ARTI-0001",
            "survey_date": today_text(), "普查日期": today_text(),
            "leader": pick(p, "leader", "普查负责人") or "", "普查负责人": pick(p, "leader", "普查负责人") or "",
            "batch_name": pick(p, "batch_name", "普查批次") or "同批普查",
            "普查批次": pick(p, "batch_name", "普查批次") or "同批普查",
            "is_default": False, "remark": "",
        }

    def _build_finding(self, rows: list[dict[str, Any]], census_no: str, p: dict[str, Any]) -> dict[str, Any]:
        finding_no = str(pick(p, "finding_no", "finding_id", "发现编号")
                         or _next_biz_no(rows, "finding", "finding_no", f"CF-{today_compact()}-"))
        part = norm_part(pick(p, "part", "部位", "location_part"))
        location = str(pick(p, "location", "位置", "病害部位") or part)
        disease = str(pick(p, "disease_type", "病害类型") or "病害")
        raw_depth = pick(p, "depth_mm", "实测深度", "value_mm", "depth")
        depth = clean_mm(raw_depth)
        finding: dict[str, Any] = {
            "id": _next_id(rows), "kind": "finding",
            "status": "已测量" if depth is not None and part else "待补测",
            "finding_no": finding_no, "finding_id": finding_no,
            "census_no": census_no, "普查号": census_no,
            "artifact": str(pick(p, "artifact", "关联藏品") or "青铜鼎"),
            "关联藏品": str(pick(p, "artifact", "关联藏品") or "青铜鼎"),
            "artifact_code": pick(p, "artifact_code", "藏品编号") or "",
            "disease_type": disease, "病害类型": disease,
            "part": part, "部位": part,
            "location": location, "位置": location,
            "depth_mm": depth,
            "实测深度": mm_text(depth) if depth is not None else (str(raw_depth) if raw_depth not in (None, "") else ""),
            "depth_text": mm_text(depth) if depth is not None else "",
            "unit": "mm",
            "measurements": [],
            "signed": False,
            "remark": pick(p, "remark", "备注说明") or "",
        }
        if depth is not None:
            measurement = self._measurement_from_payload(rows, p, version=1, kind="初测")
            measurement["measurement_no"] = pick(p, "measurement_no", "测量单号") or measurement["measurement_no"]
            finding["measurements"].append(measurement)
        return finding

    def _next_measurement_no(self, rows: list[dict[str, Any]]) -> str:
        existing = {
            str(m.get("measurement_no"))
            for f in _records(rows, "finding")
            for m in (f.get("measurements") or [])
            if m.get("measurement_no")
        }
        base = f"M-{today_compact()}"
        seq = 1
        while f"{base}-{seq:03d}" in existing:
            seq += 1
        return f"{base}-{seq:03d}"

    def _measurement_from_payload(self, rows: list[dict[str, Any]], p: dict[str, Any],
                                 version: int, kind: str) -> dict[str, Any]:
        raw = pick(p, "depth_mm", "value_mm", "实测深度", "depth", "value", "深度")
        value = clean_mm(raw)
        legal_flag = p.get("legal", p.get("合法测量", True))
        if legal_flag in (False, 0, "0", "false", "False", "否", "no"):
            raise CensusError("该测量被标记为非合法测量，原值与新值均须来自合法测量，不予登记")
        if value is None:
            raise CensusError("缺少合法的实测深度（需为正数，单位毫米）")
        mno = str(pick(p, "measurement_no", "测量单号", "测量编号")
                  or self._next_measurement_no(rows))
        return {
            "measurement_no": mno, "version": version, "kind": kind, "测量类别": kind,
            "value_mm": value, "depth_mm": value, "value_text": mm_text(value),
            "实测深度": mm_text(value),
            "surveyor": str(pick(p, "surveyor", "测量人", "测量员") or "测量员"),
            "测量人": str(pick(p, "surveyor", "测量人", "测量员") or "测量员"),
            "measured_at": str(pick(p, "measured_at", "测量时间") or now_text()),
            "测量时间": str(pick(p, "measured_at", "测量时间") or now_text()),
            "method": str(pick(p, "method", "测量方法") or ""),
            "测量方法": str(pick(p, "method", "测量方法") or ""),
            "instrument": str(pick(p, "instrument", "测量器具", "测量工具") or ""),
            "测量器具": str(pick(p, "instrument", "测量器具", "测量工具") or ""),
            "legal": True, "合法测量": True,
            "status": "待复核" if kind == "修订" else "已采用",
            "reason": str(pick(p, "reason", "原因") or ""),
        }

    def _append_measurement(self, rows: list[dict[str, Any]], finding: dict[str, Any],
                            p: dict[str, Any], kind: str) -> dict[str, Any]:
        measurements = finding.setdefault("measurements", [])
        version = len(measurements) + 1
        measurement = self._measurement_from_payload(rows, p, version=version, kind=kind)
        measurements.append(measurement)
        finding["depth_mm"] = measurement["value_mm"]
        finding["实测深度"] = measurement["value_text"]
        finding["depth_text"] = measurement["value_text"]
        finding["current_measurement_no"] = measurement["measurement_no"]
        if kind == "修订":
            finding["status"] = "需复核"
        return measurement

    def _select_findings(self, rows: list[dict[str, Any]], census_no: str,
                         p: dict[str, Any]) -> list[tuple[dict[str, Any] | None, dict[str, Any] | None]]:
        findings = _records(rows, "finding")
        census_findings = [f for f in findings if f.get("census_no") == census_no]
        ids = pick(p, "finding_ids", "ids", "finding_refs", "发现ids")
        parts = pick(p, "parts", "部位列表")
        items = pick(p, "items", "findings", "lines", "签收项")
        if not ids and not parts and not items:
            return [(f, None) for f in census_findings]
        selected: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = []
        if ids:
            id_list = ids if isinstance(ids, list) else [ids]
            for ref in id_list:
                f = self._resolve_finding(rows, ref=str(ref), census_no=census_no)
                if f is None:
                    raise CensusError(f"签收项引用的普查发现不存在：{ref}")
                selected.append((f, None))
        if parts:
            part_list = parts if isinstance(parts, list) else [parts]
            for part in part_list:
                f = self._resolve_finding(rows, census_no=census_no, part=str(part))
                if f is None:
                    selected.append((None, {"part": str(part)}))
                else:
                    selected.append((f, None))
        if items:
            item_list = items if isinstance(items, list) else [items]
            for item in item_list:
                if isinstance(item, str):
                    f = self._resolve_finding(rows, census_no=census_no, part=item)
                    selected.append((f, None) if f else (None, {"part": item}))
                elif isinstance(item, dict):
                    ref = item.get("finding_no") or item.get("finding_id") or item.get("id")
                    f = self._resolve_finding(rows, ref=str(ref), census_no=census_no) if ref else None
                    if f is None:
                        part = norm_part(item.get("part") or item.get("部位"))
                        if part:
                            f = self._resolve_finding(rows, census_no=census_no, part=part)
                    selected.append((f, item if f is None else None))
        # 去重（同一 finding 只处理一次）
        seen: set[str] = set()
        unique: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = []
        for f, inline in selected:
            key = f"f:{f.get('finding_no')}" if f is not None else f"i:{inline.get('part') or inline.get('finding_no')}"
            if key in seen:
                continue
            seen.add(key)
            unique.append((f, inline))
        return unique

    def _new_sheet(self, rows: list[dict[str, Any]], round_rec: dict[str, Any],
                   census_no: str, recipient: str, signer: str) -> dict[str, Any]:
        sheet_no = f"QSD-{census_no}" if not str(census_no).startswith("QSD") else census_no
        return {
            "id": _next_id(rows), "kind": "sheet", "status": "已出具",
            "sheet_no": sheet_no, "签收单号": sheet_no,
            "census_no": census_no, "普查号": census_no,
            "title": f"{round_rec.get('artifact', '青铜鼎')}同批普查签收单（按部位出具）",
            "签收单名称": "普查签收单（按部位）",
            "artifact": round_rec.get("artifact") or "青铜鼎",
            "recipient": recipient, "接收人": recipient, "recipient_role": "修复方案编制人",
            "交给": "修复方案编制人",
            "signer": signer, "签收人": signer,
            "signed_at": now_text(), "出具时间": now_text(),
            "round_label": str(round_rec.get("batch_name") or "同批普查轮次"),
            "lines": [], "groups": [],
            "remark": "批量签收：把同次普查已量过的病害按部位一并交出。",
        }

    def _get_sheet(self, rows: list[dict[str, Any]], census_no: str) -> dict[str, Any] | None:
        for s in _records(rows, "sheet"):
            if s.get("census_no") == census_no:
                return s
        return None

    def _sheet_no_for(self, rows: list[dict[str, Any]], census_no: str) -> str:
        sheet = self._get_sheet(rows, census_no)
        return sheet["sheet_no"] if sheet else f"QSD-{census_no}"

    def _find_line(self, sheet: dict[str, Any], finding: dict[str, Any], part: str) -> dict[str, Any] | None:
        for ln in sheet.get("lines") or []:
            if ln.get("finding_no") == finding.get("finding_no"):
                return ln
            if norm_part(ln.get("part")) == part and part:
                return ln
        return None

    def _find_line_by_part(self, rows: list[dict[str, Any]], census_no: str, part: str) -> dict[str, Any] | None:
        for sheet in _records(rows, "sheet"):
            if sheet.get("census_no") != census_no:
                continue
            for ln in sheet.get("lines") or []:
                if norm_part(ln.get("part")) == norm_part(part):
                    return ln
        # 回执也可作为依据来源
        receipt = self._find_receipt_for(rows, census_no, part)
        return self._line_from_receipt(receipt) if receipt else None

    def _line_from_receipt(self, receipt: dict[str, Any]) -> dict[str, Any]:
        return {"line_no": None, "finding_no": receipt.get("finding_no"),
                "census_no": receipt.get("census_no"), "part": receipt.get("part"),
                "location": receipt.get("location"), "disease_type": receipt.get("disease_type"),
                "depth_mm": clean_mm(receipt.get("depth_mm")), "depth_text": receipt.get("depth_text"),
                "measurement_no": receipt.get("measurement_no"), "surveyor": receipt.get("surveyor"),
                "receipt_no": receipt.get("receipt_no"), "todo_no": receipt.get("todo_no"),
                "sheet_no": receipt.get("sheet_no"), "signed_at": receipt.get("issued_at")}

    def _find_receipt_for(self, rows: list[dict[str, Any]], census_no: str, part: str,
                          finding_no: str | None = None) -> dict[str, Any] | None:
        for r in _records(rows, "receipt"):
            if r.get("census_no") != census_no:
                continue
            if finding_no and r.get("finding_no") == finding_no:
                return r
            if norm_part(r.get("part")) == norm_part(part):
                return r
        return None

    def _make_receipt(self, rows: list[dict[str, Any]], sheet: dict[str, Any],
                      finding: dict[str, Any], census_no: str, recipient: str) -> dict[str, Any]:
        m = (finding.get("measurements") or [{}])[-1]
        receipt_no = _next_biz_no(rows, "receipt", "receipt_no", f"RECV-{today_compact()}-")
        depth = clean_mm(finding.get("depth_mm"))
        return {
            "id": _next_id(rows), "kind": "receipt", "status": "已回执",
            "receipt_no": receipt_no, "回执编号": receipt_no,
            "sheet_no": sheet["sheet_no"],
            "census_no": census_no, "普查号": census_no,
            "finding_no": finding.get("finding_no"),
            "artifact": finding.get("artifact") or "青铜鼎",
            "part": finding.get("part"), "部位": finding.get("part"),
            "location": finding.get("location"), "位置": finding.get("location"),
            "disease_type": finding.get("disease_type"), "病害类型": finding.get("disease_type"),
            "depth_mm": depth, "实测深度": mm_text(depth), "depth_text": mm_text(depth),
            "measurement_no": m.get("measurement_no"), "surveyor": m.get("surveyor"),
            "测量人": m.get("测量人"),
            "issued_to": f"{recipient}（修复方案编制人）", "接收方": "方案编制人",
            "recipient": recipient,
            "issued_at": now_text(), "received_at": now_text(),
            "todo_no": None,
            "message": f"{finding.get('part')}部位{finding.get('disease_type')}病害已签收，实测深度{mm_text(depth)}",
        }

    def _make_todo(self, rows: list[dict[str, Any]], finding: dict[str, Any],
                   receipt: dict[str, Any], census_no: str) -> dict[str, Any]:
        part = norm_part(finding.get("part"))
        return {
            "id": _next_id(rows), "kind": "todo", "status": "待开工",
            "todo_no": _next_biz_no(rows, "todo", "todo_no", f"TODO-{today_compact()}-"),
            "施工待办号": None,
            "census_no": census_no, "普查号": census_no,
            "finding_no": finding.get("finding_no"),
            "receipt_no": receipt["receipt_no"],
            "sheet_no": receipt.get("sheet_no"),
            "part": part, "部位": part,
            "disease_type": finding.get("disease_type"),
            "dedupe_key": f"{census_no}::{part}",
            "title": f"{finding.get('artifact','青铜鼎')}{part}{finding.get('disease_type')}修复施工待办",
            "待办事项": f"按{part}实测深度{mm_text(finding.get('depth_mm'))}的签收依据组织修复施工",
            "created_at": now_text(), "source": "批量签收", "source_action": "批量签收",
            "assignee": "晚班修复组", "priority": "本次普查",
        }

    def _make_line(self, sheet: dict[str, Any], finding: dict[str, Any],
                   receipt: dict[str, Any], todo: dict[str, Any]) -> dict[str, Any]:
        line_no = len(sheet.get("lines") or []) + 1
        receipt["todo_no"] = todo["todo_no"]
        todo["施工待办号"] = todo["todo_no"]
        return {
            "line_no": line_no,
            "finding_no": finding.get("finding_no"),
            "census_no": receipt.get("census_no"),
            "sheet_no": sheet["sheet_no"],
            "part": finding.get("part"), "部位": finding.get("part"),
            "location": finding.get("location"),
            "disease_type": finding.get("disease_type"), "病害类型": finding.get("disease_type"),
            "depth_mm": clean_mm(finding.get("depth_mm")),
            "实测深度": mm_text(finding.get("depth_mm")), "depth_text": mm_text(finding.get("depth_mm")),
            "measurement_no": (finding.get("measurements") or [{}])[-1].get("measurement_no"),
            "surveyor": (finding.get("measurements") or [{}])[-1].get("surveyor"),
            "receipt_no": receipt["receipt_no"], "todo_no": todo["todo_no"],
            "signed_at": now_text(), "newly_signed": True,
        }

    def _group_lines(self, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for ln in lines:
            part = norm_part(ln.get("part")) or "未注明部位"
            if part not in groups:
                groups[part] = {"part": part, "部位": part, "line_count": 0,
                                "disease_types": [], "depth_values": [], "lines": []}
                order.append(part)
            g = groups[part]
            g["line_count"] += 1
            g["lines"].append(ln.get("receipt_no"))
            if ln.get("disease_type") and ln["disease_type"] not in g["disease_types"]:
                g["disease_types"].append(ln["disease_type"])
            if ln.get("depth_mm") is not None:
                g["depth_values"].append(clean_mm(ln["depth_mm"]))
        return [groups[p] for p in order]

    def _defer_finding(self, rows: list[dict[str, Any]], finding: dict[str, Any], reason: str) -> dict[str, Any]:
        finding["status"] = "待补测"
        retest = self._ensure_retest(rows, finding, rtype="补测", reason=reason)
        return {"finding_no": finding.get("finding_no"), "part": finding.get("part") or "",
                "部位": finding.get("部位") or "",
                "disease_type": finding.get("disease_type"),
                "depth": finding.get("实测深度") or finding.get("depth_mm"),
                "reason": reason, "action": "留待补测，不进入本次签收与修复编制",
                "retest_no": retest["retest_no"], "补测单号": retest["retest_no"]}

    def _ensure_retest(self, rows: list[dict[str, Any]], finding: dict[str, Any],
                       rtype: str, reason: str) -> dict[str, Any]:
        key = f"{rtype}::{finding.get('finding_no') or finding.get('part')}"
        for r in _records(rows, "retest"):
            if r.get("dedupe_key") == key:
                return r
        retest_no = _next_biz_no(rows, "retest", "retest_no", f"RC-{today_compact()}-")
        rec = {
            "id": _next_id(rows), "kind": "retest", "status": "待复测",
            "retest_no": retest_no, "复测单号": retest_no,
            "dedupe_key": key, "type": rtype, "类别": rtype,
            "census_no": finding.get("census_no"), "普查号": finding.get("census_no"),
            "finding_no": finding.get("finding_no"),
            "artifact": finding.get("artifact") or "青铜鼎",
            "disease_type": finding.get("disease_type"), "病害类型": finding.get("disease_type"),
            "part": finding.get("part"), "部位": finding.get("部位") or finding.get("part"),
            "location": finding.get("location") or finding.get("位置"),
            "depth_mm": clean_mm(finding.get("depth_mm")) if finding.get("depth_mm") is not None else None,
            "reason": reason, "created_at": now_text(),
            "entry": {"method": "POST",
                      "path": f"/api/census/retests/{retest_no}/submit",
                      "alias_path": f"/api/census/findings/{finding.get('finding_no')}/remeasure"},
        }
        rows.append(rec)
        return rec

    def _ensure_review(self, rows: list[dict[str, Any]], finding: dict[str, Any],
                       measurement: dict[str, Any], p: dict[str, Any],
                       order: dict[str, Any] | None = None) -> dict[str, Any]:
        census_no = finding.get("census_no")
        part = norm_part(finding.get("part"))
        if order is None:
            orders = [o for o in _records(rows, "work_order")
                      if o.get("census_no") == census_no and norm_part(o.get("part")) == part
                      and o.get("status") not in ("已完成", "已取消")]
            order = orders[0] if orders else None
        # 同一测量版本已有待复核单则复用
        for rv in _records(rows, "review"):
            if rv.get("measurement_no") == measurement["measurement_no"] and rv.get("status") == "待复核":
                return rv
        line = self._find_line_by_part(rows, census_no, part)
        from_value = clean_mm((line or {}).get("depth_mm")) or clean_mm(
            (finding.get("measurements") or [{}])[0].get("value_mm"))
        review_no = _next_biz_no(rows, "review", "review_no", f"FH-{today_compact()}-")
        review = {
            "id": _next_id(rows), "kind": "review", "status": "待复核",
            "review_no": review_no, "复核单号": review_no,
            "census_no": census_no, "普查号": census_no,
            "part": part, "部位": part,
            "finding_no": finding.get("finding_no"),
            "order_no": (order or {}).get("order_no"), "工单编号": (order or {}).get("order_no"),
            "craft_no": (order or {}).get("craft_no") or (self._craft_for_part(rows, census_no, part) or {}).get("craft_no"),
            "measurement_no": measurement["measurement_no"],
            "revision_version": measurement.get("version"),
            "from_value_mm": from_value, "原值": mm_text(from_value) if from_value is not None else "",
            "to_value_mm": measurement["value_mm"], "新值": measurement["value_text"],
            "from_text": mm_text(from_value) if from_value is not None else "",
            "to_text": measurement["value_text"],
            "revised_by": measurement.get("surveyor"), "修订测量员": measurement.get("surveyor"),
            "reason": measurement.get("reason") or str(pick(p, "reason", "原因") or "迟到测量员修订实测深度"),
            "created_at": now_text(), "reviewer": None, "reviewed_at": None,
            "decision": None, "confirmed_value_mm": None, "note": "",
            "scope": "实际施工复核",
        }
        rows.append(review)
        if order is not None:
            order["review_status"] = "待复核"
            order["pending_review_no"] = review_no
            order.setdefault("events", []).append(
                {"at": now_text(), "type": "revision_review_opened",
                 "note": f"新测量 {measurement['value_text']}（原 {mm_text(from_value)}）进入施工复核 {review_no}"})
        craft = self._craft_for_part(rows, census_no, part)
        if craft is not None:
            craft["review_state"] = "修订待施工复核"
        return review

    def _open_review_for_order(self, rows: list[dict[str, Any]], order: dict[str, Any]) -> dict[str, Any] | None:
        if order.get("pending_review_no"):
            rv = _find_by_ref(rows, "review", order["pending_review_no"], ("review_no",))
            if rv is not None and rv.get("status") == "待复核":
                return rv
        reviews = [r for r in _records(rows, "review")
                   if r.get("order_no") == order.get("order_no") and r.get("status") == "待复核"]
        return reviews[-1] if reviews else None

    def _open_review_no(self, values: dict[str, Any]) -> str | None:
        rows = self._rows_now()
        order_ref = values.get("order_no") or values.get("工单编号")
        if order_ref:
            order = self._resolve_order(rows, str(order_ref))
            if order:
                rv = self._open_review_for_order(rows, order)
                if rv:
                    return rv["review_no"]
        census_no = values.get("census_no") or DEFAULT_CENSUS_NO
        part = values.get("part") or "鼎足"
        for rv in _records(rows, "review"):
            if rv.get("census_no") == census_no and norm_part(rv.get("part")) == norm_part(str(part)) \
                    and rv.get("status") == "待复核":
                return rv["review_no"]
        return None

    def _craft_for_part(self, rows: list[dict[str, Any]], census_no: str,
                         part: str, line: dict[str, Any] | None = None) -> dict[str, Any] | None:
        part = norm_part(part)
        for craft in _records(rows, "craft"):
            if craft.get("census_no") == census_no and norm_part(craft.get("part")) == part and part:
                return craft
        if line and line.get("receipt_no"):
            for craft in _records(rows, "craft"):
                if craft.get("receipt_no") == line.get("receipt_no"):
                    return craft
        # 兜底：工艺记录本身未写部位时，通过同普查同部位的发现/回执关联
        finding = self._resolve_finding(rows, census_no=census_no, part=part) if part else None
        receipt = self._find_receipt_for(rows, census_no, part,
                                         finding.get("finding_no") if finding else None)
        for craft in _records(rows, "craft"):
            if craft.get("census_no") != census_no:
                continue
            if finding and craft.get("finding_no") == finding.get("finding_no"):
                return craft
            if receipt and craft.get("receipt_no") == receipt.get("receipt_no"):
                return craft
        return None

    def _resolve_finding(self, rows: list[dict[str, Any]], ref: Any = None,
                         census_no: str | None = None, part: Any = None) -> dict[str, Any] | None:
        if ref is not None and str(ref) != "":
            found = _find_by_ref(rows, "finding", ref, ("finding_no", "finding_id"))
            if found is not None:
                return found
            # ref 也可能直接是部位名
            target = norm_part(ref)
            for f in _records(rows, "finding"):
                if norm_part(f.get("part") or f.get("部位")) == target:
                    if not census_no or f.get("census_no") == str(census_no):
                        return f
        if census_no and part is not None and norm_part(part):
            target = norm_part(part)
            for f in _records(rows, "finding"):
                if f.get("census_no") == str(census_no) and norm_part(f.get("part") or f.get("部位")) == target:
                    return f
        if part is not None and norm_part(part):
            target = norm_part(part)
            for f in _records(rows, "finding"):
                if norm_part(f.get("part") or f.get("部位")) == target:
                    return f
        return None

    def _resolve_order(self, rows: list[dict[str, Any]], ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        order = _find_by_ref(rows, "work_order", ref, ("order_no", "工单编号", "现场工单号"))
        if order is None and str(ref) == DEFAULT_ORDER_NO:
            order = next((o for o in _records(rows, "work_order") if o.get("order_no") == DEFAULT_ORDER_NO), None)
        return order

    def _do_start(self, rows: list[dict[str, Any]], order: dict[str, Any],
                  p: dict[str, Any], allow_register_only: bool = False) -> dict[str, Any]:
        """开工闸门：存在待复核修订或工艺未经复核确认时不放行。"""
        open_review = self._open_review_for_order(rows, order)
        craft = self._craft_for_part(rows, order.get("census_no"), order.get("part"))
        reasons: list[str] = []
        if open_review is not None:
            reasons.append(
                f"部位 {order.get('part')} 有新测量修订（{open_review.get('from_text')}→{open_review.get('to_text')}）"
                f"尚在施工复核 {open_review['review_no']}，复核确认前不能开工")
        if craft is not None and not craft.get("confirmed"):
            reasons.append(f"工艺 {craft.get('craft_no')} 尚未经复核确认，只有复核确认过的工艺能用于同一处开工")
        if reasons:
            order["start_requested_at"] = now_text()
            order.setdefault("events", []).append(
                {"at": now_text(), "type": "start_blocked", "note": "；".join(reasons)})
            return {"attempted": True, "started": False, "blocked": True,
                    "allowed": False, "reason": "；".join(reasons),
                    "review": open_review, "craft_confirmed": bool(craft and craft.get("confirmed")),
                    "order_status": order.get("status")}
        operator = str(pick(p, "operator", "操作人", "operator_name")
                       or (order.get("crew_members") or [order.get("crew")])[0])
        order["status"] = "施工中"
        order["started_at"] = now_text()
        order["operator"] = operator
        order["stage"] = "已开工，按复核确认工艺实施"
        order.setdefault("events", []).append(
            {"at": now_text(), "type": "started", "note": f"开始操作请求放行，操作人：{operator}"})
        mirror_id = self._mirror_restore_process(rows, order, craft, operator)
        return {"attempted": True, "started": True, "blocked": False, "allowed": True,
                "reason": "复核确认条件满足，允许同一部位开工",
                "operator": operator, "started_at": order["started_at"],
                "order_status": order["status"], "mirrored_process_id": mirror_id}

    def _routing(self, rows: list[dict[str, Any]], order: dict[str, Any] | None) -> dict[str, Any]:
        if order is None:
            return {"decision": "unknown", "continue_original_order": False, "need_reassignment": False}
        review = self._open_review_for_order(rows, order)
        craft = self._craft_for_part(rows, order.get("census_no"), order.get("part"))
        existing_reassign = next((r for r in _records(rows, "reassignment")
                                  if r.get("original_order_no") == order.get("order_no")
                                  and r.get("status") != "已撤销"), None)
        withdrawn = bool(craft and craft.get("status") in ("已撤销", "已作废"))
        over_limit = False
        ratio_note = ""
        if review is not None and review.get("to_value_mm") is not None:
            max_depth = float((craft or {}).get("applicable_max_depth_mm") or CRAFT_MAX_DEPTH_MM)
            over_limit = float(review["to_value_mm"]) > max_depth
            ratio_note = (f"修订深度 {mm_text(review['to_value_mm'])} 未超过既有工艺适用上限 {mm_text(max_depth)}，"
                          f"不足以撤掉整项工艺") if not over_limit else \
                f"修订深度 {mm_text(review['to_value_mm'])} 超过工艺适用上限 {mm_text(max_depth)}，原工艺不再适用"
        if existing_reassign is not None:
            decision = "reassign"
            reason = f"已开具改派单 {existing_reassign['reassign_no']}，晚间人员凭改派单接续"
        elif withdrawn or over_limit:
            decision = "reassign"
            reason = ("测量修订已导致整项工艺撤销/超出适用范围，原工单不能继续，"
                      "晚间人员需领取改派单后按新派工接续")
        else:
            decision = "continue_original"
            reason = ("修订值与原值均为合法测量；" + (ratio_note or "修订不改变工艺适用性") +
                      "，整项工艺保留，修订转入原工单施工复核，晚间人员可按原工单接续复核，无需领取改派单")
        return {
            "order_no": order.get("order_no"), "工单编号": order.get("order_no"),
            "crew": order.get("crew"), "班组": order.get("crew"),
            "evening_members": order.get("crew_members") or order.get("晚间人员"),
            "shift": order.get("shift"), "班次": order.get("班次"),
            "order_status": order.get("status"),
            "decision": decision,
            "routing": "按原工单接续复核" if decision == "continue_original" else "需要领取改派单",
            "按原工单接续复核": decision == "continue_original",
            "continue_original_order": decision == "continue_original",
            "need_reassignment": decision == "reassign",
            "需要领改派单": decision == "reassign",
            "reason": reason,
            "revision": None if review is None else {
                "review_no": review.get("review_no"), "from": review.get("from_text"),
                "to": review.get("to_text"), "to_value_mm": review.get("to_value_mm"),
                "status": review.get("status")},
            "review_status": (review or {}).get("status") or order.get("review_status"),
            "reassignment": existing_reassign, "改派单": existing_reassign,
            "next_action": ("在原工单下完成施工复核确认后开工" if decision == "continue_original"
                            else "开具并领取改派单，按改派单重新接续"),
        }

    # ---------- 跨模块镜像（同一 sqlite 连接、同一事务） ----------

    def _db(self):
        token = store.active.get()
        return token[0] if token else None

    def _mirror_restore_plan(self, rows: list[dict[str, Any]], craft: dict[str, Any]) -> int | None:
        db = self._db()
        if db is None:
            return None
        row = db.execute("SELECT records FROM modules WHERE name=?", ("restore_plan",)).fetchone()
        plans = json.loads(row[0]) if row else []
        if any(p.get("census_craft_no") == craft["craft_no"] for p in plans):
            return next(p["id"] for p in plans if p.get("census_craft_no") == craft["craft_no"])
        new_id = max((int(p.get("id", 0)) for p in plans), default=0) + 1
        basis = craft.get("basis") or {}
        plans.append({
            "id": new_id, "status": "编制中", "pending": True, "abnormal": False,
            "关联藏品": craft.get("artifact") or "青铜鼎",
            "修复目标": craft.get("goal") or craft.get("修复目标"),
            "修复工艺": f"{craft.get('craft_name')}（普查依据：{craft.get('census_no')} / {craft.get('part')} / {basis.get('text')}）",
            "所用材料": craft.get("materials") or craft.get("所用材料") or "",
            "操作步骤": craft.get("steps") or craft.get("操作步骤") or "",
            "编制人": craft.get("compiler") or craft.get("编制人"),
            "编制日期": craft.get("compiled_at", today_text())[:10],
            "备注说明": f"按普查签收单 {craft.get('receipt_no')} 接收发现；普查号={craft.get('census_no')}，部位={craft.get('part')}，实测深度={basis.get('text')}，工艺编号={craft.get('craft_no')}",
            "普查号": craft.get("census_no"), "部位": craft.get("part"),
            "实测深度": basis.get("text"), "签收单号": craft.get("receipt_no"),
            "工艺依据值_mm": basis.get("value_mm"), "census_craft_no": craft["craft_no"],
        })
        db.execute("UPDATE modules SET records=? WHERE name=?", (json.dumps(plans, ensure_ascii=False), "restore_plan"))
        return new_id

    def _mirror_restore_process(self, rows: list[dict[str, Any]], order: dict[str, Any],
                                 craft: dict[str, Any] | None, operator: str) -> int | None:
        db = self._db()
        if db is None:
            return None
        row = db.execute("SELECT records FROM modules WHERE name=?", ("restore_process",)).fetchone()
        processes = json.loads(row[0]) if row else []
        if any(p.get("census_order_no") == order["order_no"] for p in processes):
            return next(p["id"] for p in processes if p.get("census_order_no") == order["order_no"])
        new_id = max((int(p.get("id", 0)) for p in processes), default=0) + 1
        processes.append({
            "id": new_id, "status": "实施中", "pending": True, "abnormal": False,
            "关联方案": order.get("plan_ref") or (craft or {}).get("plan_ref") or "普查签收工艺方案",
            "操作步骤": f"现场工单 {order['order_no']} 开工：{order.get('part')} {order.get('title','')}",
            "使用材料": (craft or {}).get("materials") or (craft or {}).get("所用材料") or "按工艺单备料",
            "操作效果": "刚开工，待记录", "前后影像": "",
            "操作人": operator, "操作日期": today_text(),
            "备注说明": f"普查号={order.get('census_no')} 部位={order.get('part')}；晚间班组={order.get('crew')}；"
                        f"复核确认后开工；工单在途→施工中",
            "普查号": order.get("census_no"), "部位": order.get("part"),
            "工单编号": order["order_no"], "census_order_no": order["order_no"],
        })
        db.execute("UPDATE modules SET records=? WHERE name=?", (json.dumps(processes, ensure_ascii=False), "restore_process"))
        return new_id

    def _default_finding_ref(self, values: dict[str, Any], part: str = "鼎足") -> str:
        rows = self._rows_now()
        finding = self._resolve_finding(rows, census_no=DEFAULT_CENSUS_NO, part=part)
        return str(finding["finding_no"]) if finding else "CF-20261205-001"


census_flow_service = CensusFlowService()


class CensusFlowResourceService(BaseModuleService):
    """注册到统一资源路由的 census_flow 模块服务：列表/详情走基类骨架，动作桥接领域服务。"""

    MODULE = MODULE
    ENTITY = "普查签收记录"
    LIST_FIELDS = ["kind", "census_no", "普查号", "part", "部位", "disease_type", "病害类型", "status"]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["待处理", "已测量", "已签收", "已出具", "在途", "待复核", "已确认", "施工中"]
    ACTION_RULES: dict[str, str] = {}

    def run_action(self, entry_id: int, action: str, values: dict[str, Any] | None = None):
        return census_flow_service.bridge_module_action(entry_id, action, values or {})


census_module_service = CensusFlowResourceService()
