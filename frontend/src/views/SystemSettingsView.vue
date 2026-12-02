<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '@/api/client'
import type { SettingsBundle, SettingsSection } from '@/api/types'

const bundle = ref<SettingsBundle | null>(null)
const saving = ref<SettingsSection | null>(null)
const tab = ref('llm')

// 本地编辑副本（加载与保存间互不干扰）
const llm = ref({ base_url: '', api_key: '', model: '', model_name: '', vision_model: '', timeout_seconds: 30, debate_enabled: true, fallback_enabled: true, sentiment_samples: 3, cache_ttl_minutes: 360 })
const strategy = ref({
  w_tech: 0.3, w_val: 0.3, w_sent: 0.25, w_risk: 0.15,
  buy: 0.25, sell: -0.25,
  max_pos: 0.3, max_dd: 0.15, cash: 0.1, sector_cap: 0.6, ex_drop: -0.08, ex_vol: 0.35,
  momentum_windows: '5, 20, 60', momentum_weights: '0.2, 0.3, 0.5', val_window: 750,
  ic_enabled: false, ic_min_samples: 30,
  whipsaw_days: 3, min_trade: 0.05, data_guard_lag: 4,
})
const debate = ref({ rounds: 2, consensus_early_stop: true })
const scheduler = ref({ enabled: false, run_at: '18:00', weekdays_only: true, backup_keep_days: 30, intraday_enabled: false, intraday_run_at: '14:35' })
const notifications = ref({ enabled: false, feishu_webhook: '', wecom_webhook: '', email_to: '' as string | string[], smtp_host: '', smtp_port: 465, smtp_user: '', email_from: '' })
const backtestCfg = ref({ buy_cost: 0.0015, sell_cost: 0.005, risk_free_rate: 0.02 })

function parseNumList(text: string): number[] {
  return String(text).split(/[,，\s]+/).filter(Boolean).map(Number).filter((n) => !Number.isNaN(n))
}

// 基金管理
const newFund = ref({ code: '', name: '', benchmark_index: '000300', valuation_index: '', sector: '' })
const fundSaving = ref(false)

function fill(b: SettingsBundle): void {
  Object.assign(llm.value, {
    base_url: b.llm.base_url, api_key: b.llm.api_key, model: b.llm.model,
    model_name: b.llm.model_name, vision_model: b.llm.vision_model,
    timeout_seconds: b.llm.timeout_seconds, debate_enabled: b.llm.debate_enabled,
    fallback_enabled: b.llm.fallback_enabled, sentiment_samples: b.llm.sentiment_samples ?? 3,
    cache_ttl_minutes: b.llm.cache_ttl_minutes ?? 360,
  })
  Object.assign(strategy.value, {
    w_tech: b.settings.weights.technical, w_val: b.settings.weights.valuation,
    w_sent: b.settings.weights.sentiment, w_risk: b.settings.weights.risk,
    buy: b.settings.thresholds.buy, sell: b.settings.thresholds.sell,
    max_pos: b.settings.risk.max_single_fund_position, max_dd: b.settings.risk.max_drawdown,
    cash: b.settings.risk.cash_buffer,
    sector_cap: b.settings.max_sector_concentration ?? 0.6,
    ex_drop: b.settings.extreme_drop_5d ?? -0.08,
    ex_vol: b.settings.extreme_vol_20d ?? 0.35,
    momentum_windows: b.settings.momentum_windows.join(', '),
    momentum_weights: b.settings.momentum_windows_weights.join(', '),
    val_window: b.settings.valuation_percentile_window,
    ic_enabled: b.settings.ic_weighting_enabled ?? false,
    ic_min_samples: b.settings.ic_min_samples ?? 30,
    whipsaw_days: b.settings.whipsaw_cooldown_days ?? 3,
    min_trade: b.settings.min_trade_change ?? 0.05,
    data_guard_lag: b.settings.data_guard_nav_lag ?? 4,
  })
  Object.assign(debate.value, b.debate)
  Object.assign(scheduler.value, b.scheduler)
  Object.assign(notifications.value, {
    ...b.notifications,
    email_to: b.notifications.email_to.join(', '),
  })
  Object.assign(backtestCfg.value, b.backtest)
}

async function load(): Promise<void> {
  bundle.value = await api.getSettings()
  fill(bundle.value)
}

