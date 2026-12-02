<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '@/api/client'
import { usePanelStore } from '@/stores/panel'
import { useChart } from '@/composables/useChart'
import NavChart from '@/components/NavChart.vue'
import KlineChart from '@/components/KlineChart.vue'
import PerformanceChart from '@/components/PerformanceChart.vue'
import ProfitChart from '@/components/ProfitChart.vue'
import SectorChart from '@/components/SectorChart.vue'
import StockDialog from '@/components/StockDialog.vue'
import PositionManager from '@/components/PositionManager.vue'
import LedgerPanel from '@/components/LedgerPanel.vue'
import type { AccountReport, FundCode, HoldingItem, PenetrateInfo } from '@/api/types'
import type { EChartsOption } from 'echarts'

type ChartTab = 'nav' | 'kline' | 'performance' | 'profit' | 'sector'

const store = usePanelStore()
const penetrate = ref<PenetrateInfo | null>(null)
const holdings = ref<HoldingItem[]>([])
const loadingPen = ref(false)

const chartTab = ref<ChartTab>('nav')
const range = ref(250)
const profitVersion = ref(0)
const ranges = [
  { label: '1月', days: 22 },
  { label: '3月', days: 66 },
  { label: '6月', days: 130 },
  { label: '1年', days: 250 },
  { label: '全部', days: 900 },
]

const tabMeta: Record<ChartTab, { label: string; hint: string }> = {
  nav: { label: '净值走势', hint: '单位净值与均线，含历史买卖信号' },
  kline: { label: 'K线', hint: '关联基准指数日K（开高低收 + 均线 + 成交量）' },
  performance: { label: '业绩对比', hint: '基金与基准指数起点归一对比（超额收益一目了然）' },
  profit: { label: '我的收益', hint: '全部持仓的累计收益与收益率曲线' },
  sector: { label: '关联板块', hint: '关联板块（基准）指数走势' },
}

const benchmarkIndex = computed(() =>
  store.funds.find((f) => f.code === store.selectedFund)?.benchmark_index ?? '000300')

async function loadPenetrate(code: FundCode): Promise<void> {
  if (!code) return
  loadingPen.value = true
  try {
    penetrate.value = await api.penetrate(code)
    holdings.value = penetrate.value.holdings
  } finally {
    loadingPen.value = false
  }
}

// 前十大重仓权重条形图
const weightOption = computed<EChartsOption | null>(() => {
  const rows = [...holdings.value].sort((a, b) => a.weight - b.weight)
  if (!rows.length) return null
  return {
    tooltip: { trigger: 'axis', formatter: (p: unknown) => {
      const arr = p as { name: string; value: number }[]
      return `${arr[0]?.name}<br/>占净值 ${Number(arr[0]?.value).toFixed(2)}%`
    } },
    grid: { left: 90, right: 40, top: 8, bottom: 24 },
    xAxis: { type: 'value', axisLabel: { formatter: '{value}%' } },
    yAxis: { type: 'category', data: rows.map((r) => r.stock_name || r.stock_code),
             axisLabel: { fontSize: 11 } },
    series: [{
      type: 'bar',
      data: rows.map((r) => r.weight),
      barWidth: 12,
      itemStyle: { color: '#4d7cfe', borderRadius: [0, 4, 4, 0] },
      label: { show: true, position: 'right', fontSize: 10, formatter: '{c}%' },
    }],
  }
})

useChart(weightOption)

// 重仓股下钻：点击行 → 个股详情弹窗
const stockDialog = reactive({ visible: false, code: '', name: '' })

function openStock(row: { stock_code: string; stock_name: string | null }): void {
  stockDialog.code = row.stock_code
  stockDialog.name = row.stock_name || ''
  stockDialog.visible = true
}

const peTrend = computed(() => {
  const p = penetrate.value?.index.pe_percentile
  if (p == null) return { text: '—', cls: 'text-muted' }
  if (p <= 25) return { text: '低估', cls: 'text-pos' }
  if (p >= 75) return { text: '高估', cls: 'text-neg' }
  return { text: '中性', cls: 'text-muted' }
})

function onLedgerChanged(): void {
  void store.loadAll()
  // 持仓变动后让收益曲线重新拉数（用 key 触发重挂载，避免依赖 tab 抖动）
  profitVersion.value += 1
}

// ---------- 账户核算（流水精确核算）----------
const account = ref<AccountReport | null>(null)
const accFund = ref<string>('')

async function loadAccount(): Promise<void> {
  account.value = await api.account().catch(() => null)
  if (account.value?.funds.length && !accFund.value) accFund.value = account.value.funds[0].fund_code
}
loadAccount()

const accCurrent = computed(() =>
  account.value?.funds.find((f) => f.fund_code === accFund.value) ?? null)

