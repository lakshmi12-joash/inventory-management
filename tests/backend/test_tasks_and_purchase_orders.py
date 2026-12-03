"""
Tests for task and purchase order API endpoints.
"""
import pytest

import main


@pytest.fixture(autouse=True)
def reset_state():
    """Restore in-memory tasks and purchase orders around each test.

    Both are module-level lists in main.py; purchase_orders also holds the
    seed data from purchase_orders.json, so snapshot and restore it rather
    than clearing it.
    """
    saved_pos = list(main.purchase_orders)
    main.tasks.clear()
    main._next_task_number = 1
    yield
    main.tasks.clear()
    main._next_task_number = 1
    main.purchase_orders[:] = saved_pos


def valid_po(backlog_item_id="1", **overrides):
    payload = {
        "backlog_item_id": backlog_item_id,
        "supplier_name": "Acme Supply",
        "quantity": 350,
        "unit_cost": 12.5,
        "expected_delivery_date": "2025-12-15",
        "notes": "Rush",
    }
    payload.update(overrides)
    return payload


class TestTaskEndpoints:
    """Test suite for task endpoints."""

    def test_get_all_tasks_empty(self, client):
        """Test that there are no API tasks initially."""
        response = client.get("/api/tasks")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_task(self, client):
        """Test creating a task returns it as pending with a string id."""
        response = client.post("/api/tasks", json={
            "title": "Check stock", "priority": "high", "dueDate": "2025-12-10",
        })
        assert response.status_code == 201
        task = response.json()
        assert task["id"] == "task-1"
        assert task["title"] == "Check stock"
        assert task["priority"] == "high"
        assert task["dueDate"] == "2025-12-10"
        assert task["status"] == "pending"

    def test_tasks_listed_newest_first(self, client):
        """Test that created tasks are listed newest first."""
        for title in ("First", "Second"):
            client.post("/api/tasks", json={"title": title, "priority": "low", "dueDate": "2025-12-10"})
        titles = [t["title"] for t in client.get("/api/tasks").json()]
        assert titles == ["Second", "First"]

    def test_create_task_invalid_priority(self, client):
        """Test that an unknown priority is rejected."""
        response = client.post("/api/tasks", json={"title": "X", "priority": "urgent", "dueDate": "2025-12-10"})
        assert response.status_code == 422

    def test_create_task_empty_title(self, client):
        """Test that an empty title is rejected."""
        response = client.post("/api/tasks", json={"title": "", "priority": "low", "dueDate": "2025-12-10"})
        assert response.status_code == 422

    def test_toggle_task(self, client):
        """Test toggling a task to completed and back."""
        task_id = client.post("/api/tasks", json={"title": "T", "priority": "low", "dueDate": "2025-12-10"}).json()["id"]
        assert client.patch(f"/api/tasks/{task_id}").json()["status"] == "completed"
        assert client.patch(f"/api/tasks/{task_id}").json()["status"] == "pending"

    def test_delete_task(self, client):
        """Test deleting a task removes it."""
        task_id = client.post("/api/tasks", json={"title": "T", "priority": "low", "dueDate": "2025-12-10"}).json()["id"]
        assert client.delete(f"/api/tasks/{task_id}").status_code == 200
        assert client.get("/api/tasks").json() == []

    def test_task_ids_not_reused_after_delete(self, client):
        """Test that a deleted task's id is not handed out again."""
        body = {"title": "T", "priority": "low", "dueDate": "2025-12-10"}
        first = client.post("/api/tasks", json=body).json()["id"]
        client.delete(f"/api/tasks/{first}")
        second = client.post("/api/tasks", json=body).json()["id"]
        assert second != first

    def test_toggle_nonexistent_task(self, client):
        """Test toggling a task that doesn't exist."""
        response = client.patch("/api/tasks/task-999")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_delete_nonexistent_task(self, client):
        """Test deleting a task that doesn't exist."""
        response = client.delete("/api/tasks/task-999")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()


class TestPurchaseOrderEndpoints:
    """Test suite for purchase order endpoints."""

    def test_create_purchase_order(self, client):
        """Test creating a PO for a backlog item."""
        response = client.post("/api/purchase-orders", json=valid_po())
        assert response.status_code == 201
        po = response.json()
        assert po["id"].startswith("PO-")
        assert po["backlog_item_id"] == "1"
        assert po["supplier_name"] == "Acme Supply"
        assert po["quantity"] == 350
        assert abs(po["unit_cost"] - 12.5) < 0.01
        assert po["expected_delivery_date"] == "2025-12-15"
        assert po["status"] == "Pending"
        assert "T" in po["created_date"]

    def test_get_purchase_order_by_backlog_item(self, client):
        """Test fetching a created PO by its backlog item id."""
        created = client.post("/api/purchase-orders", json=valid_po()).json()
        response = client.get("/api/purchase-orders/1")
        assert response.status_code == 200
        assert response.json() == created

    def test_backlog_reports_purchase_order(self, client):
        """Test that the backlog shows the PO id once one exists."""
        before = {i["id"]: i for i in client.get("/api/backlog").json()}
        assert before["1"]["purchase_order_id"] is None
        assert before["1"]["has_purchase_order"] is False

        po_id = client.post("/api/purchase-orders", json=valid_po()).json()["id"]

        after = {i["id"]: i for i in client.get("/api/backlog").json()}
        assert after["1"]["purchase_order_id"] == po_id
        assert after["1"]["has_purchase_order"] is True

    def test_duplicate_purchase_order_rejected(self, client):
        """Test that a second PO for the same backlog item is rejected."""
        client.post("/api/purchase-orders", json=valid_po())
        response = client.post("/api/purchase-orders", json=valid_po())
        assert response.status_code == 409

    def test_purchase_order_unknown_backlog_item(self, client):
        """Test creating a PO for a backlog item that doesn't exist."""
        response = client.post("/api/purchase-orders", json=valid_po("nonexistent-999"))
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_purchase_order_invalid_date(self, client):
        """Test that a malformed delivery date is rejected."""
        response = client.post("/api/purchase-orders", json=valid_po(expected_delivery_date="15/12/2025"))
        assert response.status_code == 400

    @pytest.mark.parametrize("field,value", [
        ("quantity", 0),
        ("unit_cost", 0),
        ("supplier_name", ""),
    ])
    def test_purchase_order_invalid_fields(self, client, field, value):
        """Test that non-positive amounts and an empty supplier are rejected."""
        response = client.post("/api/purchase-orders", json=valid_po(**{field: value}))
        assert response.status_code == 422

    def test_get_nonexistent_purchase_order(self, client):
        """Test fetching a PO for a backlog item that has none."""
        response = client.get("/api/purchase-orders/nonexistent-999")
        assert response.status_code == 404


class TestDataEncoding:
    """Test that JSON data is decoded as UTF-8."""

    def test_non_ascii_item_name(self, client):
        """Test that '±' in PSU-504's name is not mojibake."""
        items = {i["sku"]: i for i in client.get("/api/inventory").json()}
        assert "±15V" in items["PSU-504"]["name"]
        assert "Â" not in items["PSU-504"]["name"]
