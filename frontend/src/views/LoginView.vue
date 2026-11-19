<template><div class="login-page"><section class="login-intro"><span class="eyebrow">DEVAGENT / LOCAL WORKSPACE</span><h1>把研发线索，<br>变成下一步。</h1><p>从代码审查到问题定位，让每一次判断都有来源，<br>让生成的测试真正运行。</p><div class="intro-tags"><span>Code Review</span><span>Repo QA</span><span>Test Gen</span><span>Bug Locator</span></div><div class="intro-footer">READ. REASON. RUN.<span>Python / LangGraph</span></div></section>
  <section class="login-card"><span class="brand-mark">D<span>_</span></span><h2>登录工作空间</h2><p class="muted">使用你的 DevAgent 演示账号继续</p>
    <el-alert v-if="error" :title="error" type="error" :closable="false" role="alert" />
    <el-form label-position="top" @submit.prevent="submit"><el-form-item label="用户名"><el-input v-model="username" aria-label="用户名" autocomplete="username" size="large" /></el-form-item><el-form-item label="密码"><el-input v-model="password" aria-label="密码" type="password" show-password autocomplete="current-password" size="large" /></el-form-item><el-button native-type="submit" type="primary" size="large" class="full-width" :loading="loading">登录 →</el-button></el-form>
    <p class="login-help">首次使用？请先在本机运行 README 中的账号初始化命令。</p>
  </section></div></template>
<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import client, { errorMessage } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
const username = ref(''), password = ref(''), loading = ref(false), error = ref('')
const auth = useAuthStore(), router = useRouter()
async function submit() {
  if (loading.value) return
  if (!username.value.trim() || !password.value) { error.value = '请输入用户名和密码。'; return }
  loading.value = true; error.value = ''
  try { const { data } = await client.post('/auth/login', { username: username.value, password: password.value }); auth.login(data.access_token, username.value); password.value = ''; await router.replace('/tasks/new') }
  catch (e) { error.value = errorMessage(e) }
  finally { loading.value = false }
}
</script>
