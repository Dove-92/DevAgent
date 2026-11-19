export interface SSEEvent { event: string; data: Record<string, any> }
export class SSEParser { constructor(onEvent: (event: SSEEvent) => void); feed(text: string): void }
