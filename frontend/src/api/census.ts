/** 普查批量签收工作流的前端接口封装：全部走统一 request（/api 代理到 FastAPI）。 */
import { request } from './client'

async function censusJson<T = Record<string, unknown>>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const data = (await response.json().catch(() => ({}))) as Record<string, unknown>
  if (!response.ok) {
    const detail = (data as { detail?: string }).detail
    throw new Error(detail || `接口返回 ${response.status}`)
  }
  return data as T
}

function post(path: string, body: Record<string, unknown>): Promise<any> {
  return censusJson(path, { method: 'POST', body: JSON.stringify(body) })
}

function query(params: Record<string, string>): string {
  return `?${new URLSearchParams(params).toString()}`
}

export const censusApi = {
  overview: () => censusJson<any>('/api/census'),
  scenario: () => censusJson<any>('/api/census/scenario'),
  listFindings: (params: Record<string, string> = {}) =>
    censusJson<any>(`/api/census/findings${query(params)}`),
  listSheets: (censusNo: string) =>
    censusJson<any>(`/api/census/signoffs${query({ census_no: censusNo })}`),
  listTodos: (censusNo: string) =>
    censusJson<any>(`/api/census/todos${query({ census_no: censusNo })}`),
  listRetests: (censusNo: string) =>
    censusJson<any>(`/api/census/retests${query({ census_no: censusNo })}`),
  listOrders: (censusNo: string) =>
    censusJson<any>(`/api/census/work-orders${query({ census_no: censusNo })}`),
  batchSign: (body: Record<string, unknown>) => post('/api/census/signoffs/batch', body),
  trace: (censusNo: string, part: string) =>
    censusJson<any>(`/api/census/trace${query({ census_no: censusNo, part })}`),
  addMeasurement: (findingRef: string, body: Record<string, unknown>) =>
    post(`/api/census/findings/${encodeURIComponent(findingRef)}/measurements`, body),
  remeasure: (findingRef: string, body: Record<string, unknown>) =>
    post(`/api/census/findings/${encodeURIComponent(findingRef)}/remeasure`, body),
  submitRetest: (retestNo: string, body: Record<string, unknown>) =>
    post(`/api/census/retests/${encodeURIComponent(retestNo)}/submit`, body),
  composite: (orderNo: string, body: Record<string, unknown>) =>
    post(`/api/census/work-orders/${encodeURIComponent(orderNo)}/submit-measure-and-start`, body),
  startOrder: (orderNo: string, body: Record<string, unknown> = {}) =>
    post(`/api/census/work-orders/${encodeURIComponent(orderNo)}/start`, body),
  confirmReview: (reviewNo: string, body: Record<string, unknown>) =>
    post(`/api/census/reviews/${encodeURIComponent(reviewNo)}/confirm`, body),
  rejectReview: (reviewNo: string, body: Record<string, unknown>) =>
    post(`/api/census/reviews/${encodeURIComponent(reviewNo)}/reject`, body),
  routing: (orderNo: string) =>
    censusJson<any>(`/api/census/work-orders/${encodeURIComponent(orderNo)}/routing`),
  reassign: (orderNo: string, body: Record<string, unknown> = {}) =>
    post(`/api/census/work-orders/${encodeURIComponent(orderNo)}/reassign`, body),
}
