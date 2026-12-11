export function createReportRecovery(options: {
  read: () => Promise<any>; connect: (onEvent: (event: any) => void) => Promise<boolean>;
  disconnect: () => void; onReport: (report: any) => void; onEvent: (event: any) => void;
  onError: (message: string) => void; onLoading: (loading: boolean) => void;
  describeError: (error: unknown) => string; schedule?: typeof setTimeout;
  cancel?: typeof clearTimeout; interval?: number; maxFailures?: number;
}): { start: () => void; stop: () => void }
