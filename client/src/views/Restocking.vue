<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

const { t, currentLocale, currentCurrency, translateProductName, translateWarehouse } = useI18n()

const DEBOUNCE_MS = 250
const DEFAULT_BUDGET_RATIO = 0.25

// Raw API data
const recommendations = ref(null)
const leadTimes = ref([])
const placedOrder = ref(null)

// UI state
// Budget is always USD; only the display is converted via formatCurrency.
const budget = ref(0)
const sliderMax = ref(0)
const selectedWarehouse = ref('')
const loading = ref(true)
const error = ref(null)
const refreshing = ref(false)
const submitting = ref(false)
const submitError = ref(null)

let debounceTimer = null
// Incremented per request; a response is applied only if it belongs to the latest request,
// so slow out-of-order responses can't overwrite newer results.
let requestCounter = 0

const items = computed(() => recommendations.value?.items ?? [])
const fundedItems = computed(() => items.value.filter(i => i.recommended_quantity > 0))
const totalUnits = computed(() => fundedItems.value.reduce((sum, i) => sum + i.recommended_quantity, 0))

// Slider granularity scales with the range so small catalogs still get fine control.
const sliderStep = computed(() => (sliderMax.value > 20000 ? 500 : 100))

const selectedLeadTime = computed(() => leadTimes.value.find(l => l.warehouse === selectedWarehouse.value) ?? null)

// Estimated delivery = today + lead time (null if data is missing/invalid)
const estimatedDelivery = computed(() => {
  if (!selectedLeadTime.value) return null
  const date = new Date()
  date.setDate(date.getDate() + selectedLeadTime.value.lead_time_days)
  return isNaN(date.getTime()) ? null : date
})

const canSubmit = computed(() =>
  fundedItems.value.length > 0 && !submitting.value && !refreshing.value && !!selectedWarehouse.value
)

const money = (amount, decimals = 0) => formatCurrencyWithDecimals(amount, currentCurrency.value, decimals)

const formatDate = (value) => {
  const date = value instanceof Date ? value : new Date(value)
  if (isNaN(date.getTime())) return '-'
  return date.toLocaleDateString(currentLocale.value === 'ja' ? 'ja-JP' : 'en-US', {
    year: 'numeric', month: 'short', day: 'numeric'
  })
}

const fetchRecommendations = async (amount) => {
  const requestId = ++requestCounter
  refreshing.value = true
  try {
    const data = await api.getRestockingRecommendations(amount)
    if (requestId !== requestCounter) return
    recommendations.value = data
    error.value = null
  } catch (err) {
    if (requestId !== requestCounter) return
    error.value = t('restocking.loadError')
    console.error('Failed to load recommendations:', err)
  } finally {
    if (requestId === requestCounter) refreshing.value = false
  }
}

// Debounced so dragging the slider doesn't fire a request per step.
const onBudgetInput = () => {
  placedOrder.value = null
  refreshing.value = true
  clearTimeout(debounceTimer)
  debounceTimer = setTimeout(() => fetchRecommendations(budget.value), DEBOUNCE_MS)
}

const initialize = async () => {
  try {
    loading.value = true
    const [lead, probe] = await Promise.all([
      api.getRestockingLeadTimes(),
      // Budget 0 is a cheap probe to learn full_restock_cost (the slider max).
      api.getRestockingRecommendations(0)
    ])
    leadTimes.value = lead
    selectedWarehouse.value = lead[0]?.warehouse ?? ''

    // Round the max up to a step so the slider's top end always covers a full restock.
    const step = probe.full_restock_cost > 20000 ? 500 : 100
    sliderMax.value = Math.max(step, Math.ceil(probe.full_restock_cost / step) * step)
    budget.value = Math.min(sliderMax.value, Math.round((probe.full_restock_cost * DEFAULT_BUDGET_RATIO) / step) * step)
    await fetchRecommendations(budget.value)
  } catch (err) {
    error.value = t('restocking.loadError')
    console.error('Failed to initialize restocking:', err)
  } finally {
    loading.value = false
  }
}

