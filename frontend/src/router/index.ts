import { createRouter, createWebHistory } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    subtitle?: string
    public?: boolean
    /** 详情页复用列表页导航高亮（如 /tasks/{id} 归属「任务中心」） */
    nav?: string
  }
}

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { title: '登录', public: true },
    },
    {
      path: '/',
      component: () => import('@/components/AppLayout.vue'),
      redirect: { name: 'chat' },
      children: [
        {
          path: 'monitor',
          name: 'monitor',
          component: () => import('@/views/MonitorView.vue'),
          meta: { title: '控制台', subtitle: '实时状态 · 运行任务 · 模型调用' },
        },
        {
          path: 'chat',
          name: 'chat',
          component: () => import('@/views/ChatView.vue'),
          meta: { title: '通用对话', subtitle: '本地模型直答 · 按需联网核对' },
        },
        {
          path: 'chat/debug',
          name: 'chat-debug',
          component: () => import('@/views/ChatDebugView.vue'),
          meta: { title: '执行日志', subtitle: '通用对话的完整可读执行日志' },
        },
        {
          path: 'agents',
          name: 'agents',
          component: () => import('@/views/AgentsView.vue'),
          meta: { title: 'Agent', subtitle: '概览 · Schema · 配置实例 · 运行记录' },
        },
        {
          path: 'agent-configs',
          // P2-D1：配置实例并入统一 Agent 页的「配置」Tab
          redirect: { name: 'agents', query: { tab: 'configs' } },
        },
        {
          path: 'prompt-lab',
          name: 'prompt-lab',
          component: () => import('@/views/PromptLabView.vue'),
          meta: { title: 'Prompt 资产', subtitle: 'Prompt 版本管理 · 实验对比 · 模型基准' },
        },
        {
          path: 'gateway',
          name: 'gateway',
          component: () => import('@/views/GatewayView.vue'),
          meta: { title: '模型网关', subtitle: 'Provider Lane · 实时排队 · 调用日志流' },
        },
        {
          path: 'tasks',
          name: 'tasks',
          component: () => import('@/views/TasksView.vue'),
          meta: { title: '任务中心', subtitle: '排队与执行进度 · 取消 / 重试 / 恢复' },
        },
        {
          // P8：编排运行历史 / 队列面板深链到具体任务
          path: 'tasks/:taskId',
          name: 'task-detail',
          component: () => import('@/views/TasksView.vue'),
          meta: { title: '任务中心', subtitle: '排队与执行进度 · 取消 / 重试 / 恢复', nav: 'tasks' },
        },
        {
          // P1：Cron 周期调度中心
          path: 'schedules',
          name: 'schedules',
          component: () => import('@/views/SchedulesView.vue'),
          meta: { title: '调度中心', subtitle: 'Cron 周期任务 · 启停 · 立即执行 · 重叠策略' },
        },
        {
          // P8：顺序步骤编排（condition / input_map）与运行历史
          path: 'workflows',
          name: 'workflows',
          component: () => import('@/views/WorkflowView.vue'),
          meta: { title: '编排', subtitle: '多 Agent 流水线 · 条件跳过 · 运行历史' },
        },
        {
          path: 'knowledge',
          name: 'knowledge',
          component: () => import('@/views/KnowledgeView.vue'),
          meta: { title: '知识库', subtitle: '文档上传解析 · 分块检索' },
        },
        {
          path: 'router-config',
          name: 'router-config',
          component: () => import('@/views/RouterConfigView.vue'),
          meta: { title: '路由配置', subtitle: '向量层 · 决策层 · 租户 task' },
        },
        {
          path: 'settings',
          name: 'settings',
          component: () => import('@/views/SettingsView.vue'),
          meta: { title: '系统设置', subtitle: '账号、模型、系统健康与只读配置' },
        },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: { name: 'monitor' } },
  ],
})

router.beforeEach((to) => {
  const auth = useAuthStore()
  if (!to.meta.public && !auth.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (to.name === 'login' && auth.isAuthenticated) {
    return { name: 'chat' }
  }
  return true
})

router.afterEach((to) => {
  document.title = to.meta.title ? `${to.meta.title} · AuraFlow` : 'AuraFlow'
})

export default router
