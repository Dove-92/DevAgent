<template>
  <div class="shell">
    <aside class="sidebar"><RouterLink class="brand" to="/tasks/new"><span class="brand-mark">D<span>_</span></span><div>DevAgent<small>研发协作工作台</small></div></RouterLink>
      <div class="nav-caption">研发工作空间</div>
      <nav aria-label="主导航"><RouterLink v-for="item in menus" :key="item.to" :to="item.to" class="nav-item" active-class="active"><el-icon class="nav-icon" aria-hidden="true"><component :is="item.icon" /></el-icon>{{ item.label }}<span class="nav-arrow" aria-hidden="true">↗</span></RouterLink></nav>
      <div class="sidebar-note"><span class="live-dot"></span> 本地研发工作流<small>代码 · 证据 · 可执行测试</small></div>
    </aside>
    <div class="workspace"><header class="topbar"><span>工作空间 <span class="muted">/ DevAgent</span></span><div><span class="user-name">{{ auth.username }}</span><el-button text @click="logout">退出登录</el-button></div></header>
      <main><router-view v-slot="{ Component }"><component :is="Component" :key="route.path" /></router-view></main>
    </div>
  </div>
</template>
<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { Grid, DocumentChecked, Search, Cpu, Aim, Clock } from '@element-plus/icons-vue'
const auth = useAuthStore(), router = useRouter(), route = useRoute()
const menus = [{ to: '/tasks/new', label: '统一任务入口', icon: Grid }, { to: '/code-review', label: '代码审查', icon: DocumentChecked }, { to: '/repo-qa', label: '代码库问答', icon: Search }, { to: '/test-gen', label: '测试生成', icon: Cpu }, { to: '/bug-locator', label: '缺陷定位', icon: Aim }, { to: '/reports', label: '历史报告', icon: Clock }]
function logout() { auth.logout(); void router.replace('/login') }
</script>