const fmtY = (v: number | null | undefined): string =>
  v == null ? '—' : '¥' + Math.round(v).toLocaleString('zh-CN')

const divDialog = reactive({
  visible: false, saving: false, fundCode: '',
  date: new Date().toISOString().slice(0, 10),
  type: 'cash' as 'cash' | 'reinvest',
  cash: 100, shares: undefined as number | undefined, nav: undefined as number | undefined, note: '',
})

function openDividend(): void {
  divDialog.fundCode = accFund.value || store.funds[0]?.code || ''
  divDialog.visible = true
}

async function saveDividend(): Promise<void> {
  divDialog.saving = true
  try {
    await api.addDividend({
      fund_code: divDialog.fundCode, event_date: divDialog.date, type: divDialog.type,
      cash_amount: divDialog.type === 'cash' ? divDialog.cash : 0,
      shares: divDialog.type === 'reinvest' ? (divDialog.shares ?? 0) : 0,
      nav: divDialog.nav, note: divDialog.note,
    })
    ElMessage.success('分红已登记，核算已更新')
    divDialog.visible = false
    await loadAccount()
  } finally {
    divDialog.saving = false
  }
}

watch(() => store.selectedFund, (c) => { if (c) void loadPenetrate(c) })

onMounted(() => {
  if (!store.funds.length) {
    void store.loadAll().then(() => { if (store.selectedFund) void loadPenetrate(store.selectedFund) })
  } else if (store.selectedFund) {
    void loadPenetrate(store.selectedFund)
  }
})
</script>

