const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

// Storage is a convenience; JWT and owner filters remain the authorization boundary.
export function createSessionStorage(storage, generate = () => crypto.randomUUID()) {
  const key = user => {
    if (!user) throw Error('请先登录。')
    return `devagent-session:${encodeURIComponent(user)}`
  }
  const repoKey = (user, id) => `${key(user)}:repository:${id}`
  function restore(user, id, repository) {
    if (!uuid.test(id)) throw Error('会话 ID 无效。')
    storage.setItem(key(user), id)
    if (repository !== undefined) storage.setItem(repoKey(user, id), JSON.stringify(repository || null))
    return id
  }
  function current(user, repository) {
    const id = storage.getItem(key(user))
    if (id && uuid.test(id) && (repository === undefined || storage.getItem(repoKey(user, id)) === JSON.stringify(repository || null))) return id
    return startNew(user, repository)
  }
  function startNew(user, repository = null) { return restore(user, generate(), repository) }
  function repository(user) {
    const id = storage.getItem(key(user)), value = id && storage.getItem(repoKey(user, id))
    try { return value ? JSON.parse(value) : null } catch { return null }
  }
  return { current, restore, startNew, repository }
}
