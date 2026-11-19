import axios, { type AxiosError } from 'axios'
import router from '@/router'
import { useAuthStore } from '@/stores/auth'
export const apiBase = '/api/v1'
const client = axios.create({ baseURL: apiBase, timeout: 30_000 })
client.interceptors.request.use(config => {
  const token = localStorage.getItem('devagent-token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})
client.interceptors.response.use(response => response, (error: AxiosError) => {
  if (error.response?.status === 401) {
    useAuthStore().logout()
    void router.replace('/login')
  }
  return Promise.reject(error)
})
export function errorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) {
    if (error.response?.status === 401) return '登录已失效，请重新登录。'
    if (error.response?.status === 429) return '当前任务已满，请等已有任务完成后再提交。'
    return error.response?.data?.error?.message ?? '无法连接服务，请检查后端是否启动。'
  }
  return error instanceof Error ? error.message : '操作失败，请稍后重试。'
}
export default client
