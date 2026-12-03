/**
 * 接口客户端：所有页面只通过这里取数。
 *
 * - 统一 `getJson` / `sendJson`，错误消息直接取后端 `detail`（后端已把用户可读错误
 *   与程序异常分开，400/422 的 detail 可以直接展示）；
 * - 不做本地 mock：数据全部来自 FastAPI，缺失数据由页面显示空态/降级态。
 */

export class ApiError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

const BASE = '/api'

async function parseError(response: Response): Promise<never> {
  let detail = `请求失败（HTTP ${response.status}）`
  try {
    const body = await response.json()
    if (body && typeof body.detail === 'string') detail = body.detail
    else if (Array.isArray(body?.detail)) detail = body.detail.map((d: { msg?: string }) => d.msg).join('；')
  } catch {
    /* 非 JSON 响应，保留默认文案 */
  }
  throw new ApiError(detail, response.status)
}

export async function getJson<T>(path: string, params?: Record<string, string | number | undefined>): Promise<T> {
  const query = new URLSearchParams()
  Object.entries(params ?? {}).forEach(([key, value]) => {
    if (value !== undefined && value !== '') query.set(key, String(value))
  })
  const suffix = query.toString() ? `?${query.toString()}` : ''
  const response = await fetch(`${BASE}${path}${suffix}`, {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) await parseError(response)
  return (await response.json()) as T
}

export async function sendJson<T>(
  method: 'POST' | 'PUT' | 'DELETE',
  path: string,
  body?: unknown,
): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) await parseError(response)
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export function downloadUrl(path: string, params?: Record<string, string | undefined>): string {
  const query = new URLSearchParams()
  Object.entries(params ?? {}).forEach(([key, value]) => {
    if (value) query.set(key, value)
  })
  return `${BASE}${path}${query.toString() ? `?${query.toString()}` : ''}`
}