async function save(section: SettingsSection, patch: Record<string, unknown>): Promise<void> {
  saving.value = section
  try {
    await api.updateSettings(section, patch)
    ElMessage.success('已保存并立即生效')
    await load()
  } catch {
    /* 拦截器已提示（含 pydantic 校验错误） */
  } finally {
    saving.value = null
  }
}

const saveLLM = (): Promise<void> => save('llm', { ...llm.value })
function strategyPatch(): Record<string, unknown> | null {
  const windows = parseNumList(strategy.value.momentum_windows)
  const weights = parseNumList(strategy.value.momentum_weights)
  if (!windows.length || windows.length !== weights.length) {
    ElMessage.warning('动量窗口与窗口权重数量不一致（如 5, 20, 60 对应 0.2, 0.3, 0.5）')
    return null
  }
  return {
    weights: { technical: strategy.value.w_tech, valuation: strategy.value.w_val, sentiment: strategy.value.w_sent, risk: strategy.value.w_risk },
    thresholds: { buy: strategy.value.buy, sell: strategy.value.sell },
    risk: { max_single_fund_position: strategy.value.max_pos, max_drawdown: strategy.value.max_dd, cash_buffer: strategy.value.cash },
    max_sector_concentration: strategy.value.sector_cap,
    extreme_drop_5d: strategy.value.ex_drop,
    extreme_vol_20d: strategy.value.ex_vol,
    momentum_windows: windows.map((n) => Math.round(n)),
    momentum_windows_weights: weights,
    valuation_percentile_window: Math.round(strategy.value.val_window),
    ic_weighting_enabled: strategy.value.ic_enabled,
    ic_min_samples: Math.round(strategy.value.ic_min_samples),
    whipsaw_cooldown_days: Math.round(strategy.value.whipsaw_days),
    min_trade_change: strategy.value.min_trade,
    data_guard_nav_lag: Math.round(strategy.value.data_guard_lag),
  }
}
const saveStrategy = (): Promise<void> => {
  const patch = strategyPatch()
  return patch ? save('settings', patch) : Promise.resolve()
}
const saveDebate = (): Promise<void> => save('debate', { ...debate.value })
const saveScheduler = (): Promise<void> => save('scheduler', { ...scheduler.value })
const saveNotify = (): Promise<void> => save('notifications', {
  ...notifications.value,
  email_to: String(notifications.value.email_to).split(/[,，\s]+/).filter(Boolean),
})
const saveBacktest = (): Promise<void> => save('backtest', { ...backtestCfg.value })

async function resetSection(section: SettingsSection, label: string): Promise<void> {
  await ElMessageBox.confirm(`确定将「${label}」恢复为内置默认值？（删除数据库中的覆盖项）`, '恢复默认', { type: 'warning' })
  await api.resetSettings(section)
  ElMessage.success('已恢复内置默认值')
  await load()
}

async function addFund(): Promise<void> {
  if (!/^\d{6}$/.test(newFund.value.code)) { ElMessage.warning('基金代码须为 6 位数字'); return }
  if (!newFund.value.name.trim()) { ElMessage.warning('请填写基金名称'); return }
  fundSaving.value = true
  try {
    await api.addFund({ ...newFund.value })
    ElMessage.success(`基金 ${newFund.value.code} 已添加`)
    newFund.value.code = ''; newFund.value.name = ''; newFund.value.sector = ''
    await load()
  } finally {
    fundSaving.value = false
  }
}

async function removeFund(code: string): Promise<void> {
  await ElMessageBox.confirm(`确定从自选中删除基金 ${code}？历史数据保留。`, '删除基金', { type: 'warning' })
  await api.deleteFund(code)
  ElMessage.success('已删除')
  await load()
}

async function saveFundField(row: { code: string; name: string; benchmark_index: string; sector?: string; valuation_index?: string; est_strategy?: string }): Promise<void> {
  await api.addFund({ code: row.code, name: row.name, benchmark_index: row.benchmark_index,
                      sector: row.sector ?? '', valuation_index: row.valuation_index ?? '' })
  ElMessage.success(`已更新 ${row.code} 的基金配置`)
  await load()
}

onMounted(load)
</script>

