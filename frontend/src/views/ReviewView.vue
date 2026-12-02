<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/api/client'
import { usePanelStore } from '@/stores/panel'
import type { FundInfo, SignalReviewReport, ReviewHorizonStat, ShuffleTestReport, AgentScorecard, AgentStat, ICABReport, EstimateEvalReport, FactorHealthReport, CalibrationReport } from '@/api/types'
import { useChart } from '@/composables/useChart'
import { ACCENT, UP_COLOR, DOWN_COLOR, axisLabelStyle, axisLineStyle, splitLineStyle } from '@/utils/chartTheme'
import type { EChartsOption } from 'echarts'

const router = useRouter()
const store = usePanelStore()
const funds = ref<FundInfo[]>([])
const fundCode = ref<string>('') // 空 = 全部基金合并
const report = ref<SignalReviewReport | null>(null)
const loading = ref(false)

const horizons = computed(() => report.value?.horizons ?? [])

// ---- 衰减曲线：柱 = 方向化平均收益，线 = 命中率 ----
const option = ref<EChartsOption | null>(null)
useChart(option)

function applyChart(r: SignalReviewReport): void {
  if (!r.decay_curve.length || r.evaluated === 0) {
    option.value = null
    return
  }
  option.value = {
    grid: { left: 48, right: 48, top: 36, bottom: 28 },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      formatter: (ps: any) =>
        (Array.isArray(ps) ? ps : [ps])
          .map((p: { seriesName: string; value: number; marker: string }) =>
            `${p.marker} ${p.seriesName}：${p.seriesName === '命中率' ? (p.value * 100).toFixed(1) + '%' : Number(p.value).toFixed(2) + '%'}`)
          .join('<br/>'),
    },
    legend: {
      data: ['方向化平均收益', '命中率'],
      top: 0, right: 0,
      textStyle: { fontSize: 11, color: 'rgba(255,255,255,0.55)' },
      itemWidth: 14, itemHeight: 9,
    },
    xAxis: {
      type: 'category',
      data: r.decay_curve.map((h) => `${h.horizon} 日`),
      axisLabel: { ...axisLabelStyle, interval: 0 },
      axisLine: axisLineStyle,
    },
    yAxis: [
      {
        type: 'value',
        name: '收益 %',
        nameTextStyle: { fontSize: 10, color: 'rgba(255,255,255,0.45)' },
        axisLabel: axisLabelStyle, splitLine: splitLineStyle,
      },
      {
        type: 'value',
        name: '命中率',
        min: 0, max: 1,
        nameTextStyle: { fontSize: 10, color: 'rgba(255,255,255,0.45)' },
        axisLabel: { ...axisLabelStyle, formatter: (v: number) => `${Math.round(v * 100)}%` },
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: '方向化平均收益',
        type: 'bar',
        barWidth: 26,
        data: r.decay_curve.map((h) => h.avg_return_pct ?? 0),
        itemStyle: {
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          color: (p: any) => (Number(p.value) >= 0 ? UP_COLOR : DOWN_COLOR),
          borderRadius: [3, 3, 0, 0],
        },
      },
      {
        name: '命中率',
        type: 'line',
        yAxisIndex: 1,
        data: r.decay_curve.map((h) => h.win_rate ?? 0),
        symbol: 'circle', symbolSize: 7,
        lineStyle: { width: 2, color: ACCENT },
        itemStyle: { color: ACCENT },
      },
    ],
  }
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const r = await api.signalReview(fundCode.value || undefined)
    report.value = r
    applyChart(r)
    void loadScorecard()
  } finally {
    loading.value = false
  }
}

watch(fundCode, load)
onMounted(() => {
  api.listFunds().then((f) => { funds.value = f })
  void load()
})

// ---- 分方向统计表（BUY / SELL × 各持有期）----
interface ActionRow {
  action: string
  cells: (ReviewHorizonStat | null)[]
}
const actionRows = computed<ActionRow[]>(() => {
  const r = report.value
  if (!r) return []
  return ['BUY', 'SELL']
    .filter((a) => r.by_action[a])
    .map((a) => ({
      action: a,
      cells: horizons.value.map((n) => r.by_action[a]?.find((h) => h.horizon === n) ?? null),
    }))
})

