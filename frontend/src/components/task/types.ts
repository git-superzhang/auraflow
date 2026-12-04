export interface TimelineStep {
  name: string
  order: number
  status: string
  durationMs?: number | null
  progress?: number
}
