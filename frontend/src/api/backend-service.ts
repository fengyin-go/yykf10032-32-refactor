import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, LinkageReceipt, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
  linkageRef?: number,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify(linkageRef === undefined ? { values } : { values, linkage_ref: linkageRef }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ======== 联动回执：失败追查与再办理 ========

export async function listLinkageReceipts(
  filters: Record<string, string | number> = {},
): Promise<LinkageReceipt[]> {
  const query = new URLSearchParams(
    Object.fromEntries(Object.entries(filters).map(([k, v]) => [k, String(v)])),
  ).toString()
  const response = await request(`/api/linkage-receipts?${query}`)
  if (!response.ok) throw new Error('联动回执读取失败')
  return await response.json()
}

export async function retryLinkage(
  sourceModule: string,
  sourceId: number,
  flowKey: string,
): Promise<ActionResult> {
  const response = await request('/api/linkage-receipts/retry', {
    method: 'POST',
    body: JSON.stringify({
      source_module: sourceModule,
      source_id: sourceId,
      flow_key: flowKey,
    }),
  })
  return await response.json()
}