<template>
  <div v-if="bundle" class="settings">
    <el-alert v-if="bundle.overridden.length" type="info" :closable="false" show-icon class="hint"
              :title="'以下配置段使用数据库覆盖（存于 app_settings，改动即时生效）；删除覆盖可恢复内置默认'"
    />
    <el-tabs v-model="tab" class="settings-tabs">
    <el-tab-pane label="LLM 配置" name="llm">
<el-card shadow="never">
      <template #header>
        <div class="card-title">LLM 配置
          <el-tag size="small" :type="bundle.llm.api_key ? 'success' : 'danger'" effect="plain">
            {{ bundle.llm.api_key ? '已配置' : '未配置密钥' }}
          </el-tag>
          <el-button size="small" text type="info" style="margin-left: auto"
                     @click="resetSection('llm', 'LLM 配置')">恢复默认</el-button>
        </div>
      </template>
      <div class="grid3">
        <div class="field"><label>接口地址（到 /v1）</label>
          <el-input v-model="llm.base_url" placeholder="https://api.openai.com/v1" /></div>
        <div class="field"><label>模型 ID</label>
          <el-input v-model="llm.model" placeholder="如 modelCFy30u" /></div>
        <div class="field"><label>模型显示名</label>
          <el-input v-model="llm.model_name" placeholder="如 DeepSeek-v4-Flash-0731" /></div>
        <div class="field"><label>API Key（留空 = 保持不变）</label>
          <el-input v-model="llm.api_key" type="password" show-password /></div>
        <div class="field"><label>视觉模型 ID（截图导入 OCR）</label>
          <el-input v-model="llm.vision_model" placeholder="留空 = 禁用图片导入" /></div>
        <div class="field"><label>超时（秒）</label>
          <el-input-number v-model="llm.timeout_seconds" :min="5" :max="300" style="width: 100%" /></div>
        <div class="field"><label>消息面采样次数（self-consistency）</label>
          <el-input-number v-model="llm.sentiment_samples" :min="1" :max="5" style="width: 100%" /></div>
        <div class="field"><label>语义缓存 TTL（分钟，0 = 关闭）</label>
          <el-input-number v-model="llm.cache_ttl_minutes" :min="0" :max="10080" :step="60" style="width: 100%" /></div>
      </div>
      <div class="row-actions">
        <el-switch v-model="llm.debate_enabled" active-text="Bull/Bear 辩论层" />
        <el-switch v-model="llm.fallback_enabled" active-text="LLM 失败回退量化基线（fail-closed）" />
        <el-button type="primary" :loading="saving === 'llm'" @click="saveLLM">保存 LLM 配置</el-button>
      </div>
    </el-card>
    </el-tab-pane>
    <el-tab-pane label="策略与风控" name="strategy">
