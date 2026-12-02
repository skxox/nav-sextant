<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import {
  DataLine, DataAnalysis, Coin, TrendCharts, Clock, Document,
  Upload, Setting, Fold, Expand, VideoPlay, Compass, Aim,
} from '@element-plus/icons-vue'
import { usePanelStore } from '@/stores/panel'

const route = useRoute()
const store = usePanelStore()
onMounted(() => { if (!store.meta) void store.loadMetaSafe() })

const collapsed = ref(false)

// 中后台分组导航：group → 菜单项
const groups: { title: string; items: { path: string; label: string; icon: unknown }[] }[] = [
  {
    title: '概览',
    items: [{ path: '/', label: '仪表盘', icon: Compass }],
  },
  {
    title: '每日决策',
    items: [
      { path: '/signals', label: '每日信号', icon: DataAnalysis },
      { path: '/history', label: '信号历史', icon: Clock },
    ],
  },
  {
    title: '资产管理',
    items: [
      { path: '/holdings', label: '持仓管理', icon: Coin },
      { path: '/import', label: '数据导入', icon: Upload },
    ],
  },
  {
    title: '分析与验证',
    items: [
      { path: '/review', label: '信号复盘', icon: Aim },
      { path: '/backtest', label: '策略回测', icon: TrendCharts },
      { path: '/logs', label: 'Agent 日志', icon: Document },
    ],
  },
  {
    title: '系统',
    items: [{ path: '/settings', label: '系统设置', icon: Setting }],
  },
]

const currentPage = computed(() => {
  for (const g of groups) {
    const hit = g.items.find((i) => i.path === route.path)
    if (hit) return { group: g.title, label: hit.label }
  }
  return { group: '', label: '' }
})

async function onRun(): Promise<void> {
  const r = await store.runPipeline()
  const { ElMessage } = await import('element-plus')
  if (r.failed > 0) ElMessage.warning(`分析完成：${r.ok} 只成功，${r.failed} 只失败`)
  else ElMessage.success(`分析完成：${r.ok} 只基金`)
}
</script>

<template>
  <el-container class="shell">
    <!-- 侧边导航（分组菜单） -->
    <el-aside width="216px" class="sidebar" :class="{ collapsed }">
      <div class="brand">
        <el-icon :size="24" color="var(--accent)"><DataLine /></el-icon>
        <div v-if="!collapsed" class="brand-text">
          <div class="brand-name">nav-sextant</div>
          <div class="brand-sub">基金六分仪</div>
        </div>
      </div>

      <el-menu :default-active="route.path" :collapse="collapsed" router class="menu"
               background-color="transparent" text-color="rgba(255,255,255,.62)"
               active-text-color="var(--accent)" unique-opened>
        <el-menu-item-group v-for="g in groups" :key="g.title" :title="collapsed ? '' : g.title">
          <el-menu-item v-for="item in g.items" :key="item.path" :index="item.path" :route="item.path">
            <el-icon :size="17"><component :is="item.icon" /></el-icon>
            <template #title>{{ item.label }}</template>
          </el-menu-item>
        </el-menu-item-group>
      </el-menu>

      <div class="sidebar-foot">
        <div v-if="!collapsed" class="ver">v{{ store.meta?.version ?? '0.2.0' }}</div>
      </div>
    </el-aside>

    <el-container class="shell-main">
      <!-- 顶栏：折叠开关 + 面包屑 + 全局操作 -->
      <el-header class="topbar" height="52px">
        <button class="collapse-btn" @click="collapsed = !collapsed">
          <el-icon :size="16"><component :is="collapsed ? Expand : Fold" /></el-icon>
        </button>
        <el-breadcrumb separator="/" class="crumb">
          <el-breadcrumb-item v-if="currentPage.group">{{ currentPage.group }}</el-breadcrumb-item>
          <el-breadcrumb-item>{{ currentPage.label }}</el-breadcrumb-item>
        </el-breadcrumb>
        <div class="topbar-right">
          <el-tag v-if="store.meta?.llm.configured" size="small" effect="dark" class="model-tag">
            {{ store.modelName }}
          </el-tag>
          <el-tag v-else size="small" type="warning" effect="dark">LLM 未配置</el-tag>
          <el-button type="primary" :icon="VideoPlay" :loading="store.pipelineRunning"
                     @click="onRun">
            {{ store.pipelineRunning ? '分析中…' : '运行流水线' }}
          </el-button>
        </div>
      </el-header>

      <el-main class="main-area">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<style scoped lang="scss">
.shell { min-height: 100vh; }

.sidebar {
  background: var(--sidebar);
  border-right: 1px solid var(--border);
  position: sticky;
  top: 0;
  height: 100vh;
  display: flex;
  flex-direction: column;
  transition: width .18s ease;
  &.collapsed { width: 64px !important; }

  :deep(.el-menu) {
    border-right: none;
    flex: 1;
    overflow-y: auto;
    padding: 8px;
    .el-menu-item {
      height: 42px;
      line-height: 42px;
      border-radius: 8px;
      margin-bottom: 2px;
      &.is-active {
        background: color-mix(in srgb, var(--accent) 16%, transparent);
        font-weight: 600;
      }
    }
    .el-menu-item-group__title {
      padding: 12px 12px 4px;
      font-size: 11px;
      color: var(--muted);
      letter-spacing: .5px;
    }
  }
  &.collapsed :deep(.el-menu-item-group__title) { padding: 8px 0 0; height: 6px; }
}

.brand {
  display: flex; align-items: center; gap: 10px;
  padding: 16px 16px 14px;
  border-bottom: 1px solid var(--border);
  .brand-name { font-size: 16px; font-weight: 700; letter-spacing: .3px; }
  .brand-sub { font-size: 11px; color: var(--muted); }
}

.sidebar-foot {
  padding: 10px 14px;
  border-top: 1px solid var(--border);
  .ver { font-size: 11px; color: var(--muted); }
}

.shell-main { min-width: 0; }

.topbar {
  display: flex; align-items: center; gap: 14px;
  padding: 0 20px;
  background: var(--sidebar);
  border-bottom: 1px solid var(--border);
  position: sticky; top: 0; z-index: 20;
  .collapse-btn {
    display: flex; align-items: center; justify-content: center;
    width: 30px; height: 30px; border-radius: 6px;
    background: none; border: none; color: var(--muted); cursor: pointer;
    &:hover { background: var(--panel-2); color: var(--text); }
  }
  .crumb { font-size: 13px; }
  .topbar-right { margin-left: auto; display: flex; align-items: center; gap: 12px; }
}

.main-area {
  padding: 18px 22px 32px;
  max-width: 1440px;
  width: 100%;
  margin: 0 auto;
}
</style>
