import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
const router = createRouter({ history: createWebHistory(), routes: [
  { path: '/login', component: () => import('@/views/LoginView.vue'), meta: { public: true } },
  { path: '/', component: () => import('@/components/layout/AppLayout.vue'), children: [
    { path: '', redirect: '/tasks/new' },
    ...['auto', 'code_review', 'repo_qa', 'test_gen', 'bug_locator'].map(task => ({ path: task === 'auto' ? 'tasks/new' : task.replace(/_/g, '-'), component: () => import('@/views/TaskView.vue'), props: { task } })),
    { path: 'reports', component: () => import('@/views/HistoryView.vue') },
    { path: 'reports/:id', component: () => import('@/views/ReportView.vue'), props: true },
  ] },
  { path: '/:pathMatch(.*)*', redirect: '/tasks/new' },
] })
router.beforeEach(to => { const auth = useAuthStore(); if (!to.meta.public && !auth.isLoggedIn) return '/login' })
export default router