<el-card shadow="never">
      <template #header>
        <div class="card-title">策略参数与风控红线
          <el-button size="small" text type="info" style="margin-left: auto"
                     @click="resetSection('settings', '策略参数')">恢复默认</el-button>
        </div>
      </template>
      <div class="grid4">
        <div class="field"><label>技术面权重 {{ strategy.w_tech.toFixed(2) }}</label>
          <el-slider v-model="strategy.w_tech" :min="0" :max="1" :step="0.05" /></div>
        <div class="field"><label>估值面权重 {{ strategy.w_val.toFixed(2) }}</label>
          <el-slider v-model="strategy.w_val" :min="0" :max="1" :step="0.05" /></div>
        <div class="field"><label>消息面权重 {{ strategy.w_sent.toFixed(2) }}</label>
          <el-slider v-model="strategy.w_sent" :min="0" :max="1" :step="0.05" /></div>
        <div class="field"><label>风险面权重 {{ strategy.w_risk.toFixed(2) }}</label>
          <el-slider v-model="strategy.w_risk" :min="0" :max="1" :step="0.05" /></div>
        <div class="field"><label>买入阈值</label>
          <el-input-number v-model="strategy.buy" :min="-1" :max="1" :step="0.05" style="width: 100%" /></div>
        <div class="field"><label>卖出阈值</label>
          <el-input-number v-model="strategy.sell" :min="-1" :max="1" :step="0.05" style="width: 100%" /></div>
        <div class="field"><label>单基仓位上限（风控）</label>
          <el-input-number v-model="strategy.max_pos" :min="0.01" :max="1" :step="0.05" style="width: 100%" /></div>
        <div class="field"><label>组合最大回撤（风控）</label>
          <el-input-number v-model="strategy.max_dd" :min="0.01" :max="0.9" :step="0.01" style="width: 100%" /></div>
        <div class="field"><label>现金缓冲（风控）</label>
          <el-input-number v-model="strategy.cash" :min="0" :max="0.5" :step="0.05" style="width: 100%" /></div>
        <div class="field"><label>极端行情·急跌阈值（指数 5 日跌幅）
          <el-tooltip placement="top" content="保守模式触发器：基准指数 5 日收盘跌幅达到此值（如 -0.08 = -8%）时，当日所有 BUY 压制为 HOLD 并维持现仓位——危机不接飞刀；SELL 不受限。0 关闭该触发器。">
            <el-tag size="small" type="info" effect="plain" style="margin-left: 4px">?</el-tag>
          </el-tooltip></label>
          <el-input-number v-model="strategy.ex_drop" :min="-0.5" :max="0" :step="0.01" style="width: 100%" /></div>
        <div class="field"><label>极端行情·高波动阈值（指数 20 日年化波动）
          <el-tooltip placement="top" content="保守模式触发器：基准指数 20 日年化波动达到此值（如 0.35 = 35%）时当日禁止加仓。0 关闭该触发器。">
            <el-tag size="small" type="info" effect="plain" style="margin-left: 4px">?</el-tag>
          </el-tooltip></label>
          <el-input-number v-model="strategy.ex_vol" :min="0" :max="2" :step="0.05" style="width: 100%" /></div>
        <div class="field"><label>行业集中度上限（同板块合计仓位）
          <el-tooltip placement="top" content="多只基金重仓同一板块（如均重仓白酒）时的组合层约束：同板块基金现仓合计 + 本次建议超上限时 BUY 拦截。按基金表的「关联板块」标签分组，标签为空的基金不参与。0 = 关闭。">
            <el-tag size="small" type="info" effect="plain" style="margin-left: 4px">?</el-tag>
          </el-tooltip></label>
          <el-input-number v-model="strategy.sector_cap" :min="0" :max="1" :step="0.05" style="width: 100%" /></div>
        <div class="field"><label>动量窗口（交易日，逗号分隔）</label>
          <el-input v-model="strategy.momentum_windows" placeholder="5, 20, 60" /></div>
        <div class="field"><label>动量窗口权重（与窗口一一对应）</label>
          <el-input v-model="strategy.momentum_weights" placeholder="0.2, 0.3, 0.5" /></div>
        <div class="field"><label>估值分位回看窗口（交易日）</label>
          <el-input-number v-model="strategy.val_window" :min="60" :max="2500" :step="30" style="width: 100%" /></div>
        <div class="field"><label>IC 自适应调权
          <el-tooltip placement="top" content="用因子 IC 检验修正 Agent 权重：方向相反降权 ×0.5、显著反向( |t|≥2 )反向使用 ×0.7、显著有效 ×1.2。检验结果见「策略回测」页因子检验卡片。">
            <el-tag size="small" type="info" effect="plain" style="margin-left: 4px">?</el-tag>
          </el-tooltip></label>
          <el-switch v-model="strategy.ic_enabled" /></div>
        <div class="field"><label>IC 检验最小样本数（不足则不调整）</label>
          <el-input-number v-model="strategy.ic_min_samples" :min="10" :max="500" :step="10" :disabled="!strategy.ic_enabled" style="width: 100%" /></div>
        <div class="field"><label>反向信号冷却期（交易日）
          <el-tooltip placement="top" content="跨日翻烙饼防护：距上次反向信号 N 个交易日内，新的反向信号压制为 HOLD 并维持原仓位，避免阈值附近来回穿越被申赎费磨损。0 = 关闭。">
            <el-tag size="small" type="info" effect="plain" style="margin-left: 4px">?</el-tag>
          </el-tooltip></label>
          <el-input-number v-model="strategy.whipsaw_days" :min="0" :max="30" :step="1" style="width: 100%" /></div>
        <div class="field"><label>最小调仓幅度（仓位比例）
          <el-tooltip placement="top" content="费率盈亏平衡防护：目标仓位相对当前仓位的变动低于此值时压制为 HOLD 并维持现仓位——场外基金申赎费率高（申购约 0.15%、赎回 0.5% 起），小额调仓的收益盖不住费率。基准优先用实际持仓，其次上次信号仓位。0 = 关闭。">
            <el-tag size="small" type="info" effect="plain" style="margin-left: 4px">?</el-tag>
          </el-tooltip></label>
          <el-input-number v-model="strategy.min_trade" :min="0" :max="0.5" :step="0.01" :precision="2" style="width: 100%" /></div>
        <div class="field"><label>数据守门·净值滞后容忍（交易日）
          <el-tooltip placement="top" content="数据质量守门：最新净值滞后超过 N 个交易日（按交易日计，长假期不误报）或样本不足 30 条时，压制为「数据不足 HOLD」并维持现仓位——数据源中断时宁可不出信号。持仓报告过期仅提示不压制。0 = 关闭压制。">
            <el-tag size="small" type="info" effect="plain" style="margin-left: 4px">?</el-tag>
          </el-tooltip></label>
          <el-input-number v-model="strategy.data_guard_lag" :min="0" :max="30" :step="1" style="width: 100%" /></div>
      </div>
      <div class="row-actions">
        <span class="text-muted" style="font-size: 12px">
          权重之和 = {{ (strategy.w_tech + strategy.w_val + strategy.w_sent + strategy.w_risk).toFixed(2) }}（必须为 1.00）
        </span>
        <el-button type="primary" :loading="saving === 'settings'" @click="saveStrategy">保存策略参数</el-button>
      </div>
    </el-card>
    </el-tab-pane>
    <el-tab-pane label="辩论·调度·告警" name="schedule">
