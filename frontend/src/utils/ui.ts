/**
 * 全局 UI 语义规范（单一事实来源）。
 *
 * 规范约定（详见 styles/main.scss 顶部注释）：
 * - 动作标签（买/卖/观望/跳过）：el-tag effect="dark" size="small"，
 *   type 由 actionTag() 给出（买=danger 红 / 卖=success 绿 / 观望=warning 黄 / 跳过=info 灰）
 * - 状态标签（已确认/待确认/正常/未就绪）：effect="plain"
 * - 图表买卖点：箭头=正式信号，菱形=人工交易，颜色同动作语义
 */

export type TradeAction = 'BUY' | 'SELL' | 'HOLD' | 'SKIP'

export interface ActionUI {
  label: string
  tagType: 'danger' | 'success' | 'warning' | 'info'
  /** 图表/紧凑位的单字标注 */
  mark: string
}

const ACTION_UI: Record<TradeAction, ActionUI> = {
  BUY: { label: '买入', tagType: 'danger', mark: '买' },
  SELL: { label: '卖出', tagType: 'success', mark: '卖' },
  HOLD: { label: '观望', tagType: 'warning', mark: '观' },
  SKIP: { label: '跳过', tagType: 'info', mark: '跳' },
}

/** 任意动作串 → 统一 UI 三元组（未知动作灰底原样展示） */
export function actionTag(action: string): ActionUI {
  return ACTION_UI[action as TradeAction] ?? { label: action, tagType: 'info', mark: action }
}

/** 执行状态 → 状态标签 */
export const EXEC_STATUS_UI: Record<string, { label: string; tagType: 'success' | 'info' }> = {
  confirmed: { label: '已确认', tagType: 'success' },
  pending: { label: '待确认', tagType: 'info' },
}
