export function createSessionStorage(storage: Pick<Storage, 'getItem' | 'setItem'>, generate?: () => string): {
  current: (user: string, repository?: string | null) => string;
  restore: (user: string, id: string, repository?: string | null) => string;
  startNew: (user: string, repository?: string | null) => string;
  repository: (user: string) => string | null;
}