<el-card shadow="never">
      <template #header><div class="card-title">辩论 / 调度 / 告警 / 回测成本</div></template>
      <div class="grid3">
        <div class="field"><label>辩论轮数（每轮 2 次 LLM 调用）</label>
          <el-input-number v-model="debate.rounds" :min="1" :max="4" style="width: 100%" /></div>
        <div class="field"><label>每日运行时间</label>
          <el-time-select v-model="scheduler.run_at" start="00:00" step="00:30" end="23:30" style="width: 100%" /></div>
        <div class="field"><label>数据库备份保留天数（0=关闭，每日运行后归档）</label>
          <el-input-number v-model="scheduler.backup_keep_days" :min="0" :max="365" style="width: 100%" /></div>
        <div class="field"><label>SMTP 端口</label>
          <el-input-number v-model="notifications.smtp_port" :min="1" :max="65535" style="width: 100%" /></div>
        <div class="field"><label>飞书 Webhook</label>
          <el-input v-model="notifications.feishu_webhook" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..." /></div>
        <div class="field"><label>企业微信 Webhook</label>
          <el-input v-model="notifications.wecom_webhook" placeholder="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..." /></div>
        <div class="field"><label>SMTP 主机</label>
          <el-input v-model="notifications.smtp_host" placeholder="smtp.qq.com" /></div>
        <div class="field"><label>SMTP 用户 / 发件人</label>
          <el-input v-model="notifications.smtp_user" /></div>
        <div class="field"><label>收件邮箱（逗号分隔）</label>
          <el-input v-model="notifications.email_to" placeholder="a@x.com, b@y.com" /></div>
        <div class="field"><label>回测申购/赎回费率</label>
          <div style="display: flex; gap: 8px">
            <el-input-number v-model="backtestCfg.buy_cost" :min="0" :max="0.05" :step="0.0005" style="flex: 1" />
            <el-input-number v-model="backtestCfg.sell_cost" :min="0" :max="0.05" :step="0.0005" style="flex: 1" />
          </div>
        </div>
        <div class="field"><label>无风险利率（夏普比率用）</label>
          <el-input-number v-model="backtestCfg.risk_free_rate" :min="0" :max="0.2" :step="0.005" style="width: 100%" /></div>
      </div>
      <div class="row-actions wrap">
        <el-switch v-model="debate.consensus_early_stop" active-text="辩论压倒性优势提前终局" />
        <el-switch v-model="scheduler.enabled" active-text="内置每日调度" />
        <el-switch v-model="scheduler.weekdays_only" active-text="仅交易日" />
        <el-switch v-model="scheduler.intraday_enabled" active-text="盘中决策（15:00 前推送）" />
        <el-time-select v-model="scheduler.intraday_run_at" start="09:35" step="00:05" end="14:55"
                        placeholder="盘中时间" style="width: 120px" />
        <el-switch v-model="notifications.enabled" active-text="告警推送" />
        <el-button :loading="saving === 'debate'" @click="saveDebate">存辩论</el-button>
        <el-button :loading="saving === 'scheduler'" @click="saveScheduler">存调度</el-button>
        <el-button :loading="saving === 'notifications'" @click="saveNotify">存告警</el-button>
        <el-button :loading="saving === 'backtest'" @click="saveBacktest">存回测</el-button>
      </div>
    </el-card>
    </el-tab-pane>
    <el-tab-pane label="自选基金" name="funds">
