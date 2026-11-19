// EduAgent reactive Pinia token/user persistence; no education roles or tenants.
import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(localStorage.getItem('devagent-token'))
  const username = ref(localStorage.getItem('devagent-user') ?? '')
  const isLoggedIn = computed(() => Boolean(token.value))
  function login(value: string, name: string) {
    token.value = value; username.value = name
    localStorage.setItem('devagent-token', value); localStorage.setItem('devagent-user', name)
  }
  function logout() {
    token.value = null; username.value = ''
    localStorage.removeItem('devagent-token'); localStorage.removeItem('devagent-user')
  }
  return { token, username, isLoggedIn, login, logout }
})
