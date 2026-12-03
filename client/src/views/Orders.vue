<template>
  <div class="orders">
    <div class="page-header">
      <h2>{{ t('orders.title') }}</h2>
      <p>{{ t('orders.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <div class="stats-grid">
        <div class="stat-card success">
          <div class="stat-label">{{ t('status.delivered') }}</div>
          <div class="stat-value">{{ getOrdersByStatus('Delivered').length }}</div>
        </div>
        <div class="stat-card info">
          <div class="stat-label">{{ t('status.shipped') }}</div>
          <div class="stat-value">{{ getOrdersByStatus('Shipped').length }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('status.processing') }}</div>
          <div class="stat-value">{{ getOrdersByStatus('Processing').length }}</div>
        </div>
        <div class="stat-card danger">
          <div class="stat-label">{{ t('status.backordered') }}</div>
          <div class="stat-value">{{ getOrdersByStatus('Backordered').length }}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('orders.allOrders') }} ({{ orders.length }})</h3>
        </div>
        <div class="table-container">
          <table class="orders-table">
            <thead>
              <tr>
                <th class="col-order-number">{{ t('orders.table.orderNumber') }}</th>
                <th class="col-customer">{{ t('orders.table.customer') }}</th>
                <th class="col-items">{{ t('orders.table.items') }}</th>
                <th class="col-status">{{ t('orders.table.status') }}</th>
                <th class="col-date">{{ t('orders.table.orderDate') }}</th>
                <th class="col-date">{{ t('orders.table.expectedDelivery') }}</th>
                <th class="col-value">{{ t('orders.table.totalValue') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="order in orders" :key="order.id">
                <td class="col-order-number"><strong>{{ order.order_number }}</strong></td>
                <td class="col-customer">{{ translateCustomerName(order.customer) }}</td>
                <td class="col-items">
                  <details class="items-details">
                    <summary class="items-summary">
                      {{ t('orders.itemsCount', { count: order.items.length }) }}
                    </summary>
                    <div class="items-dropdown">
                      <div v-for="(item, idx) in order.items" :key="idx" class="item-entry">
                        <span class="item-name">{{ translateProductName(item.name) }}</span>
                        <span class="item-meta">{{ t('orders.quantity') }}: {{ item.quantity }} @ {{ currencySymbol }}{{ item.unit_price }}</span>
                      </div>
                    </div>
                  </details>
                </td>
                <td class="col-status">
                  <span :class="['badge', getOrderStatusClass(order.status)]">
                    {{ t(`status.${order.status.toLowerCase()}`) }}
                  </span>
                </td>
                <td class="col-date">{{ formatDate(order.order_date) }}</td>
                <td class="col-date">{{ formatDate(order.expected_delivery) }}</td>
                <td class="col-value"><strong>{{ currencySymbol }}{{ order.total_value.toLocaleString() }}</strong></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- Restocking orders are independent of the global filter bar -->
    <div class="card submitted-orders">
      <div class="card-header">
        <div>
          <h3 class="card-title">{{ t('orders.submitted.title') }} ({{ restockingOrders.length }})</h3>
          <p class="section-description">{{ t('orders.submitted.description') }}</p>
        </div>
      </div>
      <div v-if="restockingLoading" class="loading">{{ t('common.loading') }}</div>
      <div v-else-if="restockingError" class="error">{{ restockingError }}</div>
      <div v-else-if="restockingOrders.length === 0" class="empty-state">{{ t('orders.submitted.empty') }}</div>
      <div v-else class="table-container">
        <table class="submitted-table">
          <thead>
            <tr>
              <th>{{ t('orders.submitted.table.orderNumber') }}</th>
              <th>{{ t('orders.submitted.table.submittedDate') }}</th>
              <th>{{ t('orders.submitted.table.warehouse') }}</th>
              <th>{{ t('orders.submitted.table.items') }}</th>
              <th class="num">{{ t('orders.submitted.table.totalCost') }}</th>
              <th>{{ t('orders.submitted.table.leadTime') }}</th>
              <th>{{ t('orders.submitted.table.expectedDelivery') }}</th>
              <th>{{ t('orders.submitted.table.status') }}</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="order in restockingOrders" :key="order.order_number">
              <tr>
                <td><strong>{{ order.order_number }}</strong></td>
                <td>{{ formatSafeDate(order.created_date) }}</td>
                <td>{{ translateWarehouse(order.warehouse) }}</td>
                <td>
                  <button
                    type="button"
                    class="expand-btn"
                    :aria-expanded="isExpanded(order.order_number)"
                    @click="toggleExpanded(order.order_number)"
                  >
                    <span class="chevron" :class="{ open: isExpanded(order.order_number) }"></span>
                    {{ t('orders.submitted.itemsUnits', { items: order.items.length, units: totalUnits(order).toLocaleString() }) }}
                  </button>
                </td>
                <td class="num"><strong>{{ formatMoney(order.total_cost) }}</strong></td>
                <td>{{ t('orders.submitted.leadTimeDays', { count: order.lead_time_days }) }}</td>
                <td>{{ formatSafeDate(order.expected_delivery) }}</td>
                <td>
                  <span class="badge info">{{ t(`orders.submitted.status.${order.status.toLowerCase()}`) }}</span>
                </td>
              </tr>
              <tr v-if="isExpanded(order.order_number)" class="line-items-row">
                <td colspan="8">
                  <table class="line-items-table">
                    <thead>
                      <tr>
                        <th>{{ t('orders.submitted.table.sku') }}</th>
                        <th>{{ t('orders.submitted.table.itemName') }}</th>
                        <th class="num">{{ t('orders.submitted.table.quantity') }}</th>
                        <th class="num">{{ t('orders.submitted.table.unitCost') }}</th>
                        <th class="num">{{ t('orders.submitted.table.lineTotal') }}</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="line in order.items" :key="line.sku">
                        <td>{{ line.sku }}</td>
                        <td>{{ translateProductName(line.item_name) }}</td>
                        <td class="num">{{ line.quantity.toLocaleString() }}</td>
                        <td class="num">{{ formatMoney(line.unit_cost, 2) }}</td>
                        <td class="num">{{ formatMoney(line.line_total, 2) }}</td>
                      </tr>
                    </tbody>
                  </table>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, onMounted, watch, computed } from 'vue'
import { api } from '../api'
import { useFilters } from '../composables/useFilters'
import { useI18n } from '../composables/useI18n'
import { formatCurrencyWithDecimals } from '../utils/currency'

export default {
  name: 'Orders',
  setup() {
    const { t, currentLocale, currentCurrency, translateProductName, translateCustomerName, translateWarehouse } = useI18n()

    const currencySymbol = computed(() => {
      return currentCurrency.value === 'JPY' ? '¥' : '$'
    })
    const loading = ref(true)
    const error = ref(null)
    const orders = ref([])

    // Use shared filters
    const {
      selectedPeriod,
      selectedLocation,
      selectedCategory,
      selectedStatus,
      getCurrentFilters
    } = useFilters()

    const loadOrders = async () => {
      try {
        loading.value = true
        const filters = getCurrentFilters()
        const fetchedOrders = await api.getOrders(filters)

        // Sort orders by order_date (earliest first)
        orders.value = fetchedOrders.sort((a, b) => {
          const dateA = new Date(a.order_date)
          const dateB = new Date(b.order_date)
          return dateA - dateB
        })
      } catch (err) {
        error.value = 'Failed to load orders: ' + err.message
      } finally {
        loading.value = false
      }
    }

    // Watch for filter changes and reload data
    watch([selectedPeriod, selectedLocation, selectedCategory, selectedStatus], () => {
      loadOrders()
    })

    const getOrdersByStatus = (status) => {
      return orders.value.filter(order => order.status === status)
    }

    const getOrderStatusClass = (status) => {
      const statusMap = {
        'Delivered': 'success',
        'Shipped': 'info',
        'Processing': 'warning',
        'Backordered': 'danger'
      }
      return statusMap[status] || 'info'
    }

    const formatDate = (dateString) => {
      const { currentLocale } = useI18n()
      const locale = currentLocale.value === 'ja' ? 'ja-JP' : 'en-US'
      return new Date(dateString).toLocaleDateString(locale, {
        year: 'numeric',
        month: 'short',
        day: 'numeric'
      })
    }

    // Restocking orders (not filtered by the global filter bar)
    const restockingOrders = ref([])
    const restockingLoading = ref(true)
    const restockingError = ref(null)
    const expandedOrders = ref(new Set())

    const loadRestockingOrders = async () => {
      try {
        restockingOrders.value = await api.getRestockingOrders()
      } catch (err) {
        restockingError.value = t('orders.submitted.loadError')
        console.error('Failed to load restocking orders:', err)
      } finally {
        restockingLoading.value = false
      }
    }

    const isExpanded = (orderNumber) => expandedOrders.value.has(orderNumber)

    // Replace the Set so the ref triggers reactivity
    const toggleExpanded = (orderNumber) => {
      const next = new Set(expandedOrders.value)
      if (next.has(orderNumber)) next.delete(orderNumber)
      else next.add(orderNumber)
      expandedOrders.value = next
    }

    const totalUnits = (order) => order.items.reduce((sum, i) => sum + i.quantity, 0)

    // Backend amounts are USD; converted to display currency here
    const formatMoney = (amount, decimals = 0) =>
      formatCurrencyWithDecimals(amount, currentCurrency.value, decimals)

    const formatSafeDate = (value) => {
      const date = new Date(value)
      if (isNaN(date.getTime())) return '-'
      return date.toLocaleDateString(currentLocale.value === 'ja' ? 'ja-JP' : 'en-US', {
        year: 'numeric',
        month: 'short',
        day: 'numeric'
      })
    }

    onMounted(() => {
      loadOrders()
      loadRestockingOrders()
    })

    return {
      restockingOrders,
      restockingLoading,
      restockingError,
      isExpanded,
      toggleExpanded,
      totalUnits,
      formatMoney,
      formatSafeDate,
      translateWarehouse,
      t,
      loading,
      error,
      orders,
      getOrdersByStatus,
      getOrderStatusClass,
      formatDate,
      currencySymbol,
      translateProductName,
      translateCustomerName
    }
  }
}
</script>

<style scoped>
.submitted-orders {
  margin-top: 1.25rem;
}

.section-description {
  margin-top: 0.25rem;
  font-size: 0.813rem;
  color: #64748b;
}

.empty-state {
  text-align: center;
  padding: 2rem;
  color: #64748b;
}

.num {
  text-align: right;
}

.expand-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  background: none;
  border: none;
  padding: 0;
  font: inherit;
  font-weight: 500;
  color: #3b82f6;
  cursor: pointer;
}

