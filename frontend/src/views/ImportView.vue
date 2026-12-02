<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Document, UploadFilled } from '@element-plus/icons-vue'
import { api } from '@/api/client'
import { usePanelStore } from '@/stores/panel'
import { actionTag } from '@/utils/ui'
import type { ImportResult } from '@/api/types'

const store = usePanelStore()
const textInput = ref('')
const importing = ref(false)
const fileImporting = ref(false)
const result = ref<ImportResult | null>(null)

async function onStatementFile(file: File): Promise<void> {
  fileImporting.value = true
  try {
    result.value = await api.importStatement(file)
    const r = result.value
    ElMessage.success(`对账单导入：交易 ${r.imported.length} 条、分红 ${r.dividends ?? 0} 条、重复去重 ${r.duplicates ?? 0} 条`)
    store.loadAll()
  } catch {
    /* 拦截器已提示 */
  } finally {
    fileImporting.value = false
  }
}

function beforeStatementUpload(file: File): boolean {
  void onStatementFile(file)
  return false
}

const placeholder = `自动识别两种行——持仓 或 交易记录：

110022 0.35 1200 2.85
161725 35%
110022 2026-05-10 买入 10000 15
110022 2026-06-01 卖出 5000

# 井号开头为注释；交易行格式：代码 日期 买入|卖出|申购|赎回 金额 [手续费]
# 交易记录写入决策日志，并自动标注在净值图买卖点上`

function previewRows(): string {
  return textInput.value.split('\n').filter((l) => l.trim() && !l.trim().startsWith('#')).length.toString()
}

async function importText(): Promise<void> {
  importing.value = true
  try {
    result.value = await api.importText(textInput.value)
    const isTrade = result.value.type === 'trades'
    ElMessage.success(`成功导入 ${result.value.imported.length} 条${isTrade ? '交易记录' : '持仓'}`)
    if (isTrade) store.loadAll()
  } finally {
    importing.value = false
  }
}

async function onFileChange(file: File): Promise<void> {
  importing.value = true
  try {
    result.value = await api.importImage(file)
    const isTrade = result.value.type === 'trades'
    ElMessage.success(`截图识别成功，导入 ${result.value.imported.length} 条${isTrade ? '交易记录' : '持仓'}`)
    if (isTrade) store.loadAll()
  } catch {
    /* 拦截器已提示（未配置 vision_model 等） */
  } finally {
    importing.value = false
  }
}

function beforeUpload(file: File): boolean {
  void onFileChange(file)
  return false // 阻止 el-upload 自动上传，走自定义逻辑
}
</script>

