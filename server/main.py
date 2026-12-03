import math
import threading
from datetime import datetime, timedelta
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from typing import List, Optional
from pydantic import BaseModel, Field
from mock_data import inventory_items, orders, demand_forecasts, backlog_items, spending_summary, monthly_spending, category_spending, recent_transactions, purchase_orders

app = FastAPI(title="Factory Inventory Management System")

def _json_safe(value):
    """Replace inf/nan floats, which JSON can't encode, with their string form."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Return FastAPI's usual 422 body, made safe for non-finite inputs.

    Python's JSON parser reads a number like 1e999 as inf. FastAPI echoes the
    rejected input back in the 422 body, and encoding inf would fail and turn
    the validation error into a 500.
    """
    return JSONResponse(status_code=422, content={"detail": _json_safe(jsonable_encoder(exc.errors()))})

# Quarter mapping for date filtering
QUARTER_MAP = {
    'Q1-2025': ['2025-01', '2025-02', '2025-03'],
    'Q2-2025': ['2025-04', '2025-05', '2025-06'],
    'Q3-2025': ['2025-07', '2025-08', '2025-09'],
    'Q4-2025': ['2025-10', '2025-11', '2025-12']
}

def filter_by_month(items: list, month: Optional[str]) -> list:
    """Filter items by month/quarter based on order_date field"""
    if not month or month == 'all':
        return items

    if month.startswith('Q'):
        # Handle quarters
        if month in QUARTER_MAP:
            months = QUARTER_MAP[month]
            return [item for item in items if any(m in item.get('order_date', '') for m in months)]
    else:
        # Direct month match
        return [item for item in items if month in item.get('order_date', '')]

    return items

def apply_filters(items: list, warehouse: Optional[str] = None, category: Optional[str] = None,
                 status: Optional[str] = None) -> list:
    """Apply common filters to a list of items"""
    filtered = items

    if warehouse and warehouse != 'all':
        filtered = [item for item in filtered if item.get('warehouse') == warehouse]

    if category and category != 'all':
        filtered = [item for item in filtered if item.get('category', '').lower() == category.lower()]

    if status and status != 'all':
        filtered = [item for item in filtered if item.get('status', '').lower() == status.lower()]

    return filtered

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Data models
class InventoryItem(BaseModel):
    id: str
    sku: str
    name: str
    category: str
    warehouse: str
    quantity_on_hand: int
    reorder_point: int
    unit_cost: float
    location: str
    last_updated: str

class Order(BaseModel):
    id: str
    order_number: str
    customer: str
    items: List[dict]
    status: str
    order_date: str
    expected_delivery: str
    total_value: float
    actual_delivery: Optional[str] = None
    warehouse: Optional[str] = None
    category: Optional[str] = None

class DemandForecast(BaseModel):
    id: str
    item_sku: str
    item_name: str
    current_demand: int
    forecasted_demand: int
    trend: str
    period: str
    unit_cost: float

class BacklogItem(BaseModel):
    id: str
    order_id: str
    item_sku: str
    item_name: str
    quantity_needed: int
    quantity_available: int
    days_delayed: int
    priority: str
    has_purchase_order: Optional[bool] = False
    # The dashboard keys its "Create PO" / "View PO" button off this id.
    purchase_order_id: Optional[str] = None

class PurchaseOrder(BaseModel):
    id: str
    backlog_item_id: str
    supplier_name: str
    quantity: int
    unit_cost: float
    expected_delivery_date: str
    status: str
    created_date: str
    notes: Optional[str] = None

class CreatePurchaseOrderRequest(BaseModel):
    backlog_item_id: str
    supplier_name: str = Field(min_length=1)
    quantity: int = Field(gt=0)
    unit_cost: float = Field(gt=0, allow_inf_nan=False)
    expected_delivery_date: str
    notes: Optional[str] = None

class Task(BaseModel):
    id: str
    title: str
    priority: str
    # camelCase to match the shape of the mock tasks the client merges these with.
    dueDate: str
    status: str

class CreateTaskRequest(BaseModel):
    title: str = Field(min_length=1)
    priority: str = Field(pattern='^(high|medium|low)$')
    dueDate: str

class RestockingRecommendation(BaseModel):
    sku: str
    item_name: str
    trend: str
    current_demand: int
    forecasted_demand: int
    current_stock: int
    shortfall: int
    unit_cost: float
    recommended_quantity: int
    line_total: float

