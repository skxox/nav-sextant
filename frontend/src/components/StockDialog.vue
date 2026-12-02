<script setup lang="ts">
import { ref, watch } from 'vue'
import { api } from '@/api/client'
import { useChart } from '@/composables/useChart'
import { ACCENT, axisLabelStyle, axisLineStyle, splitLineStyle } from '@/utils/chartTheme'
import type { EChartsOption } from 'echarts'

const visible = defineModel<boolean>({ required: true })
const props = defineProps<{ code: string; fallbackName?: string }>()

interface StockDetail {
  code: string
  name: string
  price: number
  change_pct: number | null
  rows: { trade_date: string; close: number }[]
}
const detail = ref<StockDetail | null>(null)
const loading = ref(false)
const error = ref('')

const option = ref<EChartsOption | null>(null)
useChart(option)  // 内部持有模板 ref="el"

async function load(): Promise<void> {
  detail.value = null
  error.value = ''
  loading.value = true
  try {
    detail.value = await api.stockDetail(props.code, 180)
    const rows = detail.value.rows
    option.value = {
      animation: false,
      grid: { left: 64, right: 16, top: 16, bottom: 40 },
      tooltip: {
        trigger: 'axis',
        formatter: (params: unknown) => {
          const arr = params as { axisValue: string; value: number }[]
          return `${arr[0]?.axisValue}<br/>收盘 <b>${Number(arr[0]?.value).toFixed(2)}</b>`
        },
      },
      xAxis: { type: 'category', data: rows.map((r) => r.trade_date), boundaryGap: false,
               axisLine: axisLineStyle, axisLabel: axisLabelStyle, axisTick: { show: false } },
      yAxis: { type: 'value', scale: true, axisLabel: axisLabelStyle,
               splitLine: splitLineStyle, axisLine: { show: false }, axisTick: { show: false } },
      series: [{
        name: '收盘', type: 'line', data: rows.map((r) => r.close), showSymbol: false,
        lineStyle: { color: ACCENT, width: 1.6 },
        areaStyle: { color: { type: 'linear', x: 0, y: 0, x2: 0, y2: 1,
          colorStops: [{ offset: 0, color: 'rgba(77,124,254,.28)' }, { offset: 1, color: 'rgba(77,124,254,0)' }] } },
      }],
    }
  } catch (e) {
    error.value = String((e as { response?: { data?: { detail?: string } } }).response?.data?.detail ?? '行情获取失败')
  } finally {
    loading.value = false
  }
}

watch([visible, () => props.code], ([v]) => { if (v) void load() })
</script>

<template>
  <el-dialog v-model="visible" :title="`${detail?.name ?? fallbackName ?? code}（${code}）`" width="760px">
    <div v-loading="loading" class="stock-body">
      <template v-if="detail">
        <div class="stock-stats">
          <span class="price" :class="(detail.change_pct ?? 0) >= 0 ? 'text-pos' : 'text-neg'">
            {{ detail.price.toFixed(2) }}
          </span>
          <span v-if="detail.change_pct !== null" :class="detail.change_pct >= 0 ? 'text-pos' : 'text-neg'">
            {{ detail.change_pct >= 0 ? '+' : '' }}{{ detail.change_pct.toFixed(2) }}%（最新交易日）
          </span>
        </div>
        <div ref="el" class="stock-chart" />
        <div class="stock-hint text-muted">
          数据来源：东方财富日线（前复权）；该股为持仓基金季报披露的重仓股，非实时行情
        </div>
      </template>
      <el-alert v-else-if="error" :title="error" type="warning" :closable="false" show-icon />
    </div>
  </el-dialog>
</template>

<style scoped>
.stock-stats { display: flex; align-items: baseline; gap: 14px; margin-bottom: 10px; }
.price { font-size: 24px; font-weight: 700; font-variant-numeric: tabular-nums; }
.stock-chart { width: 100%; height: 300px; }
.stock-hint { font-size: 11px; margin-top: 8px; }
</style>
