<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useRouter } from 'vue-router'
import { api } from '@/api/client'
import { usePanelStore } from '@/stores/panel'
import { actionTag } from '@/utils/ui'
import { useChart } from '@/composables/useChart'
import type { Overview, LedgerResponse, RuntimeStatus, TodoResponse, IntradayDecision } from '@/api/types'
import type { EChartsOption } from 'echarts'

const router = useRouter()
const store = usePanelStore()

const overview = ref<Overview | null>(null)
const runtime = ref<RuntimeStatus | null>(null)
const todo = ref<TodoResponse | null>(null)
const intraday = ref<IntradayDecision | null>(null)
const intradayRunning = ref(false)

async function loadIntraday(): Promise<void> {
  intraday.value = await api.intraday().catch(() => null)
}

async function runIntraday(): Promise<void> {
  intradayRunning.value = true
  try {
    const r = await api.runIntraday()
    if (r.skipped) ElMessage.warning(r.skipped)
    else ElMessage.success(`盘中决策已生成（${r.count} 只基金）`)
    await loadIntraday()
  } finally {
    intradayRunning.value = false
  }
}
const ledger = ref<LedgerResponse>({ rows: [], summary: { market_value: 0, daily_pnl: 0, pnl: 0, cost_total: 0, pnl_pct: null } })
const quickCode = ref('')

const stats = computed(() => overview.value?.stats)

const donutOption = computed<EChartsOption | null>(() => {
  const rows = ledger.value.rows.filter((r) => (r.market_value ?? 0) > 0)
  if (!rows.length) return null
  return {
    tooltip: { trigger: 'item', formatter: '{b}<br/>市值 ¥{c}（{d}%）' },
    legend: { bottom: 0, textStyle: { fontSize: 11 } },
    series: [{
      type: 'pie',
      radius: ['46%', '70%'],
      center: ['50%', '44%'],
      itemStyle: { borderColor: 'var(--panel)' },
      label: { formatter: '{d}%', fontSize: 11 },
      data: rows.map((r) => ({ name: r.fund_name || r.fund_code, value: Number(r.market_value) })),
    }],
  }
})

const RUN_STATUS_LABEL: Record<string, { label: string; ok: boolean }> = {
  ok: { label: '成功', ok: true },
  partial: { label: '部分失败', ok: false },
  failed: { label: '失败', ok: false },
  skipped_non_trading_day: { label: '非交易日跳过', ok: true },
  already_done: { label: '当日已完成', ok: true },
  intraday_ok: { label: '盘中决策成功', ok: true },
  intraday_partial: { label: '盘中决策部分失败', ok: false },
  already_done_intraday: { label: '盘中决策已完成', ok: true },
  skipped_non_trading_day_intraday: { label: '非交易日跳过', ok: true },
}

const healthRows = computed(() => {
  const s = stats.value
  if (!s) return []
  const rt = runtime.value
  const last = rt?.last_run
  const lastLabel = last
    ? `${last.finished_at.slice(5, 16)} · ${RUN_STATUS_LABEL[last.status]?.label ?? last.status}`
    : '从未运行'
  const backup = rt?.latest_backup
  return [
    { name: '净值数据最新日期', value: s.nav_latest ?? '—', ok: !!s.nav_latest },
    { name: '新闻数据最新时间', value: s.news_latest ?? '—', ok: !!s.news_latest },
    { name: '每日定时调度', value: s.scheduler_enabled ? `已启用 · ${rt?.scheduler.run_at ?? ''}` : '手动触发', ok: s.scheduler_enabled },
    { name: '下次自动运行', value: rt?.next_run ? rt.next_run.slice(5, 16) : '—', ok: !!rt?.next_run },
    { name: '下次盘中决策', value: rt?.next_intraday_run ? rt.next_intraday_run.slice(5, 16) : '未启用', ok: !!rt?.next_intraday_run },
    { name: '最近流水线运行', value: lastLabel, ok: !!last && (RUN_STATUS_LABEL[last.status]?.ok ?? false) },
    { name: '数据备份', value: backup ? `${backup.date} · ${(backup.size_bytes / 1024).toFixed(0)}KB` : '无备份', ok: !!backup },
    { name: '信号告警推送', value: s.notifications_enabled ? '已启用' : '未配置', ok: s.notifications_enabled },
  ]
})