function fmtPct(v: number | null | undefined): string {
  return v === null || v === undefined ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`
}
function fmtRate(v: number | null | undefined): string {
  return v === null || v === undefined ? '—' : `${(v * 100).toFixed(1)}%`
}

// ---- 明细表 ----
const detailRows = computed(() => (report.value?.details ?? []).slice(0, 100))
const fundNameMap = computed(() => Object.fromEntries(funds.value.map((f) => [f.code, f.name])))

// ---- 打乱对照 ----
const shuffle = ref<ShuffleTestReport | null>(null)
const shuffling = ref(false)

async function runShuffle(): Promise<void> {
  shuffling.value = true
  try {
    shuffle.value = await api.shuffleTest(fundCode.value || undefined)
  } finally {
    shuffling.value = false
  }
}

watch(fundCode, () => { shuffle.value = null })

function shuffleTagType(v: string): 'success' | 'danger' | 'info' {
  return v === '显著优于随机' ? 'success' : v === '显著差于随机' ? 'danger' : 'info'
}

// ---- 分 Agent 记分卡 ----
const scorecard = ref<AgentScorecard | null>(null)

async function loadScorecard(): Promise<void> {
  try {
    scorecard.value = await api.agentScorecard(fundCode.value || undefined)
  } catch { /* 记分卡失败不阻塞复盘主体 */ }
}

function scorecardTagType(v: string): 'success' | 'danger' | 'warning' | 'info' {
  if (v === '显著正向') return 'success'
  if (v.includes('反向')) return 'danger'
  if (v === '方向正确不显著') return 'warning'
  return 'info'
}

const scorecardRows = computed<(AgentStat & { isComposite?: boolean })[]>(() => {
  const sc = scorecard.value
  if (!sc) return []
  const rows = sc.agents.filter((a) => a.samples > 0)
  return sc.composite ? [...rows, { ...sc.composite, isComposite: true }] : rows
})

function scorecardRowClass({ row }: { row: AgentStat & { isComposite?: boolean } }): string {
  return row.isComposite ? 'composite-row' : ''
}

// ---- IC 调权 A/B 对照 ----
const icab = ref<ICABReport | null>(null)
const icabRunning = ref(false)

async function runICAB(): Promise<void> {
  icabRunning.value = true
  try {
    icab.value = await api.icABTest(fundCode.value || undefined)
  } finally {
    icabRunning.value = false
  }
}

watch(fundCode, () => { icab.value = null })

function icVerdictType(v: string): 'success' | 'danger' | 'info' {
  if (v.includes('IC 调权更优')) return 'success'
  if (v.includes('关闭更优')) return 'danger'
  return 'info'
}

// ---- T-1 估算误差 ----
const estEval = ref<EstimateEvalReport | null>(null)
const estRunning = ref(false)

async function runEstEval(): Promise<void> {
  estRunning.value = true
  try {
    estEval.value = await api.estimateEval(fundCode.value || undefined)
  } finally {
    estRunning.value = false
  }
}

watch(fundCode, () => { estEval.value = null })

function estVerdictType(v: string): 'success' | 'warning' | 'info' {
  if (v.includes('估算可信')) return 'success'
  if (v.includes('误差偏大')) return 'warning'
  return 'info'
}

const STRAT: Record<string, string> = { holdings: '前十大加权', benchmark: '基准全暴露' }

// ---- 因子失效监控 ----
const factorHlth = ref<FactorHealthReport | null>(null)
const factorRunning = ref(false)

async function runFactorHealth(): Promise<void> {
  factorRunning.value = true
  try {
    factorHlth.value = await api.factorHealth(fundCode.value || undefined)
  } finally {
    factorRunning.value = false
  }
}

watch(fundCode, () => { factorHlth.value = null })

const factorRows = computed(() =>
  (factorHlth.value?.funds ?? []).flatMap((f) =>
    f.factors.map((x) => ({ ...x, fund_name: f.fund_name }))))

// ---- 概率校准 ----
const calib = ref<CalibrationReport | null>(null)
const calibRunning = ref(false)

async function runCalib(): Promise<void> {
  calibRunning.value = true
  try {
    calib.value = await api.calibration(fundCode.value || undefined)
  } finally {
    calibRunning.value = false
  }
}

watch(fundCode, () => { calib.value = null })

function factorStatusLabel(s: string): string {
  return { ok: '正常', watch: '观察', degraded: '退化', insufficient: '样本不足' }[s] ?? s
}

function factorStatusType(s: string): 'success' | 'warning' | 'danger' | 'info' {
  if (s === 'ok') return 'success'
  if (s === 'watch') return 'warning'
  if (s === 'degraded') return 'danger'
  return 'info'
}
</script>

<template>
  <div class="review-page" v-loading="loading">
    <!-- 结论卡 -->
    <el-card shadow="never" class="mb">
      <template #header>
        <div class="card-title">
          信号复盘
          <el-select v-model="fundCode" style="width: 220px" size="small" placeholder="全部基金">
            <el-option label="全部基金（合并）" value="" />
            <el-option v-for="f in funds" :key="f.code" :value="f.code" :label="`${f.name} (${f.code})`" />
          </el-select>
        </div>
      </template>

      <el-empty v-if="report && report.total_signals === 0" description="尚无历史信号——运行流水线积累数据后，这里会回答「这套系统到底准不准」" />

      <template v-else-if="report">
        <div class="verdict" :class="{ good: report.best_horizon !== null }">{{ report.verdict }}</div>
        <div class="stat-row">
          <div class="stat">
            <div class="stat-num">{{ report.total_signals }}</div>
            <div class="stat-label">历史信号</div>
          </div>
          <div class="stat">
            <div class="stat-num">{{ report.actionable }}</div>
            <div class="stat-label">BUY / SELL</div>
          </div>
          <div class="stat">
            <div class="stat-num">{{ report.evaluated }}</div>
            <div class="stat-label">已可评估</div>
          </div>
          <div class="stat">
            <div class="stat-num">{{ report.pending }}</div>
            <div class="stat-label">待净值到账</div>
          </div>
          <div class="stat">
            <div class="stat-num">{{ report.best_horizon !== null ? report.best_horizon + ' 日' : '—' }}</div>
            <div class="stat-label">信号有效期</div>
          </div>
        </div>
        <div class="hint">
          口径：T 日收盘出信号 → 按 T+1 净值入场 → 统计 N 日方向化收益（BUY 涨 / SELL 跌为命中）。
          均值 &gt; 0 即信号有信息量，峰值 N 即有效期。
        </div>
      </template>
    </el-card>

    <template v-if="report && report.evaluated > 0">
      <!-- 衰减曲线 -->
      <el-card shadow="never" class="mb">
        <template #header><div class="card-title">信号衰减曲线（持有 N 日的方向化收益与命中率）</div></template>
        <div ref="chartEl" class="chart" />
      </el-card>

      <!-- 分方向统计 -->
      <el-card shadow="never" class="mb">
        <template #header><div class="card-title">分方向统计</div></template>
        <el-table :data="actionRows" size="small" stripe>
          <el-table-column label="方向" width="70">
            <template #default="{ row }">
              <el-tag :type="row.action === 'BUY' ? 'danger' : 'success'" effect="dark" size="small">
                {{ row.action }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column v-for="(n, i) in horizons" :key="n" :label="`${n} 日`" align="center">
            <template #default="{ row }">
              <span v-if="row.cells[i] && row.cells[i]!.samples > 0">
                <span :class="(row.cells[i]!.avg_return_pct ?? 0) >= 0 ? 'text-pos' : 'text-neg'">
                  {{ fmtPct(row.cells[i]!.avg_return_pct) }}
                </span>
                <span class="sub">命中 {{ fmtRate(row.cells[i]!.win_rate) }} · n={{ row.cells[i]!.samples }}</span>
              </span>
              <span v-else class="sub">—</span>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <!-- 分基金统计 -->
      <el-card v-if="report.by_fund.length > 1" shadow="never" class="mb">
        <template #header><div class="card-title">分基金统计</div></template>
        <el-table :data="report.by_fund" size="small" stripe>
          <el-table-column label="基金" min-width="160">
            <template #default="{ row }">
              <span class="drill" @click="store.selectedFund = row.fund_code; router.push('/holdings')">
                {{ row.fund_name }} <span class="sub">({{ row.fund_code }})</span>
              </span>
            </template>
          </el-table-column>
          <el-table-column prop="evaluated" label="可评估" width="80" align="center" />
          <el-table-column v-for="(n, i) in horizons" :key="n" :label="`${n} 日`" align="center">
            <template #default="{ row }">
              <span v-if="row.horizons[i] && row.horizons[i]!.samples > 0">
                <span :class="(row.horizons[i]!.avg_return_pct ?? 0) >= 0 ? 'text-pos' : 'text-neg'">
                  {{ fmtPct(row.horizons[i]!.avg_return_pct) }}
                </span>
                <span class="sub">命中 {{ fmtRate(row.horizons[i]!.win_rate) }}</span>
              </span>
              <span v-else class="sub">—</span>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <!-- 打乱对照 -->
      <el-card shadow="never" class="mb">
        <template #header>
          <div class="card-title">
            打乱对照（shuffle test）
            <el-button size="small" type="primary" plain :loading="shuffling" @click="runShuffle">
              {{ shuffle ? '重新检验' : '运行检验' }}
            </el-button>
          </div>
        </template>
        <div v-if="!shuffle" class="hint">
          最狠也最诚实的自检：保持方向组合不变、把入场日随机打乱 N 次构造对照分布。
          若真实信号收益与随机对照无显著差异（p &gt; 0.05）→ 系统不含择时信息。
        </div>
        <template v-else>
          <div class="verdict" :class="{ good: shuffle.verdict.includes('显著优于随机') }">{{ shuffle.verdict }}</div>
          <el-table :data="shuffle.horizons" size="small" stripe>
            <el-table-column label="持有期" width="80" align="center">
              <template #default="{ row }">{{ row.horizon }} 日</template>
            </el-table-column>
            <el-table-column label="真实信号" width="100" align="center">
              <template #default="{ row }">
                <span v-if="row.real_avg_pct !== null" :class="row.real_avg_pct >= 0 ? 'text-pos' : 'text-neg'">
                  {{ fmtPct(row.real_avg_pct) }}
                </span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column label="随机对照" width="130" align="center">
              <template #default="{ row }">
                <span v-if="row.null_mean_pct !== null">
                  {{ fmtPct(row.null_mean_pct) }} ±{{ (row.null_std_pct ?? 0).toFixed(2) }}
                </span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column prop="z_score" label="z 值" width="80" align="center">
              <template #default="{ row }">
                <span v-if="row.z_score !== null" :class="row.z_score >= 0 ? 'text-pos' : 'text-neg'">
                  {{ row.z_score.toFixed(2) }}
                </span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column prop="p_value" label="p 值" width="80" align="center">
              <template #default="{ row }">
                <span v-if="row.p_value !== null">{{ row.p_value.toFixed(3) }}</span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column label="结论" min-width="140">
              <template #default="{ row }">
                <el-tag :type="shuffleTagType(row.verdict)" size="small" effect="plain">{{ row.verdict }}</el-tag>
                <span class="sub">n={{ row.samples }}</span>
              </template>
            </el-table-column>
          </el-table>
          <div class="hint">p = P(随机对照 ≥ 真实)，单侧；多持有期同时检验存在多重比较膨胀，结论作探索性诊断。</div>
        </template>
      </el-card>

      <!-- 分 Agent 记分卡 -->
      <el-card v-if="scorecard && scorecardRows.length" shadow="never" class="mb">
        <template #header>
          <div class="card-title">
            分 Agent 记分卡
            <el-tag size="small" effect="plain">
              {{ scorecard.horizon }} 日口径{{ scorecard.horizon_source === 'auto' ? '（自动取信号有效期）' : '' }}
            </el-tag>
          </div>
        </template>
        <div class="verdict">{{ scorecard.verdict }}</div>
        <el-table :data="scorecardRows" size="small" stripe
                  :row-class-name="scorecardRowClass">
          <el-table-column label="Agent" width="110">
            <template #default="{ row }">
              <span :style="row.isComposite ? 'font-weight:700' : ''">{{ row.label }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="samples" label="样本" width="64" align="center" />
          <el-table-column label="命中率" width="90" align="center">
            <template #default="{ row }">{{ fmtRate(row.hit_rate) }}</template>
          </el-table-column>
          <el-table-column label="方向化收益" width="110" align="center">
            <template #default="{ row }">
              <span :class="(row.avg_return_pct ?? 0) >= 0 ? 'text-pos' : 'text-neg'">{{ fmtPct(row.avg_return_pct) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="t 值" width="80" align="center">
            <template #default="{ row }">
              <span v-if="row.t_stat !== null">{{ row.t_stat.toFixed(2) }}</span>
              <span v-else class="sub">—</span>
            </template>
          </el-table-column>
          <el-table-column label="自报置信度" width="100" align="center">
            <template #default="{ row }">
              <span v-if="row.avg_confidence !== null">{{ fmtRate(row.avg_confidence) }}</span>
              <span v-else class="sub">—</span>
            </template>
          </el-table-column>
          <el-table-column label="结论" min-width="140">
            <template #default="{ row }">
              <el-tag :type="scorecardTagType(row.verdict)" size="small" effect="plain">{{ row.verdict }}</el-tag>
            </template>
          </el-table-column>
        </el-table>
        <div class="hint">HOLD 判断不参与定向记分；「拖后腿」的 Agent 可在系统设置中降权，或开启 IC 自适应调权自动处理。</div>
      </el-card>




      <!-- 信号明细 -->
      <el-card shadow="never">
        <template #header><div class="card-title">信号明细（最近 100 条已评估）</div></template>
        <el-table :data="detailRows" size="small" stripe max-height="480">
          <el-table-column prop="trade_date" label="信号日" width="100" />
          <el-table-column label="基金" min-width="120">
            <template #default="{ row }">{{ fundNameMap[row.fund_code] ?? row.fund_code }}</template>
          </el-table-column>
          <el-table-column label="信号" width="70">
            <template #default="{ row }">
              <el-tag :type="row.action === 'BUY' ? 'danger' : 'success'" effect="dark" size="small">
                {{ row.action }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="entry_date" label="入场日" width="100" />
          <el-table-column v-for="n in horizons" :key="n" :label="`${n} 日`" width="86" align="center">
            <template #default="{ row }">
              <span v-if="row.returns_pct[String(n)] !== null && row.returns_pct[String(n)] !== undefined"
                    :class="(row.returns_pct[String(n)] ?? 0) >= 0 ? 'text-pos' : 'text-neg'">
                {{ fmtPct(row.returns_pct[String(n)]) }}
              </span>
              <span v-else class="sub">待</span>
            </template>
          </el-table-column>
        </el-table>
      </el-card>
    </template>

      <!-- IC 调权 A/B 对照 -->
      <el-card shadow="never" class="mb">
        <template #header>
          <div class="card-title">
            IC 调权对照（A/B 重放）
            <el-button size="small" type="primary" plain :loading="icabRunning" @click="runICAB">
              {{ icab ? '重新对照' : '运行对照' }}
            </el-button>
          </div>
        </template>
        <div v-if="!icab" class="hint">
          对历史每个信号日用 ≤当日 数据重算三路确定性 Agent（消息面不可离线复现，两臂同时剔除），
          仅比「开 / 关 IC 调权」两臂的信号质量——回答「IC 调权到底该不该默认开」。
        </div>
        <template v-else>
          <div class="verdict" :class="{ good: icVerdictType(icab.verdict) === 'success' }">
            {{ icab.verdict }}
            <el-tag size="small" effect="plain" style="margin-left: 8px">
              {{ icab.horizon }} 日口径{{ icab.horizon_source === 'auto' ? '（自动取信号有效期）' : '' }}
            </el-tag>
          </div>
          <el-table :data="icab.funds" size="small" stripe>
            <el-table-column label="基金" min-width="120">
              <template #default="{ row }">{{ row.fund_name }}</template>
            </el-table-column>
            <el-table-column prop="signal_days" label="重放信号日" width="90" align="center" />
            <el-table-column label="关闭：均值 / 命中率" width="130" align="center">
              <template #default="{ row }">
                <span v-if="row.off && row.off.avg_return_pct !== null" :class="row.off.avg_return_pct >= 0 ? 'text-pos' : 'text-neg'">
                  {{ fmtPct(row.off.avg_return_pct) }} / {{ fmtRate(row.off.win_rate) }}
                </span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column label="开启：均值 / 命中率" width="130" align="center">
              <template #default="{ row }">
                <span v-if="row.on && row.on.avg_return_pct !== null" :class="row.on.avg_return_pct >= 0 ? 'text-pos' : 'text-neg'">
                  {{ fmtPct(row.on.avg_return_pct) }} / {{ fmtRate(row.on.win_rate) }}
                </span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column label="Δ 均值" width="86" align="center">
              <template #default="{ row }">
                <span v-if="row.delta_avg_pct !== null" :class="row.delta_avg_pct >= 0 ? 'text-pos' : 'text-neg'">
                  {{ row.delta_avg_pct >= 0 ? '+' : '' }}{{ row.delta_avg_pct.toFixed(2) }}pp
                </span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column label="动作一致率" width="86" align="center">
              <template #default="{ row }">
                <span v-if="row.agreement_rate !== null">{{ fmtRate(row.agreement_rate) }}</span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column label="换手（关/开）" width="96" align="center">
              <template #default="{ row }">{{ row.churn_off }} / {{ row.churn_on }}</template>
            </el-table-column>
            <el-table-column label="结论" min-width="150">
              <template #default="{ row }">
                <el-tag :type="icVerdictType(row.verdict)" size="small" effect="plain">{{ row.verdict }}</el-tag>
              </template>
            </el-table-column>
          </el-table>
          <div v-if="icab.pooled_off && icab.pooled_on" class="hint">
            合并口径（{{ icab.pooled_off.evaluated }} vs {{ icab.pooled_on.evaluated }} 条可评估）：
            关闭 {{ fmtPct(icab.pooled_off.avg_return_pct) }} / 开启 {{ fmtPct(icab.pooled_on.avg_return_pct) }}
            （t 值 {{ icab.pooled_off.t_stat?.toFixed(2) ?? '—' }} / {{ icab.pooled_on.t_stat?.toFixed(2) ?? '—' }}）。
            IC 调整实际生效的信号日 {{ icab.funds.reduce((s, f) => s + f.ic_active_days, 0) }} / {{ icab.funds.reduce((s, f) => s + f.signal_days, 0) }}。
          </div>
          <div class="hint">无未来数据（每信号日仅用 ≤当日 序列）；IC 检验约月度重估，与实盘节奏一致；样本随净值历史自然积累。</div>
        </template>
      </el-card>
      <!-- T-1 估算误差 -->
      <el-card shadow="never" class="mb">
        <template #header>
          <div class="card-title">
            T-1 估算误差（离线重放）
            <el-button size="small" type="primary" plain :loading="estRunning" @click="runEstEval">
              {{ estEval ? '重新度量' : '运行度量' }}
            </el-button>
          </div>
        </template>
        <div v-if="!estEval" class="hint">
          对每个历史净值日用 ≤当日 数据重放净值估算器（前十大暴露 × 指数涨跌），与官方净值对照——
          回答「盘中估算到底多准、B 组要不要上 ML」。指数基金与主动基金的表现会显著不同。
        </div>
        <template v-else>
          <div class="verdict" :class="{ good: estVerdictType(estEval.verdict) === 'success' }">
            {{ estEval.verdict }}
          </div>
          <el-table :data="estEval.funds" size="small" stripe>
            <el-table-column label="基金" min-width="130">
              <template #default="{ row }">{{ row.fund_name }}</template>
            </el-table-column>
            <el-table-column prop="samples" label="样本" width="56" align="center" />
            <el-table-column label="生效策略" width="92" align="center">
              <template #default="{ row }">
                <el-tag size="small" effect="plain">{{ STRAT[row.est_strategy] ?? row.est_strategy }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="前十大：MAE / 命中" width="126" align="center">
              <template #default="{ row }">
                <span v-if="row.holdings.mae_pp !== null">
                  {{ row.holdings.mae_pp.toFixed(2) }}pp / {{ fmtRate(row.holdings.direction_hit_rate ?? 0) }}
                </span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column label="基准：MAE / 命中" width="126" align="center">
              <template #default="{ row }">
                <span v-if="row.benchmark.mae_pp !== null"
                      :class="row.recommended === 'benchmark' ? 'acc-good' : ''">
                  {{ row.benchmark.mae_pp.toFixed(2) }}pp / {{ fmtRate(row.benchmark.direction_hit_rate ?? 0) }}
                </span>
                <span v-else class="sub">—</span>
              </template>
            </el-table-column>
            <el-table-column label="数据推荐" width="92" align="center">
              <template #default="{ row }">
                <el-tag v-if="row.recommended && row.recommended !== row.est_strategy"
                        size="small" type="warning" effect="plain">{{ STRAT[row.recommended] ?? row.recommended }}</el-tag>
                <el-tag v-else size="small" type="success" effect="plain">与生效一致</el-tag>
              </template>
            </el-table-column>
          </el-table>
          <div class="hint">自动规则：名称含 指数/ETF/LOF → 基准全暴露（满仓跟指数），否则前十大加权；设置页基金表可覆盖。
            MAE ≤0.3pp 可信（ML 无必要）· ≤0.6pp 可作辅助参考 · &gt;0.6pp 再评估精度提升/ML。</div>
        </template>
      </el-card>

      <!-- 因子失效监控 -->
      <el-card shadow="never" class="mb">
        <template #header>
          <div class="card-title">
            因子失效监控
            <el-button size="small" type="primary" plain :loading="factorRunning" @click="runFactorHealth">
              {{ factorHlth ? '重新体检' : '运行体检' }}
            </el-button>
          </div>
        </template>
        <div v-if="!factorHlth" class="hint">
          用生产同款因子 IC 检验逐基金体检：显著反向（|t|≥2 且 IC&lt;0）判「退化」红牌，
          方向相反未显著判「观察」黄牌——IC 调权开启时自动降权处置，未开启时提示开启。
        </div>
        <template v-else>
          <div class="verdict" :class="{ good: factorHlth.degraded_total === 0 && factorHlth.watch_total === 0 }">
            {{ factorHlth.verdict }}
            <el-tag size="small" effect="plain" style="margin-left: 8px">
              IC 调权{{ factorHlth.ic_weighting_enabled ? '已开启' : '未开启' }}
            </el-tag>
          </div>
          <el-table v-if="factorRows.length" :data="factorRows" size="small" stripe>
            <el-table-column label="基金 / 因子" min-width="180">
              <template #default="{ row }">{{ row.fund_name }} · {{ row.label }}</template>
            </el-table-column>
            <el-table-column prop="samples" label="样本" width="64" align="center" />
            <el-table-column label="RankIC" width="84" align="center">
              <template #default="{ row }">
                <span :class="row.rank_ic >= 0 ? 'text-pos' : 'text-neg'">{{ row.rank_ic.toFixed(3) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="t 值" width="76" align="center">
              <template #default="{ row }">{{ row.ic_tstat.toFixed(2) }}</template>
            </el-table-column>
            <el-table-column label="原判" width="130" align="center">
              <template #default="{ row }">{{ row.verdict }}</template>
            </el-table-column>
            <el-table-column label="状态" width="86" align="center">
              <template #default="{ row }">
                <el-tag :type="factorStatusType(row.status)" size="small" effect="dark">
                  {{ factorStatusLabel(row.status) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="处置" min-width="220">
              <template #default="{ row }">
                <span class="text-muted" style="font-size: 12px">{{ row.advice || '—' }}</span>
              </template>
            </el-table-column>
          </el-table>
          <div class="hint">「连续为负」口径 = 滚动 30 日窗口 IC 为负的比例（ic_win_rate）偏低，即滚动意义上连续反向。</div>
        </template>
      </el-card>

      <!-- 概率校准 -->
      <el-card shadow="never" class="mb">
        <template #header>
          <div class="card-title">
            概率校准（score 当概率读数）
            <el-button size="small" type="primary" plain :loading="calibRunning" @click="runCalib">
              {{ calib ? '重新校准' : '运行校准' }}
            </el-button>
          </div>
        </template>
        <div v-if="!calib" class="hint">
          把 composite score 显式化为「未来 N 日上涨概率」并检验校准度：可靠性分桶
          （观测上涨频率是否随分数单调上升）+ Brier 分数（vs 恒猜均值盲猜）。
        </div>
        <template v-else>
          <div class="verdict" :class="{ good: (calib.brier_skill ?? 0) > 0.05 && calib.monotonic }">
            {{ calib.verdict }}
            <el-tag size="small" effect="plain" style="margin-left: 8px">
              {{ calib.horizon }} 日口径{{ calib.horizon_source === 'auto' ? '（自动取有效期）' : '' }}
            </el-tag>
          </div>
          <el-table :data="calib.buckets.filter(b => b.n > 0)" size="small" stripe>
            <el-table-column label="分数桶" width="80">
              <template #default="{ row }">{{ row.label }}</template>
            </el-table-column>
            <el-table-column prop="n" label="样本" width="64" align="center" />
            <el-table-column label="平均 score" width="96" align="center">
              <template #default="{ row }">{{ row.mean_score?.toFixed(3) ?? '—' }}</template>
            </el-table-column>
            <el-table-column label="隐含概率" width="96" align="center">
              <template #default="{ row }">{{ row.mean_p_hat === null ? '—' : fmtRate(row.mean_p_hat) }}</template>
            </el-table-column>
            <el-table-column label="实际上涨率" width="96" align="center">
              <template #default="{ row }">{{ row.observed_up_rate === null ? '—' : fmtRate(row.observed_up_rate) }}</template>
            </el-table-column>
          </el-table>
          <div class="hint" v-if="calib.brier !== null">
            Brier {{ calib.brier.toFixed(3) }} vs 盲猜基线 {{ calib.brier_baseline?.toFixed(3) }}
            （技巧分 {{ calib.brier_skill === null ? '—' : (calib.brier_skill * 100).toFixed(0) + '%' }}）
            · 分桶{{ calib.monotonic ? '单调' : '不单调' }} · 样本 {{ calib.n }}
          </div>
        </template>
      </el-card>
  </div>
</template>

<style scoped lang="scss">
.mb { margin-bottom: 16px; }
.card-title { display: flex; align-items: center; justify-content: space-between; font-size: 14px; }

.verdict {
  font-size: 14px; font-weight: 600; margin-bottom: 14px; color: var(--muted);
  &.good { color: var(--accent); }
}
.stat-row { display: flex; gap: 40px; flex-wrap: wrap; }
.stat {
  .stat-num { font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .stat-label { font-size: 12px; color: var(--muted); margin-top: 2px; }
}
.hint { margin-top: 14px; font-size: 12px; color: var(--muted); line-height: 1.7; }

.chart { height: 280px; }
:deep(.composite-row) { background: color-mix(in srgb, var(--accent) 8%, transparent) !important; }
.sub { display: block; font-size: 11px; color: var(--muted); font-weight: 400; }
.drill { cursor: pointer; &:hover { color: var(--accent); text-decoration: underline; } }
.acc-good { color: var(--accent); font-weight: 600; }
</style>