<template>
  <div class="import-page">
    <el-card shadow="never">
      <template #header>
        <div class="card-title">对账单文件导入（CSV / Excel，精度最高）</div>
      </template>
      <el-upload drag accept=".csv,.xlsx,.xls" :show-file-list="false"
                 :before-upload="beforeStatementUpload" :auto-upload="false" class="drop">
        <div v-loading="fileImporting" class="drop-inner">
          <el-icon :size="36" color="var(--accent)"><Document /></el-icon>
          <div class="drop-title">拖入券商 / 基金平台导出的交割单、交易记录文件（CSV / Excel）</div>
          <div class="drop-sub text-muted">
            列自动映射（日期/业务/金额/手续费/代码/名称），交易进决策日志、现金分红进分红表、重复自动去重
          </div>
        </div>
      </el-upload>
    </el-card>

    <el-card shadow="never">
      <template #header>
        <div class="card-title">截图导入（自动识别：持仓页 / 交易记录页）</div>
      </template>
      <el-upload drag accept="image/png,image/jpeg,image/webp" :show-file-list="false"
                 :before-upload="beforeUpload" :auto-upload="false" class="drop">
        <div v-loading="importing" class="drop-inner">
          <el-icon :size="40" color="var(--accent)"><UploadFilled /></el-icon>
          <div class="drop-title">拖拽券商 / 基金 App 的持仓或交易记录截图到此处，或点击选择图片</div>
          <div class="drop-sub text-muted">
            视觉模型自动区分页面类型：持仓写入「持仓对账」，交易记录写入「决策日志」并标注在净值图买卖点上（同一笔重复导入自动去重）
          </div>
        </div>
      </el-upload>
    </el-card>

    <el-card shadow="never">
      <template #header>
        <div class="card-title">文本导入（粘贴/编辑）</div>
      </template>
      <el-input v-model="textInput" type="textarea" :rows="8" :placeholder="placeholder" class="ta" />
      <div class="ta-actions">
        <span class="text-muted">共 {{ previewRows() }} 条待导入</span>
        <el-button type="primary" :loading="importing" :disabled="!previewRows() || previewRows() === '0'"
                   @click="importText">解析并导入</el-button>
      </div>
    </el-card>

    <el-card v-if="result" shadow="never">
      <template #header>
        <div class="card-title">
          导入结果
          <el-tag type="success" size="small" effect="dark">{{ result.imported.length }} 条成功</el-tag>
          <el-tag v-if="result.skipped.length" type="warning" size="small" effect="plain">
            {{ result.skipped.length }} 条跳过
          </el-tag>
          <el-tag v-if="result.dividends" type="success" size="small" effect="plain">
            {{ result.dividends }} 条分红登记
          </el-tag>
          <el-tag v-if="result.duplicates" type="info" size="small" effect="plain">
            {{ result.duplicates }} 条重复（已存在，自动去重）
          </el-tag>
        </div>
      </template>

      <!-- 交易记录结果 -->
      <template v-if="result.type === 'trades'">
        <el-table :data="result.imported" size="small">
          <el-table-column prop="fund_code" label="基金代码" width="110" />
          <el-table-column prop="exec_date" label="成交日" width="110" />
          <el-table-column label="方向" width="80">
            <template #default="{ row }">
              <el-tag :type="actionTag(row.action).tagType" effect="dark" size="small">
                {{ actionTag(row.action).label }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="金额" width="120" align="right">
            <template #default="{ row }">¥{{ Number(row.amount).toLocaleString() }}</template>
          </el-table-column>
          <el-table-column label="手续费" width="90" align="right">
            <template #default="{ row }">{{ row.fee ? `¥${row.fee}` : '—' }}</template>
          </el-table-column>
          <el-table-column label="成交净值" width="100" align="right">
            <template #default="{ row }">{{ row.nav ?? '待确认' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag :type="row.status === 'confirmed' ? 'success' : 'info'" size="small" effect="plain">
                {{ row.status === 'confirmed' ? '已确认' : '待净值' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="校验">
            <template #default="{ row }">
              <el-tag v-if="!store.funds.some((f) => f.code === row.fund_code)" type="warning" size="small" effect="plain">
                不在自选列表，净值回查可能失败
              </el-tag>
              <el-tag v-else type="success" size="small" effect="plain">已匹配自选</el-tag>
            </template>
          </el-table-column>
        </el-table>
        <div class="text-muted" style="font-size: 12px; margin-top: 8px">
          已写入「决策日志」（历史页可管理）并标注在净值图买卖点；份额按扣费口径推算，参与账户核算与滑点统计。
        </div>
      </template>

      <!-- 持仓结果 -->
      <template v-else>
        <el-table :data="result.imported" size="small">
          <el-table-column prop="fund_code" label="基金代码" width="110" />
          <el-table-column label="仓位" width="100" align="right">
            <template #default="{ row }">{{ (row.position * 100).toFixed(1) }}%</template>
          </el-table-column>
          <el-table-column prop="shares" label="份额" width="120" align="right" />
          <el-table-column prop="cost" label="成本单价" width="120" align="right" />
          <el-table-column label="校验">
            <template #default="{ row }">
              <el-tag v-if="!store.funds.some((f) => f.code === row.fund_code)" type="warning" size="small" effect="plain">
                不在自选列表，估值与信号不会覆盖
              </el-tag>
              <el-tag v-else type="success" size="small" effect="plain">已匹配自选</el-tag>
            </template>
          </el-table-column>
        </el-table>
      </template>

      <div v-if="result.skipped.length" class="skipped">
        <div class="text-muted" style="margin-bottom: 6px">跳过的内容：</div>
        <code v-for="(s, i) in result.skipped" :key="i" class="skip-line">{{ s }}</code>
      </div>
    </el-card>
  </div>
</template>

<style scoped lang="scss">
.import-page { display: flex; flex-direction: column; gap: 16px; }
.drop-inner { padding: 28px 0 24px; display: flex; flex-direction: column; align-items: center; gap: 8px; }
.drop-title { font-size: 14px; font-weight: 600; }
.drop-sub { font-size: 12px; code { color: var(--accent); } }
.ta-actions { display: flex; align-items: center; justify-content: space-between; margin-top: 12px; }
.skipped { margin-top: 12px; }
.skip-line { display: block; font-size: 12px; color: var(--muted); padding: 2px 0; }
</style>
