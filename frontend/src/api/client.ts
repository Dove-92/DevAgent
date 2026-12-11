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
    if (error.response?.status === 404) return '报告或仓库不存在，或当前账号无权访问。'
    if (error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT') return '请求超时，不代表后台任务执行失败。'
    if (!error.response) return '网络连接暂时异常，尚不能确认后台任务状态。'
    return error.response?.data?.error?.message ?? `服务请求失败（${error.response.status}）。`
  }
  return error instanceof Error ? error.message : '操作失败，请稍后重试。'
}
export default client
