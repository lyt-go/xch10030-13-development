# 文物修复保护档案系统

文物修复师、检测分析师和保护规划师共同管理可移动文物的检测评估、修复方案和预防性保护记录，核验修复效果后按年度汇总保护成果报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 文物登记 | `artifact_register` | 藏品档案 | 藏品编号、藏品名称、年代 |
| 病害评估 | `damage_assess` | 评估记录 | 关联藏品、病害类型、病害程度 |
| 材料分析 | `material_analysis` | 分析报告 | 分析样品、分析方法、成分结果 |
| 修复方案 | `restore_plan` | 方案文档 | 关联藏品、修复目标、修复工艺 |
| 修复实施 | `restore_process` | 实施记录 | 关联方案、操作步骤、使用材料 |
| 修复验收 | `restore_accept` | 验收记录 | 关联方案、验收项目、验收标准 |
| 环境监控 | `env_monitor` | 环境记录 | 监测区域、温度、湿度 |
| 虫霉防治 | `pest_control` | 防治记录 | 监测区域、虫害种类、霉变程度 |
| 展览筹划 | `exhibit_plan` | 展览项目 | 展览名称、展览主题、借展文物 |
| 外借管理 | `loan_out` | 借展档案 | 藏品编号、借用单位、借展项目 |
| 运输记录 | `transport_record` | 运输档案 | 运输任务、文物清单、运输方式 |
| 保险管理 | `insurance_policy` | 保单档案 | 关联文物、保险公司、保险金额 |
| 数字化项目 | `digitize_project` | 采集任务 | 关联藏品、采集方式、分辨率 |
| 技艺培训 | `skill_training` | 培训记录 | 培训主题、培训对象、培训讲师 |
| 学术成果 | `research_pub` | 研究成果 | 成果标题、研究领域、作者 |
| 年度报告 | `annual_report` | 保护年报 | 报告年份、保护项目、完成数量 |
| 设备校准 | `equipment_calib` | 计量档案 | 设备名称、设备型号、校准参数 |
| 标准管理 | `standard_reg` | 标准文献 | 标准编号、标准名称、发布机构 |

## 普查批量签收工作流（新增）

同一次普查把已经量过的病害（有部位、有实测深度）**批量签收**给修复方案编制人，
按部位出具《普查签收单》和逐部位签收回执，并打通“测量修订 → 施工复核 → 现场工单开工 → 接续/改派”链路。

- 前端入口：左侧导航 **普查签收**（`/census`，`frontend/src/views/CensusSignoffView.vue`）。
- 后端领域逻辑：`backend/app/services/census_flow.py`；路由：`backend/app/routers/census.py`。
- 数据存于内存仓库的 `census_flow` 集合（sqlite 持久化），种子场景为青铜鼎普查号 `PC-20261205-001`：
  鼎足锈蚀初测 **3 毫米**（回执 `RECV-20261205-001`、工艺 `GY-20261205-001` 已按 3mm 锁定）、
  鼎腹锈蚀 2 毫米、鼎口沿边缘缺口 4 毫米（复测单 `RC-20261205-003`），
  在途晚间现场工单 `XG-WO-20261205-001`。

核心接口（均返回 JSON，业务失败为 `{ok:false,message}`）：

| 用途 | 方法与路径 |
| --- | --- |
| 批量签收（幂等，按部位出签收单） | `POST /api/census/signoffs/batch`（别名 `/api/census/batch-sign`、`/api/damage_assess/batch-sign`） |
| 签收单/回执/待办查询 | `GET /api/census/signoffs`、`/receipts`、`/todos` |
| 凭普查号+部位回查工艺依据与修订 | `GET /api/census/trace?census_no=...&part=鼎足`（字段同时摊平到顶层与 `trace`） |
| 登记新发现/合法测量 | `POST /api/census/findings`、`POST /api/census/findings/{ref}/measurements` |
| 测量修订（3→5mm，进入施工复核） | `POST /api/census/findings/{ref}/revisions` |
| 复测/补测入口 | `POST /api/census/findings/{ref}/remeasure`、`POST /api/census/retests`、`POST /api/census/retests/{no}/submit` |
| 按签收单编制工艺（锁定实测值） | `POST /api/census/crafts`（别名 `/api/restore_plan/from-signoff`，并镜像到 `restore_plan`） |
| 施工复核确认/驳回 | `POST /api/census/reviews/{no}/confirm`、`/reject` |
| 现场工单开工（复核闸门） | `POST /api/census/work-orders/{no}/start` |
| 同时提交新测量+开始操作 | `POST /api/census/work-orders/{no}/submit-measure-and-start` |
| 原工单接续 vs 改派单判定 | `GET /api/census/work-orders/{no}/routing`；`POST .../reassign` 开具改派单 |
| 同一轮终检聚合 | `GET /api/census/scenario` |

关键规则：缺部位或实测深度的发现只进补测、不进签收；同一轮 `普查号+部位` 重送复用原回执与唯一施工待办
（去重键 `普查号::部位`）；工艺编制依据值（3mm）不可被修订改写，修订值（5mm）作为独立测量版本单独可见；
原值与新值都校验为合法正数毫米测量；只有复核确认过的工艺才能在同部位开工；
修订不足以撤销整项工艺时（如 5mm 仍在工艺适用上限内）晚间人员按原工单接续复核，无需改派单。
同一套动作也可经通用资源接口 `POST /api/{module}/{id}/actions`（`values` 或平铺字段）以中文动作名触发，
如 `批量签收`、`提交新测量并开始操作`、`复核确认`、`开始操作`、`开具改派单`（`damage_assess`/`restore_plan`/`restore_process`/`census_flow` 模块）。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