<el-card shadow="never">
      <template #header><div class="card-title">自选基金（存数据库，页面增删改即时生效）</div></template>
      <el-table :data="bundle?.funds" size="small" max-height="300">
        <el-table-column prop="code" label="代码" width="100" />
        <el-table-column prop="name" label="名称" min-width="150" show-overflow-tooltip />
        <el-table-column prop="benchmark_index" label="基准指数" width="100" />
        <el-table-column label="估值指数" width="120">
          <template #default="{ row }">
            <el-input v-model="row.valuation_index" size="small" placeholder="默认=基准"
                      @change="saveFundField(row)" />
          </template>
        </el-table-column>
        <el-table-column label="关联板块" width="120">
          <template #default="{ row }">
            <el-input v-model="row.sector" size="small" placeholder="如：消费/白酒"
                      @change="saveFundField(row)" />
          </template>
        </el-table-column>
        <el-table-column label="估算策略" width="130">
          <template #default="{ row }">
            <el-select v-model="row.est_strategy" size="small" @change="saveFundField(row)">
              <el-option value="auto" label="自动（按类型）" />
              <el-option value="holdings" label="前十大加权" />
              <el-option value="benchmark" label="基准全暴露" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="80" align="right">
          <template #default="{ row }">
            <el-button size="small" type="danger" text @click="removeFund(row.code)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div class="add-fund">
        <el-input v-model="newFund.code" placeholder="6 位代码" style="width: 110px" />
        <el-input v-model="newFund.name" placeholder="基金名称" style="width: 170px" />
        <el-input v-model="newFund.benchmark_index" placeholder="基准指数(默认000300)" style="width: 160px" />
        <el-input v-model="newFund.valuation_index" placeholder="估值指数(可选)" style="width: 130px" />
        <el-input v-model="newFund.sector" placeholder="关联板块(可选)" style="width: 120px" />
        <el-button type="primary" :loading="fundSaving" @click="addFund">添加基金</el-button>
      </div>
      <div class="text-muted" style="font-size: 12px; margin-top: 8px">
        穿透基准指数：估值面 Agent 用它做持仓穿透估值（推荐 000300 沪深300 / 000905 中证500 / 399997 中证白酒）。
        新增基金后下一次运行流水线会自动采集其净值、持仓与新闻。
        估算策略：净值估算/盘中决策的口径——自动按类型（指数基金用基准全暴露，主动基金用前十大加权）。
      </div>
    </el-card>
    </el-tab-pane>
    </el-tabs>
  </div>
</template>
<style scoped lang="scss">
/* 排版：宽松两列栅格 + 分组呼吸感（替代丢失的旧样式，间距全面放宽） */
.settings { display: flex; flex-direction: column; gap: 20px; }
.hint { border-radius: 10px; }

.settings-tabs :deep(.el-tabs__item) { font-size: 14px; height: 42px; }
.settings-tabs :deep(.el-tabs__nav-wrap::after) { height: 1px; }

.grid3 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px 28px; }
.grid4 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px 28px; }
.field { display: flex; flex-direction: column; gap: 7px; min-width: 0;
  label { font-size: 12px; color: var(--muted); display: flex; align-items: center;
          line-height: 1.5; } }
.row-actions { display: flex; align-items: center; gap: 14px; margin-top: 20px;
  padding-top: 16px; border-top: 1px solid var(--border); flex-wrap: wrap;
  .el-button--primary { margin-left: auto; } }
.add-fund { display: flex; gap: 10px; margin-top: 16px; padding-top: 16px;
  border-top: 1px dashed var(--border); align-items: center; flex-wrap: wrap; }

@media (min-width: 1500px) { .grid3, .grid4 { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 900px) { .grid3, .grid4 { grid-template-columns: 1fr; } }
</style>