<template>
  <!-- 全宽：金融图表工作台 -->
  <el-card shadow="never" class="chart-card">
    <template #header>
      <div class="chart-head">
        <el-radio-group v-model="chartTab" size="small">
          <el-radio-button v-for="(m, k) in tabMeta" :key="k" :value="k">{{ m.label }}</el-radio-button>
        </el-radio-group>
        <el-radio-group v-model="range" size="small" class="ranges">
          <el-radio-button v-for="r in ranges" :key="r.days" :value="r.days">{{ r.label }}</el-radio-button>
        </el-radio-group>
      </div>
      <div class="chart-hint text-muted">
        {{ tabMeta[chartTab].hint }}
        <template v-if="chartTab === 'kline' || chartTab === 'sector' || chartTab === 'performance'">
          · 基准 <b>{{ benchmarkIndex }}</b>
        </template>
      </div>
    </template>
    <div class="chart-stage">
      <NavChart v-if="chartTab === 'nav' && store.selectedFund" :fund-code="store.selectedFund" :days="range" />
      <KlineChart v-else-if="chartTab === 'kline'" :index-code="benchmarkIndex" :days="range" />
      <PerformanceChart v-else-if="chartTab === 'performance' && store.selectedFund" :fund-code="store.selectedFund" :days="range" />
      <ProfitChart v-else-if="chartTab === 'profit'" :key="profitVersion" :days="range" />
      <SectorChart v-else-if="chartTab === 'sector' && store.selectedFund" :fund-code="store.selectedFund" :days="range" />
      <el-empty v-else description="请先在设置中添加基金" :image-size="60" />
    </div>
  </el-card>

  <div class="holdings">
    <div class="col">
      <el-card shadow="never">
        <template #header>
          <div class="card-title">
            基金穿透
            <template v-if="penetrate">
              <el-tag size="small" effect="plain">{{ penetrate.index.name }}（{{ penetrate.index.code }}）</el-tag>
              <span class="text-muted" style="font-size: 12px">
                <template v-if="penetrate.index.price_proxy">价格 {{ penetrate.index.pe?.toFixed(2) ?? '—' }} · 分位(代理)</template>
                <template v-else>PE {{ penetrate.index.pe?.toFixed(2) ?? '—' }} · 分位<el-tooltip v-if="penetrate.index.percentile_source === 'external'" content="蛋卷近10年分位快照（自有PE历史累积中）" placement="top"><el-tag size="small" type="info" effect="plain" style="margin-left: 4px">外部分位</el-tag></el-tooltip></template>
                <b :class="peTrend.cls">{{ penetrate.index.pe_percentile?.toFixed(1) ?? '—' }}%（{{ peTrend.text }}）</b>
              </span>
              <span v-if="penetrate.estimate.estimated_change_pct != null" class="text-muted" style="font-size: 12px">
                盘中估算
                <b :class="penetrate.estimate.estimated_change_pct >= 0 ? 'text-pos' : 'text-neg'">
                  {{ penetrate.estimate.estimated_change_pct >= 0 ? '+' : '' }}{{ penetrate.estimate.estimated_change_pct.toFixed(2) }}%
                </b>
              </span>
            </template>
          </div>
        </template>
        <el-table v-loading="loadingPen" :data="holdings" size="small" max-height="300"
                  :row-style="{ cursor: 'pointer' }" @row-click="openStock">
          <el-table-column prop="stock_code" label="代码" width="100">
            <template #default="{ row }"><span class="drill">{{ row.stock_code }}</span></template>
          </el-table-column>
          <el-table-column prop="stock_name" label="重仓股 ↓" min-width="140">
            <template #default="{ row }"><span class="drill">{{ row.stock_name }}</span></template>
          </el-table-column>
          <el-table-column prop="weight" label="占净值比" width="110" align="right">
            <template #default="{ row }">{{ row.weight.toFixed(2) }}%</template>
          </el-table-column>
        </el-table>
        <div v-if="holdings[0]" class="text-muted" style="font-size: 12px; margin-top: 6px">
          {{ holdings[0].report_date }} 期前十大重仓 · 合计占比
          {{ holdings.reduce((s, h) => s + h.weight, 0).toFixed(1) }}% · 点击行查看个股行情走势
        </div>
      </el-card>

      <el-card shadow="never">
        <template #header><div class="card-title">重仓股权重分布</div></template>
        <div v-if="weightOption" ref="el" class="chart-box-sm" />
        <el-empty v-else description="暂无持仓数据：运行一次流水线后会自动采集基金季报持仓" :image-size="60" />
      </el-card>
    </div>

    <div class="col">
      <el-card shadow="never">
        <template #header><div class="card-title">持仓对账（份额 × 最新净值 → 市值与盈亏）</div></template>
        <LedgerPanel />
      </el-card>

      <el-card shadow="never">
        <template #header><div class="card-title">持仓维护（风控现金缓冲依据）</div></template>
        <PositionManager @changed="onLedgerChanged" />
      </el-card>

      <el-card shadow="never">
        <template #header>
          <div class="card-title">
            账户核算（交易流水精确核算）
            <el-button size="small" type="primary" plain @click="openDividend">记分红</el-button>
          </div>
        </template>
        <div v-if="!account?.has_flow" class="text-muted" style="font-size: 12px; line-height: 1.7">
          暂无交易流水——在「每日信号」页记录执行（含手续费）后，这里自动核算摊薄成本、
          已实现/浮动盈亏与金额加权收益率（XIRR）。
        </div>
        <template v-else>
          <div class="acc-totals">
            <span>市值 <b>{{ fmtY(account.totals.market_value) }}</b></span>
            <span>总收益 <b :class="account.totals.total_pnl >= 0 ? 'text-pos' : 'text-neg'">{{ fmtY(account.totals.total_pnl) }}</b></span>
            <span>已实现 <b :class="account.totals.realized_pnl >= 0 ? 'text-pos' : 'text-neg'">{{ fmtY(account.totals.realized_pnl) }}</b></span>
            <span>浮动 <b :class="account.totals.unrealized_pnl >= 0 ? 'text-pos' : 'text-neg'">{{ fmtY(account.totals.unrealized_pnl) }}</b></span>
            <span>分红 <b>{{ fmtY(account.totals.dividends_cash) }}</b></span>
            <span>费用 <b class="text-neg">{{ fmtY(account.totals.fees_paid) }}</b></span>
            <span>XIRR <b>{{ account.totals.xirr === null ? '—' : (account.totals.xirr * 100).toFixed(1) + '%' }}</b></span>
          </div>
          <el-table :data="account.funds" size="small" stripe style="margin-top: 10px">
            <el-table-column label="基金" min-width="110">
              <template #default="{ row }">
                <a class="acc-link" @click="accFund = row.fund_code; store.selectedFund = row.fund_code">{{ row.fund_name }}</a>
              </template>
            </el-table-column>
            <el-table-column label="份额" width="86" align="right">
              <template #default="{ row }">{{ row.shares.toLocaleString() }}<el-tooltip v-if="row.shares_drift !== null && row.shares_drift > 0.01" :content="`与手工录入份额差 ${(row.shares_drift * 100).toFixed(1)}%，请核对流水`" placement="top"><el-tag size="small" type="warning" effect="plain" style="margin-left: 4px">偏</el-tag></el-tooltip></template>
            </el-table-column>
            <el-table-column label="摊薄成本" width="90" align="right">
              <template #default="{ row }">{{ row.avg_cost === null ? '—' : row.avg_cost.toFixed(4) }}</template>
            </el-table-column>
            <el-table-column label="已实现" width="86" align="right">
              <template #default="{ row }"><span :class="row.realized_pnl >= 0 ? 'text-pos' : 'text-neg'">{{ fmtY(row.realized_pnl) }}</span></template>
            </el-table-column>
            <el-table-column label="浮动" width="86" align="right">
              <template #default="{ row }"><span :class="row.unrealized_pnl >= 0 ? 'text-pos' : 'text-neg'">{{ fmtY(row.unrealized_pnl) }}</span></template>
            </el-table-column>
            <el-table-column label="XIRR" width="76" align="right">
              <template #default="{ row }">{{ row.xirr === null ? '—' : (row.xirr * 100).toFixed(0) + '%' }}</template>
            </el-table-column>
          </el-table>
          <template v-if="accCurrent">
            <div class="acc-sub text-muted">交易流水 · {{ accCurrent.fund_name }}（{{ accCurrent.flow_count }} 条）</div>
            <el-table :data="accCurrent.flows" size="small" stripe max-height="240">
              <el-table-column prop="date" label="日期" width="96" />
              <el-table-column prop="type" label="类型" width="80" />
              <el-table-column label="金额" width="100" align="right">
                <template #default="{ row }">
                  <span :class="row.amount >= 0 ? 'text-pos' : 'text-neg'">{{ fmtY(row.amount) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="份额" width="86" align="right">
                <template #default="{ row }">{{ row.shares ? row.shares.toLocaleString() : '—' }}</template>
              </el-table-column>
              <el-table-column label="净值" width="76" align="right">
                <template #default="{ row }">{{ row.nav ?? '—' }}</template>
              </el-table-column>
              <el-table-column label="费" width="60" align="right">
                <template #default="{ row }">{{ row.fee ? '¥' + row.fee : '—' }}</template>
              </el-table-column>
              <el-table-column prop="note" label="备注" min-width="90" show-overflow-tooltip />
            </el-table>
            <div class="acc-sub text-muted" v-if="accCurrent.xirr !== null && accCurrent.fund_growth_pct !== null">
              归因：金额加权 {{ (accCurrent.xirr * 100).toFixed(1) }}%（年化） vs 基金同期涨幅 {{ accCurrent.fund_growth_pct.toFixed(1) }}%
              （持有年化 {{ accCurrent.hold_annualized_pct === null ? '—' : accCurrent.hold_annualized_pct.toFixed(0) + '%' }}）
              ——差值为申赎行为（择时与费率）的贡献。
            </div>
          </template>
        </template>
      </el-card>

      <el-dialog v-model="divDialog.visible" title="登记分红" width="420px">
        <el-form label-width="90px">
          <el-form-item label="基金">
            <el-select v-model="divDialog.fundCode" style="width: 100%">
              <el-option v-for="f in store.funds" :key="f.code" :value="f.code" :label="f.name" />
            </el-select>
          </el-form-item>
          <el-form-item label="日期">
            <el-date-picker v-model="divDialog.date" type="date" value-format="YYYY-MM-DD" style="width: 100%" />
          </el-form-item>
          <el-form-item label="类型">
            <el-radio-group v-model="divDialog.type">
              <el-radio-button value="cash">现金分红</el-radio-button>
              <el-radio-button value="reinvest">红利再投</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="divDialog.type === 'cash'" label="到账金额">
            <el-input-number v-model="divDialog.cash" :min="0.01" :step="50" style="width: 100%" />
          </el-form-item>
          <template v-else>
            <el-form-item label="新增份额">
              <el-input-number v-model="divDialog.shares" :min="0.01" :step="10" style="width: 100%" />
            </el-form-item>
            <el-form-item label="分红日净值">
              <el-input-number v-model="divDialog.nav" :min="0" :step="0.01" :precision="4" style="width: 100%" />
            </el-form-item>
          </template>
          <el-form-item label="备注">
            <el-input v-model="divDialog.note" placeholder="选填" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="divDialog.visible = false">取消</el-button>
          <el-button type="primary" :loading="divDialog.saving" @click="saveDividend">保存</el-button>
        </template>
      </el-dialog>
    </div>

    <StockDialog v-model="stockDialog.visible" :code="stockDialog.code"
                 :fallback-name="stockDialog.name" />
  </div>
</template>

<style scoped lang="scss">
.chart-card { margin-bottom: 16px; }
.chart-head {
  display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
  .ranges { margin-left: auto; }
}
.chart-hint { font-size: 11px; margin-top: 6px; }
.chart-stage {
  height: 420px;
  // 图表铺满舞台高度（K 线的双 grid 需要更多纵向空间）
  :deep(.chart-box) { height: 100%; }
}
.holdings { display: grid; grid-template-columns: minmax(0, 1.7fr) minmax(340px, 1fr); gap: 16px; }
@media (max-width: 1200px) { .holdings { grid-template-columns: 1fr; } }
.col { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.acc-totals { display: flex; gap: 16px; flex-wrap: wrap; font-size: 12px; color: var(--muted);
  b { color: var(--text); margin-left: 2px; } }
.acc-link { cursor: pointer; &:hover { color: var(--accent); } }
.drill { cursor: pointer; &:hover { color: var(--accent); text-decoration: underline; } }
.acc-sub { font-size: 11px; margin: 10px 0 6px; }
</style>