class RestockingRecommendationsResponse(BaseModel):
    budget: float
    total_cost: float
    remaining_budget: float
    full_restock_cost: float
    items: List[RestockingRecommendation]

class WarehouseLeadTime(BaseModel):
    warehouse: str
    lead_time_days: int

class RestockingOrderLineRequest(BaseModel):
    sku: str
    quantity: int = Field(gt=0)

class CreateRestockingOrderRequest(BaseModel):
    warehouse: str
    # allow_inf_nan=False: an infinite budget would overflow the cents conversion.
    budget: float = Field(ge=0, allow_inf_nan=False)
    items: List[RestockingOrderLineRequest] = Field(min_length=1)

class RestockingOrderLine(BaseModel):
    sku: str
    item_name: str
    quantity: int
    unit_cost: float
    line_total: float

class RestockingOrder(BaseModel):
    id: str
    order_number: str
    warehouse: str
    items: List[RestockingOrderLine]
    total_cost: float
    budget: float
    status: str
    created_date: str
    lead_time_days: int
    expected_delivery: str

# Restocking configuration and state

# Delivery lead time in days for a restocking order, by destination warehouse.
WAREHOUSE_LEAD_TIMES = {
    'San Francisco': 5,
    'London': 10,
    'Tokyo': 14,
}

# Budget is spent on 'increasing' items first, then 'stable', then 'decreasing'.
TREND_PRIORITY = {'increasing': 0, 'stable': 1, 'decreasing': 2}

# Submitted restocking orders live in memory, like the rest of the app's data,
# so they are lost when the server restarts. FastAPI runs sync endpoints in a
# thread pool, so the lock keeps concurrent POSTs from getting the same id.
restocking_orders: list = []
_restocking_lock = threading.Lock()

def _to_cents(amount: float) -> int:
    """Convert dollars to integer cents so budget math has no float drift."""
    return int(round(amount * 100))

def _budget_to_cents(budget: float) -> int:
    """Convert a budget to cents, rounding down so a spend can never exceed it.

    The small epsilon keeps budgets like 20.25, which is stored as
    2024.9999... after multiplying by 100, from losing a cent.
    """
    return math.floor(budget * 100 + 1e-6)

def build_restocking_candidates() -> list:
    """Forecast items whose forecasted demand exceeds stock on hand, in fill order."""
    # A SKU can be stocked in several warehouses, so total it across all of them.
    stock_by_sku = {}
    for item in inventory_items:
        stock_by_sku[item['sku']] = stock_by_sku.get(item['sku'], 0) + item['quantity_on_hand']

    candidates = []
    for forecast in demand_forecasts:
        # Most forecast SKUs aren't in inventory.json; treat those as zero stock,
        # so the whole forecasted demand counts as shortfall.
        current_stock = stock_by_sku.get(forecast['item_sku'], 0)
        shortfall = max(forecast['forecasted_demand'] - current_stock, 0)
        if shortfall == 0:
            continue
        current = forecast['current_demand']
        if current:
            growth_rate = (forecast['forecasted_demand'] - current) / current
        else:
            # Demand appearing from nothing is treated as the fastest possible growth.
            growth_rate = math.inf if forecast['forecasted_demand'] > 0 else 0.0
        candidates.append({
            'sku': forecast['item_sku'],
            'item_name': forecast['item_name'],
            'trend': forecast['trend'],
            'current_demand': current,
            'forecasted_demand': forecast['forecasted_demand'],
            'current_stock': current_stock,
            'shortfall': shortfall,
            # Report the cent-rounded price actually charged, so line totals
            # always equal quantity * unit_cost.
            'unit_cost': _to_cents(forecast['unit_cost']) / 100,
            'growth_rate': growth_rate,
        })

    # Within the same trend, fastest-growing demand goes first. SKU breaks ties
    # so the order is deterministic. Unknown trends sort after all known ones.
    candidates.sort(key=lambda c: (
        TREND_PRIORITY.get(c['trend'].lower(), len(TREND_PRIORITY)),
        -c['growth_rate'],
        c['sku'],
    ))
    return candidates