.expand-btn:hover {
  color: #2563eb;
  text-decoration: underline;
}

.chevron {
  width: 0;
  height: 0;
  border-left: 5px solid currentColor;
  border-top: 4px solid transparent;
  border-bottom: 4px solid transparent;
  transition: transform 0.2s;
}

.chevron.open {
  transform: rotate(90deg);
}

.line-items-row td {
  background: #f8fafc;
  padding: 0.75rem 1.5rem;
}

.line-items-table {
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}

/* Fixed table layout to prevent column shifting */
.orders-table {
  table-layout: fixed;
  width: 100%;
}

/* Column widths */
.col-order-number {
  width: 130px;
}

.col-customer {
  width: 180px;
}

.col-items {
  width: 200px;
}

.col-status {
  width: 130px;
}

.col-date {
  width: 140px;
}

.col-value {
  width: 120px;
}

/* Items details styling */
.items-details {
  position: relative;
}

.items-summary {
  cursor: pointer;
  color: #3b82f6;
  font-weight: 500;
  list-style: none;
  user-select: none;
  display: inline-block;
}

.items-summary::-webkit-details-marker {
  display: none;
}

.items-summary::before {
  content: '▶';
  display: inline-block;
  margin-right: 0.375rem;
  font-size: 0.75rem;
  transition: transform 0.2s;
}

.items-details[open] .items-summary::before {
  transform: rotate(90deg);
}

.items-summary:hover {
  color: #2563eb;
  text-decoration: underline;
}

/* Dropdown container */
.items-dropdown {
  position: absolute;
  top: 100%;
  left: 0;
  margin-top: 0.5rem;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1), 0 2px 4px -1px rgba(0, 0, 0, 0.06);
  padding: 0.75rem;
  z-index: 10;
  min-width: 300px;
  max-width: 400px;
}

.item-entry {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  padding: 0.5rem;
  border-bottom: 1px solid #f1f5f9;
}

.item-entry:last-child {
  border-bottom: none;
}

.item-name {
  font-size: 0.875rem;
  font-weight: 500;
  color: #0f172a;
}

.item-meta {
  font-size: 0.813rem;
  color: #64748b;
}
</style>
