<template>
  <section class="page census-page" data-testid="census-view">
    <header class="page-head">
      <div>
        <h2>普查批量签收</h2>
        <p class="page-desc">
          同一次普查把已经量过的病害按部位批量交出，出具《普查签收单》和逐部位签收回执给修复方案编制人；
          缺位置/实测深度的发现留待补测；同一轮已签收部位重送不重复生成施工待办。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="census-reload" type="button" :disabled="busy" @click="reloadAll">刷新</button>
        <button class="btn primary" data-testid="census-batch-all" type="button" :disabled="busy" @click="batchAll">
          批量签收全部合格部位
        </button>
      </div>
    </header>

    <div class="census-bar">
      <label class="census-field">
        <span>普查号</span>
        <input v-model="censusNo" data-testid="census-no" placeholder="如 PC-20261205-001" />
      </label>
      <button class="btn" type="button" @click="reloadAll">载入该普查</button>
      <div v-if="overview" class="census-stats">
        <span class="badge">发现 {{ overview.finding_count }}</span>
        <span class="badge">有深度 {{ overview.depth_complete_count }}</span>
        <span class="badge badge-ok">已签收 {{ overview.signed_part_count }}</span>
        <span class="badge">待复核 {{ overview.pending_review_count }}</span>
        <span class="badge badge-warn">在途工单 {{ overview.in_transit_order_count }}</span>
        <span class="badge">补测/复测 {{ overview.retest_pending_count }}</span>
      </div>
    </div>

    <p v-if="error" class="error-text" data-testid="census-error">{{ error }}</p>
    <p v-if="message" class="census-message" data-testid="census-message">{{ message }}</p>

    <!-- 普查发现 -->
    <section class="panel">
      <h3>普查发现与合法测量</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>发现编号</th><th>部位/位置</th><th>病害类型</th><th>当前实测深度</th>
              <th>测量版本</th><th>状态</th><th>签收/回执</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="f in findings" :key="String(f.finding_no)" :data-testid="`finding-${f.finding_no}`">
              <td>{{ f.finding_no }}</td>
              <td>
                <strong>{{ f.part || '（缺部位）' }}</strong>
                <div class="muted">{{ f.location || '—' }}</div>
              </td>
              <td>{{ f.disease_type }}</td>
              <td>
                <span :class="{ 'depth-missing': f.depth_mm == null }">
                  {{ f.depth_mm == null ? '缺实测深度' : `${f.depth_mm} 毫米` }}
                </span>
                <div v-if="lastRevision(f)" class="muted">
                  最新修订：{{ lastRevision(f).value_text }}（{{ lastRevision(f).surveyor }}）
                </div>
              </td>
              <td>{{ f.version_count || 0 }} 版</td>
              <td><span class="badge" :class="statusClass(f.status)">{{ f.status }}</span></td>
              <td>
                <template v-if="f.receipt_no">{{ f.receipt_no }}<div class="muted">待办 {{ f.todo_no }}</div></template>
                <span v-else class="muted">未签收</span>
              </td>
              <td class="row-actions">
                <button class="link" type="button" @click="resendPart(f.part)">重送该部位</button>
                <button class="link" type="button" @click="openRevise(f, '修订')">修订测量</button>
                <button class="link" type="button" @click="doRemeasure(f)">复测入口</button>
              </td>
            </tr>
            <tr v-if="!findings.length">
              <td colspan="8" class="empty-state">该普查号下暂无发现</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <div class="grid-2">
      <!-- 签收单 -->
      <section class="panel">
        <h3>普查签收单（按部位出具给方案编制人）</h3>
        <template v-if="sheet">
          <div class="sheet-head">
            <div><strong>{{ sheet.sheet_no }}</strong> · {{ sheet.title }}</div>
            <div class="muted">接收：{{ sheet.recipient }}（{{ sheet.recipient_role || '修复方案编制人' }}） · 出具 {{ sheet.signed_at }}</div>
          </div>
          <table class="data-table">
            <thead><tr><th>部位</th><th>病害</th><th>签收深度</th><th>签收回执</th><th>施工待办</th></tr></thead>
            <tbody>
              <tr v-for="ln in sheet.lines" :key="ln.receipt_no" :data-testid="`sheet-line-${ln.part}`">
                <td><strong>{{ ln.part }}</strong></td>
                <td>{{ ln.disease_type }}</td>
                <td>{{ ln.depth_text }}</td>
                <td>{{ ln.receipt_no }}</td>
                <td>{{ ln.todo_no }}</td>
              </tr>
            </tbody>
          </table>
          <div class="group-chips">
            <span v-for="g in sheet.groups" :key="g.part" class="badge badge-ok">
              {{ g.part }}：{{ g.line_count }} 个部位行
            </span>
          </div>
        </template>
        <p v-else class="empty-state">尚未出具签收单，点击右上角“批量签收”。</p>

        <h4>留待补测/复测条目</h4>
        <table class="data-table">
          <thead><tr><th>单号</th><th>类型</th><th>部位</th><th>原因</th><th>状态/提交</th></tr></thead>
          <tbody>
            <tr v-for="r in retests" :key="r.retest_no" :data-testid="`retest-${r.retest_no}`">
              <td>{{ r.retest_no }}</td>
              <td>{{ r.type }}</td>
              <td>{{ r.part || '—' }}</td>
              <td class="reason-cell">{{ r.reason }}</td>
              <td>
                <span class="badge" :class="r.status === '已复测' ? 'badge-ok' : 'badge-warn'">{{ r.status }}</span>
                <span v-if="r.status !== '已复测'" class="retest-submit">
                  <input v-model="retestDepth[r.retest_no]" placeholder="深度mm" class="mini-input" />
                  <button class="link" type="button" @click="submitRetestEntry(r)">提交复测</button>
                </span>
              </td>
            </tr>
            <tr v-if="!retests.length"><td colspan="5" class="empty-state">暂无补测/复测条目</td></tr>
          </tbody>
        </table>
      </section>

      <!-- 回查 -->
      <section class="panel">
        <h3>凭普查号 + 部位回查工艺依据</h3>
        <div class="filter-bar">
          <label class="census-field">
            <span>部位</span>
            <select v-model="tracePart" data-testid="trace-part">
              <option v-for="p in partOptions" :key="p" :value="p">{{ p }}</option>
            </select>
          </label>
          <button class="btn primary" type="button" @click="queryTrace">回查</button>
          <button class="btn" type="button" @click="loadScenario">终检聚合</button>
        </div>

        <template v-if="traceData">
          <div class="kv-block">
            <div class="kv-title">已用于编制工艺的实测值（锁定，不被修订改写）</div>
            <div v-if="traceData.used_basis" class="basis-card">
              <div><strong>{{ traceData.used_basis.craft_no }}</strong> · {{ traceData.used_basis.craft_name }}</div>
              <div>编制人：{{ traceData.used_basis.compiler }} · {{ traceData.used_basis.compiled_at }}</div>
              <div class="basis-value">工艺依据：<strong>{{ traceData.used_basis.basis_text }}</strong>
                <span class="muted">（普查号 {{ traceData.census_no }} + 部位 {{ traceData.part }}）</span>
              </div>
              <div>复核状态：
                <span class="badge" :class="traceData.used_basis.confirmed ? 'badge-ok' : 'badge-warn'">
                  {{ traceData.used_basis.review_state }}
                </span>
                <span v-if="traceData.used_basis.confirmed_basis_value_mm != null" class="muted">
                  复核确认值 {{ traceData.used_basis.confirmed_basis_value_mm }} 毫米
                </span>
              </div>
            </div>
            <p v-else class="empty-state">该部位尚未按签收值编制工艺。</p>
          </div>

          <div class="kv-block">
            <div class="kv-title">测量版本（原值与修订值分开可见，均为合法测量）</div>
            <table class="data-table">
              <thead><tr><th>版本</th><th>类别</th><th>深度</th><th>测量人</th><th>状态</th></tr></thead>
              <tbody>
                <tr v-for="m in traceData.measurements" :key="m.measurement_no">
                  <td>v{{ m.version }} <span class="muted">{{ m.measurement_no }}</span></td>
                  <td>{{ m.kind }}</td>
                  <td :class="{ 'rev-value': m.kind === '修订' }">{{ m.value_text }}</td>
                  <td>{{ m.surveyor }}</td>
                  <td>{{ m.status }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-if="traceData.review" class="kv-block">
            <div class="kv-title">施工复核</div>
            <div class="basis-card">
              {{ traceData.review.review_no }}：{{ traceData.review.from_text }} → {{ traceData.review.to_text }}
              （<span :class="traceData.review.status === '已确认' ? 'ok-text' : 'warn-text'">{{ traceData.review.status }}</span>）
              <span v-if="traceData.review.reviewer"> · 复核人 {{ traceData.review.reviewer }}</span>
            </div>
          </div>
        </template>

        <div v-if="scenario" class="kv-block">
          <div class="kv-title">同一轮终检结果</div>
          <ul class="check-list">
            <li>三个有深度部位：
              <span v-for="p in scenario.three_depth_parts" :key="p.part" class="badge">
                {{ p.part }} {{ p.depth_mm }}mm
              </span>
            </li>
            <li>鼎足已写工艺仍回查：<strong>{{ scenario.已写工艺回查?.still_used_text }}</strong>；
              最新修订：{{ scenario.已写工艺回查?.latest_revision?.value_text || '无' }}</li>
            <li>缺口复测入口：
              <span v-for="e in scenario.缺口复测入口" :key="e.retest_no" class="badge badge-warn">{{ e.retest_no }}</span>
            </li>
            <li>鼎足施工待办数：<strong>{{ scenario.dingzu_todo_count }}</strong></li>
            <li>晚间接续判定：
              <span class="badge" :class="scenario.evening_routing?.decision === 'continue_original' ? 'badge-ok' : 'badge-danger'">
                {{ scenario.evening_routing?.routing }}
              </span>
            </li>
          </ul>
        </div>
      </section>
    </div>

    <!-- 现场工单 -->
    <section class="panel">
      <h3>在途现场工单与晚间作业衔接</h3>
      <div v-for="o in orders" :key="o.order_no" class="order-card" :data-testid="`order-${o.order_no}`">
        <div class="order-head">
          <div>
            <strong>{{ o.order_no }}</strong> · {{ o.title }}
            <span class="badge" :class="orderStatusClass(o.status)">{{ o.status }}</span>
            <span v-if="o.review_status && o.review_status !== '无修订'" class="badge badge-warn">{{ o.review_status }}</span>
          </div>
          <div class="muted">{{ o.crew }}（{{ (o.evening_members || o.crew_members || []).join('、') }}） · {{ o.shift }} {{ o.scheduled_at }}</div>
        </div>
        <div class="order-grid">
          <label class="census-field">
            <span>新测量深度(mm，迟到修订)</span>
            <input v-model="compDepth[o.order_no]" class="mini-input" placeholder="5" />
          </label>
          <label class="census-field">
            <span>修订测量员</span>
            <input v-model="compSurveyor[o.order_no]" class="mini-input" placeholder="迟到测量员" />
          </label>
          <div class="order-actions">
            <button class="btn primary" type="button" @click="composite(o)">同时提交新测量+开始操作</button>
            <button class="btn" type="button" @click="startOrder(o)">开始操作</button>
            <button class="btn" type="button" @click="confirmOrder(o)">复核确认</button>
            <button class="btn ghost" type="button" @click="rejectOrder(o)">复核驳回</button>
            <button class="btn" type="button" @click="showRouting(o)">接续判定</button>
            <button class="btn ghost" type="button" @click="doReassign(o)">开具改派单</button>
          </div>
        </div>
        <div v-if="routingMap[o.order_no]" class="routing-box" :class="routingMap[o.order_no].decision">
          <strong>{{ routingMap[o.order_no].routing }}</strong>
          <span>{{ routingMap[o.order_no].reason }}</span>
          <span v-if="routingMap[o.order_no].reassignment" class="muted">
            改派单：{{ routingMap[o.order_no].reassignment.reassign_no }}
          </span>
        </div>
        <div v-if="actionResult[o.order_no]" class="action-result" :class="{ blocked: actionResult[o.order_no].blocked }">
          {{ actionResult[o.order_no].message || actionResult[o.order_no].reason }}
        </div>
      </div>
      <p v-if="!orders.length" class="empty-state">该普查号下暂无现场工单。</p>
    </section>

    <!-- 操作日志 -->
    <section class="panel">
      <h3>本次工作台操作回执</h3>
      <div class="timeline-log census-log">
        <div v-for="(line, i) in log" :key="i" :class="line.ok ? 'log-ok' : 'log-err'">
          [{{ line.time }}] {{ line.ok ? '✓' : '✗' }} {{ line.text }}
        </div>
        <div v-if="!log.length" class="muted">尚无操作。</div>
      </div>
    </section>

    <!-- 修订测量弹窗 -->
    <div v-if="reviseModal.open" class="modal-backdrop" data-testid="revise-modal">
      <form class="modal" @submit.prevent="submitRevise">
        <h3>{{ reviseModal.mode }}：{{ reviseModal.finding?.part }}（{{ reviseModal.finding?.finding_no }}）</h3>
        <label class="create-field"><span>实测深度（毫米）</span>
          <input v-model="reviseModal.depth" type="number" step="0.1" min="0.1" required data-testid="revise-depth" />
        </label>
        <label class="create-field"><span>测量人</span>
          <input v-model="reviseModal.surveyor" required data-testid="revise-surveyor" />
        </label>
        <label class="create-field"><span>修订/复测原因</span>
          <input v-model="reviseModal.reason" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="reviseModal.open = false">取消</button>
          <button class="btn primary" type="submit" :disabled="busy">提交合法测量</button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { censusApi } from '@/api/census'

const censusNo = ref('PC-20261205-001')
const busy = ref(false)
const message = ref('')
const error = ref('')
const overview = ref<any>(null)
const findings = ref<any[]>([])
const sheet = ref<any>(null)
const retests = ref<any[]>([])
const orders = ref<any[]>([])
const traceData = ref<any>(null)
const scenario = ref<any>(null)
const tracePart = ref('鼎足')
const partOptions = computed(() => {
  const set = new Set<string>(['鼎足', '鼎腹', '鼎口沿'])
  findings.value.forEach((f) => f.part && set.add(f.part))
  return Array.from(set)
})
const log = ref<{ time: string; ok: boolean; text: string }[]>([])
const retestDepth = reactive<Record<string, string>>({})
const compDepth = reactive<Record<string, string>>({})
const compSurveyor = reactive<Record<string, string>>({})
const routingMap = reactive<Record<string, any>>({})
const actionResult = reactive<Record<string, any>>({})
const reviseModal = reactive<{ open: boolean; mode: string; finding: any; depth: string; surveyor: string; reason: string }>({
  open: false, mode: '修订测量', finding: null, depth: '', surveyor: '', reason: '',
})

function nowTime() {
  return new Date().toLocaleTimeString('zh-CN', { hour12: false })
}
function addLog(ok: boolean, text: string) {
  log.value.unshift({ time: nowTime(), ok, text })
  if (log.value.length > 30) log.value.pop()
}
function setFeedback(text: string) {
  message.value = text
  error.value = ''
}
async function safeRun(label: string, fn: () => Promise<any>, okLog = true) {
  busy.value = true
  error.value = ''
  try {
    const result = await fn()
    const text = result?.message || label
    setFeedback(text)
    addLog(okLog && result?.ok !== false, `${label}：${text}`)
    return result
  } catch (e) {
    const text = e instanceof Error ? e.message : String(e)
    error.value = text
    addLog(false, `${label}失败：${text}`)
    return null
  } finally {
    busy.value = false
  }
}

async function reloadAll() {
  const cn = censusNo.value.trim()
  const [ov, fl, sh, rt, wo] = await Promise.all([
    censusApi.overview().catch(() => null),
    censusApi.listFindings({ census_no: cn }).catch(() => ({ items: [] })),
    censusApi.listSheets(cn).catch(() => ({ items: [] })),
    censusApi.listRetests(cn).catch(() => ({ items: [] })),
    censusApi.listOrders(cn).catch(() => ({ items: [] })),
  ])
  overview.value = ov
  findings.value = fl.items || []
  sheet.value = (sh.items || [])[0] || null
  retests.value = rt.items || []
  orders.value = wo.items || []
  orders.value.forEach((o: any) => {
    if (!compDepth[o.order_no]) compDepth[o.order_no] = String(o.review?.to_value_mm ?? 5)
    if (!compSurveyor[o.order_no]) compSurveyor[o.order_no] = o.review?.revised_by || '迟到测量员'
  })
}

function lastRevision(f: any) {
  const revs = (f.measurement_versions || []).filter((m: any) => m.kind === '修订')
  return revs[revs.length - 1] || null
}
function statusClass(status: string) {
  if (['已签收', '已确认', '施工中', '已复测', '已回执'].includes(status)) return 'badge-ok'
  if (['待复核', '需复核', '在途', '待复测', '待补测', '待开工'].includes(status)) return 'badge-warn'
  return ''
}
function orderStatusClass(status: string) {
  if (status === '施工中') return 'badge-ok'
  if (status === '在途') return 'badge-warn'
  return ''
}

async function batchAll() {
  const res = await safeRun('批量签收', () => censusApi.batchSign({ census_no: censusNo.value.trim() }))
  if (res) {
    await reloadAll()
    traceData.value = null
  }
}
async function resendPart(part: string) {
  if (!part) {
    error.value = '该发现缺少部位，不能按部位重送'
    return
  }
  const res = await safeRun(`重送部位「${part}」`, () =>
    censusApi.batchSign({ census_no: censusNo.value.trim(), parts: [part] }))
  if (res) await reloadAll()
}
function openRevise(f: any, mode: string) {
  reviseModal.open = true
  reviseModal.mode = mode
  reviseModal.finding = f
  reviseModal.depth = String(f.depth_mm ?? '')
  reviseModal.surveyor = f.measurements?.[0]?.surveyor || ''
  reviseModal.reason = mode === '复测' ? '工作台发起复测' : '迟到测量员修订实测深度'
}
async function submitRevise() {
  const f = reviseModal.finding
  const depth = Number(reviseModal.depth)
  if (!f || !Number.isFinite(depth) || depth <= 0) {
    error.value = '请输入合法的正数深度（毫米）'
    return
  }
  const body = { depth_mm: depth, 测量人: reviseModal.surveyor, reason: reviseModal.reason }
  const path = reviseModal.mode === '复测' ? 'remeasure' : 'measurements'
  const res = await safeRun(`${reviseModal.mode} ${f.part}`, () =>
    censusApi[path === 'remeasure' ? 'remeasure' : 'addMeasurement'](f.finding_no, body))
  reviseModal.open = false
  if (res) {
    await reloadAll()
    tracePart.value = f.part
    await queryTrace()
  }
}
async function doRemeasure(f: any) {
  const res = await safeRun(`复测入口 ${f.part}`, () =>
    censusApi.remeasure(f.finding_no, { reason: '工作台核对缺口/病害复测入口' }))
  if (res) await reloadAll()
}
async function submitRetestEntry(r: any) {
  const depth = Number(retestDepth[r.retest_no])
  const body: Record<string, unknown> = { 测量人: '复测员' }
  if (Number.isFinite(depth) && depth > 0) body.depth_mm = depth
  const res = await safeRun(`提交复测 ${r.retest_no}`, () => censusApi.submitRetest(r.retest_no, body))
  if (res) await reloadAll()
}
async function queryTrace() {
  const res = await safeRun(`回查 ${tracePart.value}`, () =>
    censusApi.trace(censusNo.value.trim(), tracePart.value), false)
  if (res && res.ok !== false) traceData.value = res.trace || res
}
async function loadScenario() {
  const res = await safeRun('终检聚合', () => censusApi.scenario())
  if (res) scenario.value = res
}
async function composite(o: any) {
  const body = {
    new_measurement: {
      depth_mm: Number(compDepth[o.order_no] || 5),
      测量人: compSurveyor[o.order_no] || '迟到测量员',
      reason: '对在途现场工单同时提交新测量',
    },
    start_request: { operator: (o.evening_members || o.crew_members || ['晚班班组'])[0] },
  }
  const res = await safeRun(`复合提交 ${o.order_no}`, () => censusApi.composite(o.order_no, body))
  actionResult[o.order_no] = res?.start ? { ...res.start, message: res.message } : null
  if (res?.routing) routingMap[o.order_no] = res.routing
  if (res) {
    await reloadAll()
    tracePart.value = o.part
    await queryTrace()
  }
}
async function startOrder(o: any) {
  const res = await safeRun(`开始操作 ${o.order_no}`, () =>
    censusApi.startOrder(o.order_no, { operator: (o.evening_members || o.crew_members || ['晚班班组'])[0] }))
  actionResult[o.order_no] = res || null
  if (res) {
    await reloadAll()
    if (o.review?.review_no) await queryTrace()
  }
}
async function confirmOrder(o: any) {
  const reviewNo = o.review?.review_no || traceData.value?.review?.review_no
  if (!reviewNo) {
    error.value = '该工单当前没有待复核单，请先提交新测量'
    return
  }
  const res = await safeRun(`复核确认 ${reviewNo}`, () =>
    censusApi.confirmReview(reviewNo, { reviewer: '施工复核组', confirmed_depth_mm: o.review?.to_value_mm }))
  if (res) {
    await reloadAll()
    await queryTrace()
  }
}
async function rejectOrder(o: any) {
  const reviewNo = o.review?.review_no || traceData.value?.review?.review_no
  if (!reviewNo) {
    error.value = '该工单当前没有待复核单'
    return
  }
  const res = await safeRun(`复核驳回 ${reviewNo}`, () =>
    censusApi.rejectReview(reviewNo, { reviewer: '施工复核组', note: '修订依据不成立，维持原工艺' }))
  if (res) {
    await reloadAll()
    await queryTrace()
  }
}
async function showRouting(o: any) {
  const res = await safeRun(`接续判定 ${o.order_no}`, () => censusApi.routing(o.order_no), false)
  if (res?.routing) routingMap[o.order_no] = res.routing
}
async function doReassign(o: any) {
  const res = await safeRun(`开具改派单 ${o.order_no}`, () =>
    censusApi.reassign(o.order_no, { reason: '测量依据变化，晚间人员凭改派单接续', assignee: '应急修复二组' }))
  if (res?.reassignment) routingMap[o.order_no] = {
    decision: 'reassign', routing: '需要领取改派单', need_reassignment: true,
    reason: '已开具改派单', reassignment: res.reassignment,
  }
  await reloadAll()
}

onMounted(reloadAll)
</script>

<style scoped>
.census-bar { display: flex; flex-wrap: wrap; gap: 12px; align-items: flex-end; background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin-bottom: 12px; }
.census-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.census-field input, .census-field select { padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 13px; min-width: 180px; }
.census-stats { display: flex; flex-wrap: wrap; gap: 6px; }
.census-message { background: #ecfdf3; border: 1px solid #abefc6; color: #067647; padding: 8px 12px; border-radius: 6px; font-size: 13px; }
.panel { background: transparent; border: none; margin-bottom: 14px; }
.panel h3 { font-size: 15px; margin: 14px 0 8px; }
.panel h4 { font-size: 13px; margin: 12px 0 6px; color: #344054; }
.panel > .table-scroll, .panel > table, .panel .data-table { background: #fff; }
.grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; align-items: start; }
@media (max-width: 1100px) { .grid-2 { grid-template-columns: 1fr; } }
.badge { display: inline-block; background: #f2f4f7; color: #344054; border-radius: 999px; padding: 2px 10px; font-size: 12px; margin: 1px 2px; white-space: nowrap; }
.badge-ok { background: #ecfdf3; color: #067647; }
.badge-warn { background: #fffaeb; color: #b54708; }
.badge-danger { background: #fef3f2; color: #b42318; }
.muted { color: var(--muted); font-size: 12px; }
.depth-missing { color: #b42318; font-weight: 600; }
.rev-value { color: #b54708; font-weight: 700; }
.ok-text { color: #067647; font-weight: 600; }
.warn-text { color: #b54708; font-weight: 600; }
.sheet-head { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; font-size: 13px; }
.group-chips { margin-top: 8px; }
.reason-cell { max-width: 220px; font-size: 12px; color: #475467; }
.retest-submit { display: inline-flex; align-items: center; gap: 4px; margin-left: 6px; }
.mini-input { width: 84px; padding: 4px 6px; border: 1px solid var(--border); border-radius: 6px; font-size: 12px; }
.kv-block { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; }
.kv-title { font-size: 12px; color: var(--muted); margin-bottom: 6px; font-weight: 600; }
.basis-card { border: 1px dashed #98a2b3; border-radius: 8px; padding: 8px 10px; font-size: 13px; display: flex; flex-direction: column; gap: 4px; }
.basis-value { font-size: 14px; }
.check-list { margin: 0; padding-left: 18px; font-size: 13px; display: flex; flex-direction: column; gap: 6px; }
.order-card { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin-bottom: 10px; }
.order-head { display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; font-size: 13px; margin-bottom: 8px; }
.order-grid { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; }
.order-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.order-actions .btn { padding: 6px 10px; font-size: 12px; }
.routing-box { margin-top: 10px; border-radius: 8px; padding: 8px 12px; font-size: 13px; display: flex; flex-direction: column; gap: 2px; }
.routing-box.continue_original { background: #ecfdf3; border: 1px solid #abefc6; }
.routing-box.reassign { background: #fef3f2; border: 1px solid #fecdca; }
.action-result { margin-top: 8px; font-size: 12px; color: #067647; background: #ecfdf3; border-radius: 6px; padding: 6px 10px; }
.action-result.blocked { color: #b54708; background: #fffaeb; }
.census-log { max-height: 220px; }
.log-ok { color: #abefc6; }
.log-err { color: #fda29b; }
</style>