def allocate_restocking_budget(candidates: list, budget: float) -> list:
    """Greedily fund each candidate's shortfall in priority order."""
    remaining = _budget_to_cents(budget)
    allocations = []
    for c in candidates:
        cost = _to_cents(c['unit_cost'])
        if cost <= 0:
            # Free items cost nothing, so they are always fully funded.
            quantity = c['shortfall']
        else:
            # An item may be only partly funded when the budget runs short. Keep
            # going afterwards: a cheaper, lower-priority item may still fit.
            quantity = min(c['shortfall'], remaining // cost)
        remaining -= quantity * cost
        allocations.append({
            **{k: v for k, v in c.items() if k != 'growth_rate'},
            'recommended_quantity': quantity,
            'line_total': quantity * cost / 100,
        })
    return allocations

# API endpoints
@app.get("/")
def root():
    return {"message": "Factory Inventory Management System API", "version": "1.0.0"}

@app.get("/api/inventory", response_model=List[InventoryItem])
def get_inventory(
    warehouse: Optional[str] = None,
    category: Optional[str] = None
):
    """Get all inventory items with optional filtering"""
    return apply_filters(inventory_items, warehouse, category)

@app.get("/api/inventory/{item_id}", response_model=InventoryItem)
def get_inventory_item(item_id: str):
    """Get a specific inventory item"""
    item = next((item for item in inventory_items if item["id"] == item_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.get("/api/orders", response_model=List[Order])
def get_orders(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get all orders with optional filtering"""
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)
    return filtered_orders

@app.get("/api/orders/{order_id}", response_model=Order)
def get_order(order_id: str):
    """Get a specific order"""
    order = next((order for order in orders if order["id"] == order_id), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.get("/api/demand", response_model=List[DemandForecast])
def get_demand_forecasts():
    """Get demand forecasts"""
    return demand_forecasts

@app.get("/api/backlog", response_model=List[BacklogItem])
def get_backlog():
    """Get backlog items with purchase order status"""
    # Add has_purchase_order flag to each backlog item
    po_by_backlog = {po["backlog_item_id"]: po["id"] for po in purchase_orders}
    result = []
    for item in backlog_items:
        item_dict = dict(item)
        item_dict["purchase_order_id"] = po_by_backlog.get(item["id"])
        item_dict["has_purchase_order"] = item_dict["purchase_order_id"] is not None
        result.append(item_dict)
    return result

@app.get("/api/dashboard/summary")
def get_dashboard_summary(
    warehouse: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    month: Optional[str] = None
):
    """Get summary statistics for dashboard with optional filtering"""
    # Filter inventory
    filtered_inventory = apply_filters(inventory_items, warehouse, category)

    # Filter orders
    filtered_orders = apply_filters(orders, warehouse, category, status)
    filtered_orders = filter_by_month(filtered_orders, month)

    total_inventory_value = sum(item["quantity_on_hand"] * item["unit_cost"] for item in filtered_inventory)
    low_stock_items = len([item for item in filtered_inventory if item["quantity_on_hand"] <= item["reorder_point"]])
    pending_orders = len([order for order in filtered_orders if order["status"] in ["Processing", "Backordered"]])
    total_backlog_items = len(backlog_items)

    return {
        "total_inventory_value": round(total_inventory_value, 2),
        "low_stock_items": low_stock_items,
        "pending_orders": pending_orders,
        "total_backlog_items": total_backlog_items,
        "total_orders_value": sum(order["total_value"] for order in filtered_orders)
    }

@app.get("/api/spending/summary")
def get_spending_summary():
    """Get spending summary statistics"""
    return spending_summary

@app.get("/api/spending/monthly")
def get_monthly_spending():
    """Get monthly spending breakdown"""
    return monthly_spending

@app.get("/api/spending/categories")
def get_category_spending():
    """Get spending by category"""
    return category_spending

@app.get("/api/spending/transactions")
def get_recent_transactions():
    """Get recent transactions"""
    return recent_transactions

@app.get("/api/reports/quarterly")
def get_quarterly_reports():
    """Get quarterly performance reports"""
    # Calculate quarterly statistics from orders
    quarters = {}

    for order in orders:
        order_date = order.get('order_date', '')
        # Determine quarter
        if '2025-01' in order_date or '2025-02' in order_date or '2025-03' in order_date:
            quarter = 'Q1-2025'
        elif '2025-04' in order_date or '2025-05' in order_date or '2025-06' in order_date:
            quarter = 'Q2-2025'
        elif '2025-07' in order_date or '2025-08' in order_date or '2025-09' in order_date:
            quarter = 'Q3-2025'
        elif '2025-10' in order_date or '2025-11' in order_date or '2025-12' in order_date:
            quarter = 'Q4-2025'
        else:
            continue

        if quarter not in quarters:
            quarters[quarter] = {
                'quarter': quarter,
                'total_orders': 0,
                'total_revenue': 0,
                'delivered_orders': 0,
                'avg_order_value': 0
            }

        quarters[quarter]['total_orders'] += 1
        quarters[quarter]['total_revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            quarters[quarter]['delivered_orders'] += 1

    # Calculate averages and fulfillment rate
    result = []
    for q, data in quarters.items():
        if data['total_orders'] > 0:
            data['avg_order_value'] = round(data['total_revenue'] / data['total_orders'], 2)
            data['fulfillment_rate'] = round((data['delivered_orders'] / data['total_orders']) * 100, 1)
        result.append(data)

    # Sort by quarter
    result.sort(key=lambda x: x['quarter'])
    return result

@app.get("/api/reports/monthly-trends")
def get_monthly_trends():
    """Get month-over-month trends"""
    months = {}

    for order in orders:
        order_date = order.get('order_date', '')
        if not order_date:
            continue

        # Extract month (format: YYYY-MM-DD)
        month = order_date[:7]  # Gets YYYY-MM

        if month not in months:
            months[month] = {
                'month': month,
                'order_count': 0,
                'revenue': 0,
                'delivered_count': 0
            }

        months[month]['order_count'] += 1
        months[month]['revenue'] += order.get('total_value', 0)
        if order.get('status') == 'Delivered':
            months[month]['delivered_count'] += 1

    # Convert to list and sort
    result = list(months.values())
    result.sort(key=lambda x: x['month'])
    return result

@app.get("/api/restocking/recommendations", response_model=RestockingRecommendationsResponse)
def get_restocking_recommendations(budget: float = Query(..., ge=0, allow_inf_nan=False)):
    """Recommend restocking quantities from the demand forecast within a budget."""
    candidates = build_restocking_candidates()
    items = allocate_restocking_budget(candidates, budget)
    total_cents = sum(_to_cents(i['line_total']) for i in items)
    full_cents = sum(c['shortfall'] * _to_cents(c['unit_cost']) for c in candidates)
    return {
        "budget": budget,
        "total_cost": total_cents / 100,
        "remaining_budget": (_budget_to_cents(budget) - total_cents) / 100,
        # Cost to cover every shortfall; spending more than this buys nothing extra.
        "full_restock_cost": full_cents / 100,
        "items": items,
    }

@app.get("/api/restocking/lead-times", response_model=List[WarehouseLeadTime])
def get_restocking_lead_times():
    """Get delivery lead time for each destination warehouse."""
    return [{"warehouse": w, "lead_time_days": d} for w, d in WAREHOUSE_LEAD_TIMES.items()]

@app.get("/api/restocking/orders", response_model=List[RestockingOrder])
def get_restocking_orders():
    """Get submitted restocking orders, newest first."""
    return list(reversed(restocking_orders))

@app.post("/api/restocking/orders", response_model=RestockingOrder, status_code=201)
def create_restocking_order(request: CreateRestockingOrderRequest):
    """Submit a restocking order. Prices come from the server, not the client."""
    if request.warehouse not in WAREHOUSE_LEAD_TIMES:
        raise HTTPException(status_code=400, detail=f"Unknown warehouse: {request.warehouse}")

    forecasts_by_sku = {f['item_sku']: f for f in demand_forecasts}
    seen_skus = set()
    lines = []
    total_cents = 0
    for line in request.items:
        forecast = forecasts_by_sku.get(line.sku)
        if not forecast:
            raise HTTPException(status_code=400, detail=f"SKU {line.sku} is not in the demand forecast")
        if line.sku in seen_skus:
            raise HTTPException(status_code=400, detail=f"SKU {line.sku} appears more than once")
        seen_skus.add(line.sku)
        unit_cents = _to_cents(forecast['unit_cost'])
        line_cents = line.quantity * unit_cents
        total_cents += line_cents
        lines.append({
            "sku": line.sku,
            "item_name": forecast['item_name'],
            "quantity": line.quantity,
            "unit_cost": unit_cents / 100,
            "line_total": line_cents / 100,
        })

    # Quantities are not capped at the recommendation: the user may order any
    # forecast item, as long as the order fits the budget.
    if total_cents > _budget_to_cents(request.budget):
        raise HTTPException(
            status_code=400,
            detail=f"Order total ${total_cents / 100:,.2f} exceeds budget ${request.budget:,.2f}",
        )

    lead_time = WAREHOUSE_LEAD_TIMES[request.warehouse]
    with _restocking_lock:
        # Timestamp inside the lock so order ids and created dates stay in step.
        created = datetime.now().replace(microsecond=0)
        number = len(restocking_orders) + 1
        order = {
            "id": str(number),
            "order_number": f"RST-{created.year}-{number:04d}",
            "warehouse": request.warehouse,
            "items": lines,
            "total_cost": total_cents / 100,
            "budget": request.budget,
            "status": "Submitted",
            "created_date": created.isoformat(),
            "lead_time_days": lead_time,
            "expected_delivery": (created + timedelta(days=lead_time)).isoformat(),
        }
        restocking_orders.append(order)
    return order

# Purchase orders for backlog (shortage) items. They start from
# purchase_orders.json and new ones are kept in memory only.
_purchase_order_lock = threading.Lock()

@app.post("/api/purchase-orders", response_model=PurchaseOrder, status_code=201)
def create_purchase_order(request: CreatePurchaseOrderRequest):
    """Create a purchase order for a backlog item (one PO per item)."""
    if not any(item["id"] == request.backlog_item_id for item in backlog_items):
        raise HTTPException(status_code=404, detail=f"Backlog item {request.backlog_item_id} not found")
    try:
        datetime.strptime(request.expected_delivery_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="expected_delivery_date must be YYYY-MM-DD")

    with _purchase_order_lock:
        # Check-then-append under the lock so two concurrent requests
        # cannot both create a PO for the same backlog item.
        if any(po["backlog_item_id"] == request.backlog_item_id for po in purchase_orders):
            raise HTTPException(status_code=409, detail=f"Backlog item {request.backlog_item_id} already has a purchase order")
        created = datetime.now().replace(microsecond=0)
        po = {
            "id": f"PO-{created.year}-{len(purchase_orders) + 1:04d}",
            **request.model_dump(),
            "status": "Pending",
            "created_date": created.isoformat(),
        }
        purchase_orders.append(po)
    return po

@app.get("/api/purchase-orders/{backlog_item_id}", response_model=PurchaseOrder)
def get_purchase_order_by_backlog_item(backlog_item_id: str):
    """Get the purchase order created for a backlog item."""
    for po in purchase_orders:
        if po["backlog_item_id"] == backlog_item_id:
            return po
    raise HTTPException(status_code=404, detail=f"No purchase order for backlog item {backlog_item_id}")

# User tasks created from the profile menu, kept in memory. Ids are prefixed
# strings so they never collide with the client's numeric mock task ids.
tasks: list = []
_task_lock = threading.Lock()
_next_task_number = 1

def _find_task(task_id: str) -> dict:
    for task in tasks:
        if task["id"] == task_id:
            return task
    raise HTTPException(status_code=404, detail=f"Task {task_id} not found")

@app.get("/api/tasks", response_model=List[Task])
def get_tasks():
    """Get tasks, newest first (the client prepends new ones)."""
    return list(reversed(tasks))

@app.post("/api/tasks", response_model=Task, status_code=201)
def create_task(request: CreateTaskRequest):
    global _next_task_number
    with _task_lock:
        # A counter, not len(tasks), so ids are not reused after a delete.
        task = {"id": f"task-{_next_task_number}", **request.model_dump(), "status": "pending"}
        _next_task_number += 1
        tasks.append(task)
    return task

@app.patch("/api/tasks/{task_id}", response_model=Task)
def toggle_task(task_id: str):
    """Toggle a task between pending and completed."""
    with _task_lock:
        task = _find_task(task_id)
        task["status"] = "completed" if task["status"] == "pending" else "pending"
    return task

@app.delete("/api/tasks/{task_id}", response_model=Task)
def delete_task(task_id: str):
    with _task_lock:
        task = _find_task(task_id)
        tasks.remove(task)
    return task

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
