import { defineStore } from 'pinia'
import { useAuthStore } from './auth'
import { createSessionStorage } from '@/utils/session.mjs'

export const useSessionStore = defineStore('session', () => {
  const auth = useAuthStore()
  const sessions = createSessionStorage(localStorage)
  function current(repository?: string | null) { return sessions.current(auth.username, repository) }
  function restore(id: string, repository?: string | null) { return sessions.restore(auth.username, id, repository) }
  function startNew(repository: string | null = null) { return sessions.startNew(auth.username, repository) }
  function repository() { return sessions.repository(auth.username) }
  return { current, restore, startNew, repository }
})
