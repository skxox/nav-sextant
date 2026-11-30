// Element Plus 全局组件类型注册（vue-tsc / Volar 3.x 必需）：
// 未注册时 el-* 组件按原生元素兜底，v-model 会生成 .value 访问导致误报。
import type { GlobalComponents } from 'element-plus'

declare module 'vue' {
  interface GlobalComponents implements GlobalComponents {}
}