const placeOrder = async () => {
  if (!canSubmit.value) return
  submitting.value = true
  submitError.value = null
  placedOrder.value = null
  try {
    placedOrder.value = await api.createRestockingOrder({
      warehouse: selectedWarehouse.value,
      // Use the budget the displayed recommendations were computed for, not a mid-drag slider value.
      budget: recommendations.value.budget,
      items: fundedItems.value.map(i => ({ sku: i.sku, quantity: i.recommended_quantity }))
    })
  } catch (err) {
    const detail = err.response?.data?.detail
    submitError.value = typeof detail === 'string' ? detail : t('restocking.submitError')
    console.error('Failed to place restocking order:', err)
  } finally {
    submitting.value = false
  }
}

onMounted(initialize)
onBeforeUnmount(() => clearTimeout(debounceTimer))
</script>

<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error && !recommendations" class="error">{{ error }}</div>
    <div v-else-if="recommendations">
      <div v-if="error" class="error">{{ error }}</div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.budget') }}</h3>
          <span class="budget-value">{{ formatCurrency(budget, currentCurrency) }}</span>
        </div>
        <input
          v-model.number="budget"
          type="range"
          class="budget-slider"
          min="0"
          :max="sliderMax"
          :step="sliderStep"
          :aria-label="t('restocking.budget')"
          @input="onBudgetInput"
        />
        <div class="slider-scale">
          <span>{{ formatCurrency(0, currentCurrency) }}</span>
          <span>{{ t('restocking.fullRestock') }}: {{ formatCurrency(recommendations.full_restock_cost, currentCurrency) }}</span>
        </div>
      </div>

      <div class="stats-grid" :class="{ stale: refreshing }">
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.stats.budget') }}</div>
          <div class="stat-value">{{ formatCurrency(recommendations.budget, currentCurrency) }}</div>
        </div>
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.stats.orderTotal') }}</div>
          <div class="stat-value">{{ formatCurrency(recommendations.total_cost, currentCurrency) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.stats.remaining') }}</div>
          <div class="stat-value">{{ formatCurrency(recommendations.remaining_budget, currentCurrency) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.stats.itemsFunded') }}</div>
          <div class="stat-value">{{ fundedItems.length }} / {{ items.length }}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendations') }} ({{ items.length }})</h3>
        </div>
        <div v-if="items.length === 0" class="empty-state">{{ t('restocking.noRecommendations') }}</div>
        <div v-else class="table-container" :class="{ stale: refreshing }">
          <table class="restocking-table">
            <thead>
              <tr>
                <th>{{ t('restocking.table.item') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="num">{{ t('restocking.table.forecastedDemand') }}</th>
                <th class="num">{{ t('restocking.table.currentStock') }}</th>
                <th class="num">{{ t('restocking.table.shortfall') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.recommendedQty') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in items" :key="item.sku" :class="{ unfunded: item.recommended_quantity === 0 }">
                <td>
                  <div class="item-name">{{ translateProductName(item.item_name) }}</div>
                  <div class="item-sku">{{ item.sku }}</div>
                </td>
                <td>
                  <span :class="['badge', `trend-${item.trend}`]">{{ t(`trends.${item.trend}`) }}</span>
                </td>
                <td class="num">{{ item.forecasted_demand.toLocaleString() }}</td>
                <td class="num">{{ item.current_stock.toLocaleString() }}</td>
                <td class="num">{{ item.shortfall.toLocaleString() }}</td>
                <td class="num">{{ money(item.unit_cost, 2) }}</td>
                <td class="num">
                  <!-- Funded quantity out of the full shortfall; highlights partial funding -->
                  <span :class="{ partial: item.recommended_quantity > 0 && item.recommended_quantity < item.shortfall }">
                    {{ item.recommended_quantity.toLocaleString() }} / {{ item.shortfall.toLocaleString() }}
                  </span>
                  <div v-if="item.recommended_quantity === 0" class="unfunded-label">{{ t('restocking.notFunded') }}</div>
                </td>
                <td class="num"><strong>{{ money(item.line_total, 2) }}</strong></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.placeOrderTitle') }}</h3>
        </div>
        <div class="order-form">
          <label class="field">
            <span class="field-label">{{ t('restocking.destination') }}</span>
            <select v-model="selectedWarehouse" class="warehouse-select">
              <option v-for="lt in leadTimes" :key="lt.warehouse" :value="lt.warehouse">
                {{ translateWarehouse(lt.warehouse) }}
              </option>
            </select>
          </label>
          <div class="field">
            <span class="field-label">{{ t('restocking.leadTime') }}</span>
            <span class="field-value">
              {{ selectedLeadTime ? t('restocking.days', { count: selectedLeadTime.lead_time_days }) : '-' }}
            </span>
          </div>
          <div class="field">
            <span class="field-label">{{ t('restocking.estimatedDelivery') }}</span>
            <span class="field-value">{{ estimatedDelivery ? formatDate(estimatedDelivery) : '-' }}</span>
          </div>
          <div class="field">
            <span class="field-label">{{ t('restocking.orderSummary') }}</span>
            <span class="field-value">
              {{ t('restocking.summaryLine', { items: fundedItems.length, units: totalUnits.toLocaleString() }) }}
            </span>
          </div>
          <button type="button" class="place-order-btn" :disabled="!canSubmit" @click="placeOrder">
            {{ submitting ? t('restocking.placing') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="submitError" class="error">{{ submitError }}</div>
        <div v-if="placedOrder" class="success-message" role="status">
          <strong>{{ t('restocking.orderPlaced', { orderNumber: placedOrder.order_number }) }}</strong>
          <span>{{ t('restocking.expectedDelivery', { date: formatDate(placedOrder.expected_delivery) }) }}</span>
          <router-link to="/orders" class="view-orders-link">{{ t('restocking.viewInOrders') }}</router-link>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.budget-value {
  font-size: 1.5rem;
  font-weight: 700;
  color: #0f172a;
  letter-spacing: -0.025em;
}

.budget-slider {
  width: 100%;
  accent-color: #2563eb;
  cursor: pointer;
}

.slider-scale {
  display: flex;
  justify-content: space-between;
  margin-top: 0.25rem;
  font-size: 0.813rem;
  color: #64748b;
}

.stale {
  opacity: 0.6;
  transition: opacity 0.15s ease;
}

.restocking .stat-value {
  font-size: 1.75rem;
}

.num {
  text-align: right;
  white-space: nowrap;
}

.item-name {
  font-weight: 600;
  color: #0f172a;
}

.item-sku {
  font-size: 0.75rem;
  color: #64748b;
}

/* Trend badges: increasing green, stable blue, decreasing amber */
.badge.trend-increasing {
  background: #d1fae5;
  color: #065f46;
}

.badge.trend-stable {
  background: #dbeafe;
  color: #1e40af;
}

.badge.trend-decreasing {
  background: #fef3c7;
  color: #92400e;
}

/* Items the budget cannot fund are de-emphasized but kept visible */
tr.unfunded td {
  color: #94a3b8;
}

tr.unfunded .item-name {
  color: #64748b;
  font-weight: 500;
}

.unfunded-label {
  font-size: 0.75rem;
  color: #94a3b8;
}

.partial {
  color: #b45309;
  font-weight: 600;
}

.empty-state {
  text-align: center;
  padding: 2rem;
  color: #64748b;
}

.order-form {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 1.5rem;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.field-label {
  font-size: 0.75rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: #64748b;
}

.field-value {
  font-size: 0.938rem;
  font-weight: 600;
  color: #0f172a;
  padding: 0.5rem 0;
}

.warehouse-select {
  padding: 0.5rem 0.75rem;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: white;
  color: #0f172a;
  font-size: 0.875rem;
  min-width: 180px;
}

.place-order-btn {
  margin-left: auto;
  padding: 0.625rem 1.5rem;
  background: #2563eb;
  color: white;
  border: none;
  border-radius: 6px;
  font-size: 0.938rem;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.2s ease;
}

.place-order-btn:hover:not(:disabled) {
  background: #1d4ed8;
}

.place-order-btn:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.success-message {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.75rem 1.25rem;
  margin-top: 1rem;
  padding: 1rem;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #065f46;
  border-radius: 8px;
  font-size: 0.938rem;
}

.view-orders-link {
  margin-left: auto;
  color: #2563eb;
  font-weight: 600;
  text-decoration: none;
}

.view-orders-link:hover {
  text-decoration: underline;
}
</style>
