<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <label v-if="meta.key === 'fault_report'" class="create-field">
          <span>关联巡检记录ID（手工补录同次巡检时填写，普通登记留空）</span>
          <input v-model="linkageRefInput" data-testid="create-linkage-ref" placeholder="例如 9" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 联动回执：失败追查与再办理（巡检记录/故障上报） -->
    <section v-if="receiptCapable" class="receipt-panel" data-testid="linkage-panel">
      <header class="receipt-head">
        <h3>联动回执（受理 · 失败追查 · 再办理）</h3>
        <button class="btn" type="button" data-testid="refresh-receipts" @click="loadReceipts">
          刷新回执
        </button>
      </header>
      <p v-if="!receipts.length" class="page-desc">暂无联动回执：正常审核不创建故障，异常联动成功或失败后在此追查。</p>
      <table v-else class="data-table receipt-table">
        <thead>
          <tr>
            <th>数据流</th>
            <th>来源记录</th>
            <th>目标记录</th>
            <th>来源类型</th>
            <th>回执状态</th>
            <th>尝试次数</th>
            <th>失败原因 / 补办说明</th>
            <th>再办理</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="receipt in receipts" :key="receipt.id" :data-testid="`receipt-${receipt.id}`">
            <td>{{ flowLabel(receipt.flow_key) }}</td>
            <td>{{ receipt.source_module }}#{{ receipt.source_id }}</td>
            <td>{{ receipt.target_id === null ? '未落地' : `${receipt.target_module}#${receipt.target_id}` }}</td>
            <td>{{ receipt.origin }}</td>
            <td>
              <span :class="['receipt-status', `receipt-${receipt.status}`]">{{ receipt.status }}</span>
            </td>
            <td>{{ receipt.attempts }}</td>
            <td class="receipt-error">{{ receipt.error || receipt.recovery || '—' }}</td>
            <td>
              <button
                v-if="receipt.status === '失败' && receipt.origin !== '手工补录'"
                class="link"
                type="button"
                :data-testid="`retry-${receipt.id}`"
                @click="retryReceipt(receipt)"
              >
                补办联动
              </button>
              <span v-else class="page-desc">—</span>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- 跨模块数据流联动展示 -->
    <details v-if="dataFlows.length" class="data-flow-panel">
      <summary>
        跨模块数据流联动
        <span class="flow-badge">{{ dataFlows.length }}条</span>
      </summary>
      <ul class="flow-list">
        <li v-for="flow in dataFlows" :key="flow.key" class="flow-item">
          <span class="flow-direction">
            {{ flow.sourceLabel }} &#10132; {{ flow.targetLabel }}
          </span>
          <span class="flow-desc">{{ flow.desc }}</span>
        </li>
      </ul>
    </details>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
      <span v-else-if="actionMessage" class="action-text">{{ actionMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  listLinkageReceipts,
  moduleMeta,
  retryLinkage,
  runAction as applyAction,
} from '@/api/backend-service'
import { MODULES } from '@/data/modules'
import type { EntryRow, LinkageReceipt } from '@/data/types'

// 跨模块数据流定义
const DATA_FLOW_DEFS: Record<string, { key: string, name: string, desc: string, source: string, target: string }> = {
  'check_result_to_fault_report': { key: 'check_result_to_fault_report', name: '巡检记录→故障上报', desc: '审核通过且异常时自动创建故障上报草稿', source: 'check_result', target: 'fault_report' },
  'fault_to_repair_order': { key: 'fault_to_repair_order', name: '故障上报→维修派单', desc: '确认故障后自动生成维修派单草稿', source: 'fault_report', target: 'repair_order' },
  'repair_to_spare_part': { key: 'repair_to_spare_part', name: '维修派单→配件管理', desc: '完工时自动扣减配件数量', source: 'repair_order', target: 'spare_part' },
  'meter_to_energy_alarm': { key: 'meter_to_energy_alarm', name: '仪表抄录→能耗分析', desc: '异常标记自动联动能耗分析报警', source: 'meter_reading', target: 'energy_usage' },
  'safety_to_maintain_task': { key: 'safety_to_maintain_task', name: '安全检查→保养记录', desc: '隐患确认后自动创建整修保养任务', source: 'safety_check', target: 'maintain_record' },
  'calibration_to_maintain_status': { key: 'calibration_to_maintain_status', name: '设备校准→保养记录', desc: '校准过期时自动更新保养状态', source: 'calibration', target: 'maintain_record' },
  'check_result_to_patrol_task': { key: 'check_result_to_patrol_task', name: '巡检记录→巡检任务', desc: '审核通过后更新关联任务为已完成', source: 'check_result', target: 'patrol_task' },
  'repair_to_fault_fixed': { key: 'repair_to_fault_fixed', name: '维修派单→故障上报', desc: '完工后标记关联故障为已修复', source: 'repair_order', target: 'fault_report' },
}

const MODULE_NAME_MAP: Record<string, string> = Object.fromEntries(
  MODULES.map((m) => [m.key, m.name])
)

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const actionMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const linkageRefInput = ref('')

// 接入统一回执台账的模块：巡检记录、故障上报
const receiptCapable = computed(() =>
  ['check_result', 'fault_report'].includes(meta.key),
)
const receipts = ref<LinkageReceipt[]>([])

function flowLabel(flowKey: string): string {
  return DATA_FLOW_DEFS[flowKey]?.name ?? flowKey
}
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)
const dataFlows = computed(() =>
  Object.values(DATA_FLOW_DEFS)
    .filter((f) => f.source === meta.key || f.target === meta.key)
    .map((f) => ({
      ...f,
      sourceLabel: MODULE_NAME_MAP[f.source] || f.source,
      targetLabel: MODULE_NAME_MAP[f.target] || f.target,
    })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  linkageRefInput.value = ''
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const trimmedRef = linkageRefInput.value.trim()
    const linkageRef = meta.key === 'fault_report' && trimmedRef
      ? Number(trimmedRef)
      : undefined
    const result = await createEntry(meta.key, createValues.value, linkageRef)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
    if (receiptCapable.value) await loadReceipts()
    actionMessage.value = result.message
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  actionMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
    if (receiptCapable.value) await loadReceipts()
    // 联动结果以实际回执为准：后端消息会区分成功与失败
    actionMessage.value = result.message
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

async function loadReceipts() {
  try {
    receipts.value = await listLinkageReceipts({ source_module: meta.key })
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '联动回执读取失败'
  }
}

async function retryReceipt(receipt: LinkageReceipt) {
  errorMessage.value = ''
  actionMessage.value = ''
  try {
    const result = await retryLinkage(
      receipt.source_module,
      receipt.source_id,
      receipt.flow_key,
    )
    if (!result.ok) throw new Error(result.message)
    actionMessage.value = result.message
    await Promise.all([reload(), loadReceipts()])
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '补办失败'
    await loadReceipts()
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(async () => {
  await reload()
  if (receiptCapable.value) await loadReceipts()
})
</script>