const idxClass = (v: number): string => (v >= 0 ? 'text-pos' : 'text-neg')

const fmtMoney = (v: number): string =>
  v >= 1e4 ? `¥${(v / 1e4).toFixed(1)}万` : `¥${Math.round(v / 100) * 100}`

const ageLabel = (d: number): { text: string; type: 'success' | 'warning' } =>
  d <= 0 ? { text: '今日信号', type: 'success' } : { text: `迟到 ${d} 日`, type: 'warning' }

useChart(donutOption)

async function quickRun(): Promise<void> {
  if (quickCode.value) store.selectedFund = quickCode.value
  router.push('/signals')
}

onMounted(async () => {
  api.overview().then((o) => { overview.value = o }).catch(() => {})
  api.runtime().then((r) => { runtime.value = r }).catch(() => {})
  api.todo().then((t) => { todo.value = t }).catch(() => {})
  loadIntraday()
  api.ledger().then((l) => { ledger.value = { rows: l.rows, summary: l.summary } }).catch(() => {})
  if (!store.signals.length) void store.loadAll()
})
</script>

<template>
  <div class="dashboard" v-loading="!overview">
    <!-- 今日待办 -->
    <el-card v-if="todo" shadow="never" class="todo-card">
      <template #header>
        <div class="card-title">
          今日待办
          <span class="text-muted" style="font-size: 12px; font-weight: 400">{{ todo.summary }}</span>
          <el-button size="small" type="primary" plain style="margin-left: auto"
                     @click="router.push('/signals')">前往处理</el-button>
        </div>
      </template>
      <!-- 盘中决策（15:00 前有效）-->
      <div class="intraday-strip">
        <div class="intraday-head">
          <b>盘中决策</b>
          <span class="text-muted" style="font-size: 12px">
            15:00 前下单按今日净值成交
            <template v-if="intraday?.rows.length"> · 生成于 {{ intraday.rows[0].created_at.slice(11, 16) }}</template>
          </span>
          <el-button size="small" :loading="intradayRunning" style="margin-left: auto"
                     @click="runIntraday">{{ intraday?.rows.length ? '重新生成' : '立即生成' }}</el-button>
        </div>
        <template v-if="intraday?.rows.length">
          <div v-for="row in intraday.rows" :key="row.fund_code" class="intraday-row">
            <el-tag :type="actionTag(row.action).tagType" effect="dark" size="small">
              {{ actionTag(row.action).label }}
            </el-tag>
            <span class="todo-name">{{ row.fund_name }}</span>
            <span class="text-muted" style="font-size: 12px">
              建议仓位 {{ (row.target_position * 100).toFixed(0) }}% · 综合分 {{ row.composite_score.toFixed(2) }}
              <template v-if="row.est_change_pct !== null">
                · 盘中预估 <b :class="row.est_change_pct >= 0 ? 'text-pos' : 'text-neg'">
                  {{ row.est_change_pct >= 0 ? '+' : '' }}{{ row.est_change_pct.toFixed(2) }}%</b>
              </template>
            </span>
          </div>
        </template>
        <div v-else class="text-muted" style="font-size: 12px; padding: 4px 0">
          {{ intraday?.scheduled
            ? `每日 ${intraday.next_run?.slice(11, 16) ?? ''} 自动生成（也可点右上角立即生成）`
            : '未启用盘中调度——点右上角立即生成，或在设置页开启每日自动推送' }}
        </div>
      </div>
      <el-divider style="margin: 10px 0" />
      <el-alert v-if="todo.signal_stale" type="warning" :closable="false" show-icon
                :title="`最新信号为 ${todo.stale_lag_days} 个交易日前（${todo.signal_date}）——调度或数据可能中断`"
                style="margin-bottom: 12px" />
      <template v-if="todo.open.length">
        <div v-for="o in todo.open" :key="o.item.fund_code" class="todo-row"
             style="cursor: pointer" @click="store.selectedFund = o.item.fund_code; router.push('/holdings')">
          <el-tag :type="actionTag(o.item.action).tagType" effect="dark" size="small">
            {{ o.item.verb_label }}
          </el-tag>
          <span class="todo-name">{{ o.item.fund_name }}</span>
          <span class="todo-line">{{ o.item.action_line.trim() }}</span>
          <span v-if="o.item.amount_est" class="text-muted">≈ {{ fmtMoney(o.item.amount_est) }}</span>
          <el-tag :type="ageLabel(o.age_days).type" size="small" effect="plain">
            {{ ageLabel(o.age_days).text }}
          </el-tag>
          <el-tooltip :content="o.item.reason" placement="top" :show-after="200">
            <span class="todo-reason text-muted">{{ o.item.reason }}</span>
          </el-tooltip>
        </div>
      </template>
      <div v-else class="text-muted" style="padding: 4px 0">✓ 无待操作信号（最近一批均为 HOLD 或已处理）</div>
      <div v-if="todo.pending_confirmations.length" class="todo-sub text-muted">
        待净值确认：{{ todo.pending_confirmations.map(p => `${p.fund_name} ${p.exec_date}`).join('；') }}
        （T+1 晚间净值发布后自动确认）
      </div>
      <div v-if="todo.blocked.length" class="todo-sub text-muted">
        风控拦截（不执行）：{{ todo.blocked.map(b => b.fund_name).join('；') }}
      </div>
    </el-card>

    <!-- 指数概览 -->
    <div class="index-row">
      <div v-for="idx in overview?.indices ?? []" :key="idx.code" class="index-card">
        <div class="idx-name">{{ idx.name }}</div>
        <div class="idx-close" :class="idxClass(idx.change_pct)">{{ idx.close.toFixed(2) }}</div>
        <div class="idx-chg" :class="idxClass(idx.change_pct)">
          {{ idx.change_pct >= 0 ? '+' : '' }}{{ idx.change_pct.toFixed(2) }}%
          {{ idx.change_pct >= 0 ? '↑' : '↓' }}
        </div>
      </div>
      <div v-if="overview && !overview.indices.length" class="index-card">
        <div class="idx-name">指数行情</div>
        <div class="idx-close text-muted" style="font-size: 16px">数据源暂不可用</div>
      </div>
    </div>

    <!-- 统计卡 -->
    <div class="stat-row">
      <div class="stat-card">
        <div class="stat-label">自选基金</div>
        <div class="stat-value" style="color: var(--accent)">{{ stats?.funds ?? '—' }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">持仓基金</div>
        <div class="stat-value" style="color: var(--warn)">{{ stats?.holding_funds ?? '—' }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">今日操作信号</div>
        <div class="stat-value" style="color: var(--buy)">{{ stats?.today_signals ?? '—' }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">今日 Agent 调用</div>
        <div class="stat-value">{{ stats?.today_logs ?? '—' }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">AI 供应商</div>
        <div class="stat-value" style="color: var(--accent); font-size: 14px; line-height: 1.5">
          {{ store.modelName }}
        </div>
      </div>
      <div class="stat-card">
        <div class="stat-label">数据状态</div>
        <div class="stat-value" style="color: var(--sell)">
          {{ stats?.nav_latest ? '在线' : '离线' }}
        </div>
      </div>
    </div>

    <!-- 图表区 -->
    <div class="chart-row">
      <el-card shadow="never" class="grow">
        <template #header><div class="card-title">持仓分布（按市值）</div></template>
        <div v-if="donutOption" ref="el" class="chart-box" />
        <el-empty v-else description="暂无对账数据：请先在「持仓管理」录入份额与成本" :image-size="70" />
      </el-card>

      <el-card shadow="never" class="grow">
        <template #header><div class="card-title">最新信号摘要</div></template>
        <div v-if="store.signals.length" class="sig-list">
          <div v-for="s in store.signals" :key="s.fund_code" class="sig-row" @click="router.push('/signals')">
            <span class="sig-name">{{ s.fund_name }}</span>
            <el-tag :type="actionTag(s.action).tagType"
                    size="small" effect="dark">
              {{ actionTag(s.action).label }}
            </el-tag>
            <span :class="s.composite_score >= 0 ? 'text-pos' : 'text-neg'" style="margin-left: auto">
              {{ s.composite_score.toFixed(3) }}
            </span>
          </div>
        </div>
        <el-empty v-else description="暂无信号" :image-size="70" />
      </el-card>
    </div>

    <!-- 底部工具区 -->
    <div class="bottom-row">
      <el-card shadow="never" class="grow">
        <template #header><div class="card-title">快速分析</div></template>
        <div class="quick">
          <el-select v-model="quickCode" placeholder="选择基金" style="width: 260px">
            <el-option v-for="f in store.funds" :key="f.code" :value="f.code"
                       :label="`${f.name} (${f.code})`" />
          </el-select>
          <el-button type="primary" @click="quickRun">前往信号分析</el-button>
        </div>
      </el-card>

      <el-card shadow="never" class="grow">
        <template #header><div class="card-title">运行健康</div></template>
        <div class="health">
          <div v-for="h in healthRows" :key="h.name" class="health-row">
            <span class="text-muted">{{ h.name }}</span>
            <span :class="h.ok ? '' : 'text-muted'" style="font-weight: 600">{{ h.value }}</span>
            <el-tag :type="h.ok ? 'success' : 'info'" size="small" effect="plain">
              {{ h.ok ? '正常' : '未就绪' }}
            </el-tag>
          </div>
        </div>
      </el-card>
    </div>
  </div>
</template>

<style scoped lang="scss">
.dashboard { display: flex; flex-direction: column; gap: 16px; }
.todo-card {
  .card-title { gap: 12px; }
  .card-title > :first-child { margin-right: 0; }
}
.todo-row { display: flex; align-items: center; gap: 10px; padding: 8px 2px; font-size: 13px;
            border-bottom: 1px dashed var(--border);
            &:last-of-type { border-bottom: none; } }
.todo-name { font-weight: 600; white-space: nowrap; }
.todo-line { white-space: nowrap; }
.todo-reason { font-size: 12px; margin-left: auto; max-width: 360px; overflow: hidden;
               text-overflow: ellipsis; white-space: nowrap; }
.todo-sub { margin-top: 10px; font-size: 12px; line-height: 1.7; }
.intraday-strip { padding-bottom: 2px; }
.intraday-head { display: flex; align-items: center; gap: 10px; margin-bottom: 6px; }
.intraday-row { display: flex; align-items: center; gap: 10px; padding: 5px 0; font-size: 13px; }
.index-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 16px; }
.chart-row, .bottom-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(430px, 1fr)); gap: 16px; }
@media (max-width: 900px) { .chart-row, .bottom-row { grid-template-columns: 1fr; } }
.grow { min-width: 0; }

.sig-list { display: flex; flex-direction: column; }
.sig-row {
  display: flex; align-items: center; gap: 10px;
  padding: 9px 4px; font-size: 13px; cursor: pointer;
  border-bottom: 1px solid var(--border);
  &:last-child { border-bottom: none; }
  &:hover { background: var(--panel-2); }
  .sig-name { font-weight: 600; }
}
.quick { display: flex; gap: 12px; align-items: center; }
.health { display: flex; flex-direction: column; gap: 4px; }
.health-row {
  display: flex; align-items: center; gap: 10px;
  padding: 7px 4px; font-size: 13px;
  border-bottom: 1px dashed var(--border);
  &:last-child { border-bottom: none; }
  span:first-child { flex: 1; }
}
</style>
