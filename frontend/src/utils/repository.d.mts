import type { RepositoryIntake, Report } from '../api/tasks'
export function repositoryAccess(repository: RepositoryIntake | null): { allowed: boolean; state: string; reason: string }
export function reportRepository(report: Report): string | null
export interface WorkcopyLocation { repository: string; workspace: string; task_commit: string; file: string; file_commit: string }
export interface ReportBinding { repository: string; workspace: string; commit: string; complete: boolean; error: string }
export interface TestEvidence { state: string; label: string; counts: {passed: number; failed: number; errors: number; skipped: number} | null; exit_code: number | null; target: string; log: string; error: string; artifact: boolean }
export function workcopyLabel(copy: RepositoryIntake): string
export function readWorkcopyLocation(query: Record<string, unknown>): WorkcopyLocation
export function reportBinding(report: Report): ReportBinding
export function actualTaskTypes(report: Report): string[]
export function reportWorkcopyLocation(report: Report): WorkcopyLocation | null
export function testEvidence(report: Report): TestEvidence[]
export function reportMatches(report: Report, location: Partial<WorkcopyLocation>): boolean
export function mergeReportPage(previous: Report[], page: Report[]): Report[]
export function draftStatus(loading: boolean, dirty: boolean | null): string
