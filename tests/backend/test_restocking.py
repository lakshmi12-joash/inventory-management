"""
Tests for restocking API endpoints (recommendations, lead times, orders).
"""
from datetime import datetime

import pytest

import main


@pytest.fixture(autouse=True)
def reset_restocking_orders():
    """Clear in-memory restocking orders so each test starts empty.

    Orders are module-level state in main.py and would otherwise leak
    between tests (and change the generated order numbers).
    """
    main.restocking_orders.clear()
    yield
    main.restocking_orders.clear()


def get_recommendations(client, budget):
    response = client.get(f"/api/restocking/recommendations?budget={budget}")
    assert response.status_code == 200
    return response.json()


def funded_lines(recommendations):
    return [
        {"sku": item["sku"], "quantity": item["recommended_quantity"]}
        for item in recommendations["items"]
        if item["recommended_quantity"] > 0
    ]


class TestRestockingRecommendations:
    """Test suite for GET /api/restocking/recommendations."""

    def test_get_recommendations_structure(self, client):
        """Test the recommendations response structure and field types."""
        data = get_recommendations(client, 20000)

        for field in ("budget", "total_cost", "remaining_budget", "full_restock_cost", "items"):
            assert field in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) > 0

        for item in data["items"]:
            assert isinstance(item["sku"], str)
            assert isinstance(item["item_name"], str)
            assert item["trend"].lower() in ["increasing", "stable", "decreasing"]
            assert isinstance(item["shortfall"], int)
            assert isinstance(item["recommended_quantity"], int)
            assert isinstance(item["unit_cost"], (int, float))
            assert item["shortfall"] > 0
            assert 0 <= item["recommended_quantity"] <= item["shortfall"]

    def test_recommendations_stay_within_budget(self, client):
        """Test that the total never exceeds the budget, across budgets."""
        for budget in (0, 1, 500, 12345.67, 20000, 50000):
            data = get_recommendations(client, budget)
            assert data["total_cost"] <= budget + 0.001
            assert abs(data["remaining_budget"] - (budget - data["total_cost"])) < 0.01

    def test_recommendations_line_total_calculation(self, client):
        """Test that line totals and the order total add up."""
        data = get_recommendations(client, 20000)

        for item in data["items"]:
            expected = item["recommended_quantity"] * item["unit_cost"]
            assert abs(item["line_total"] - expected) < 0.01

        assert abs(data["total_cost"] - sum(i["line_total"] for i in data["items"])) < 0.01

    def test_recommendations_zero_budget(self, client):
        """Test that a zero budget funds nothing."""
        data = get_recommendations(client, 0)
        assert data["total_cost"] == 0
        assert all(item["recommended_quantity"] == 0 for item in data["items"])

    def test_recommendations_full_budget_covers_all_shortfalls(self, client):
        """Test that a budget of full_restock_cost funds every shortfall."""
        full_cost = get_recommendations(client, 0)["full_restock_cost"]
        data = get_recommendations(client, full_cost)

        for item in data["items"]:
            assert item["recommended_quantity"] == item["shortfall"]
        assert abs(data["total_cost"] - full_cost) < 0.01
        assert abs(data["remaining_budget"]) < 0.01

    def test_recommendations_sorted_by_trend_priority(self, client):
        """Test that items are ordered increasing, then stable, then decreasing."""
        data = get_recommendations(client, 20000)
        rank = {"increasing": 0, "stable": 1, "decreasing": 2}
        ranks = [rank[item["trend"].lower()] for item in data["items"]]
        assert ranks == sorted(ranks)

    def test_recommendations_fund_higher_priority_first(self, client):
        """Test that lower-priority items get budget only after higher ones are full.

        Greedy allocation may still fund a cheap later item after a partial
        fill, so the rule checked here is: any item ranked above a funded item
        must itself be funded, either fully or as far as the budget allowed.
        """
        data = get_recommendations(client, 10000)
        items = data["items"]
        remaining_after = data["remaining_budget"]

        # Guard: the test only proves something if this budget partly fills an item.
        assert any(0 < i["recommended_quantity"] < i["shortfall"] for i in items)

        for i, item in enumerate(items):
            if item["recommended_quantity"] == item["shortfall"]:
                continue
            # This item is only partly funded, so even one more unit must not
            # fit in what's left; otherwise allocation stopped too early.
            assert item["unit_cost"] > remaining_after - 0.001
            # Items before it should all be completely filled.
            for earlier in items[:i]:
                assert earlier["recommended_quantity"] == earlier["shortfall"]
            break

    def test_recommendations_exclude_items_with_enough_stock(self, client):
        """Test that forecast items fully covered by stock are not recommended.

        PSU-501 has 420 units on hand against a forecast of 252.
        """
        data = get_recommendations(client, 20000)
        assert "PSU-501" not in [item["sku"] for item in data["items"]]

    def test_recommendations_current_stock_matches_inventory(self, client):
        """Test that current_stock is the SKU's total quantity across inventory."""
        inventory = client.get("/api/inventory").json()
        data = get_recommendations(client, 20000)

        for item in data["items"]:
            expected = sum(i["quantity_on_hand"] for i in inventory if i["sku"] == item["sku"])
            assert item["current_stock"] == expected

    def test_recommendations_negative_budget(self, client):
        """Test that a negative budget is rejected."""
        response = client.get("/api/restocking/recommendations?budget=-1")
        assert response.status_code == 422

    def test_recommendations_missing_budget(self, client):
        """Test that budget is a required parameter."""
        response = client.get("/api/restocking/recommendations")
        assert response.status_code == 422

    @pytest.mark.parametrize("budget", ["inf", "nan", "abc"])
    def test_recommendations_invalid_budget(self, client, budget):
        """Test that non-finite or non-numeric budgets are rejected, not a 500."""
        response = client.get(f"/api/restocking/recommendations?budget={budget}")
        assert response.status_code == 422


def make_forecast(sku, trend, current, forecasted, unit_cost):
    return {
        "id": sku, "item_sku": sku, "item_name": f"Item {sku}", "trend": trend,
        "current_demand": current, "forecasted_demand": forecasted,
        "period": "Next 30 days", "unit_cost": unit_cost,
    }


def make_inventory(sku, warehouse, quantity):
    return {"sku": sku, "warehouse": warehouse, "quantity_on_hand": quantity}


class TestRestockingAllocationLogic:
    """Deterministic tests of allocation rules using patched data.

    The real data files don't exercise these edge cases, so the module-level
    data in main.py is swapped out for small synthetic datasets.
    """

    def test_partial_fill_continues_to_cheaper_items(self, client, monkeypatch):
        """Test that leftover budget after a partial fill funds cheaper items."""
        monkeypatch.setattr(main, "inventory_items", [])
        monkeypatch.setattr(main, "demand_forecasts", [
            make_forecast("EXP-1", "increasing", 10, 20, 50.0),
            make_forecast("CHP-1", "stable", 10, 10, 1.0),
        ])
        # $120 buys 2 of EXP-1 ($100), with $20 left, which buys 10 of CHP-1.
        data = get_recommendations(client, 120)
        by_sku = {i["sku"]: i for i in data["items"]}
        assert by_sku["EXP-1"]["recommended_quantity"] == 2
        assert by_sku["CHP-1"]["recommended_quantity"] == 10
        assert data["total_cost"] == 110.0
        assert data["remaining_budget"] == 10.0

    def test_growth_rate_orders_items_within_trend(self, client, monkeypatch):
        """Test that faster-growing demand ranks first within the same trend."""
        monkeypatch.setattr(main, "inventory_items", [])
        monkeypatch.setattr(main, "demand_forecasts", [
            make_forecast("AAA-1", "increasing", 100, 110, 1.0),  # +10%
            make_forecast("ZZZ-1", "increasing", 100, 150, 1.0),  # +50%
            make_forecast("MMM-1", "increasing", 0, 5, 1.0),      # from zero
        ])
        data = get_recommendations(client, 0)
        assert [i["sku"] for i in data["items"]] == ["MMM-1", "ZZZ-1", "AAA-1"]

    def test_stock_summed_across_warehouses(self, client, monkeypatch):
        """Test that stock for a SKU is totalled across every warehouse."""
        monkeypatch.setattr(main, "inventory_items", [
            make_inventory("ABC-1", "San Francisco", 30),
            make_inventory("ABC-1", "Tokyo", 50),
        ])
        monkeypatch.setattr(main, "demand_forecasts", [
            make_forecast("ABC-1", "increasing", 80, 100, 1.0),
        ])
        item = get_recommendations(client, 0)["items"][0]
        assert item["current_stock"] == 80
        assert item["shortfall"] == 20

    def test_zero_cost_item_fully_funded(self, client, monkeypatch):
        """Test that a free item is fully recommended even with no budget."""
        monkeypatch.setattr(main, "inventory_items", [])
        monkeypatch.setattr(main, "demand_forecasts", [
            make_forecast("FREE-1", "stable", 10, 10, 0.0),
        ])
        item = get_recommendations(client, 0)["items"][0]
        assert item["recommended_quantity"] == 10

    def test_unknown_trend_sorts_last(self, client, monkeypatch):
        """Test that an unrecognised trend ranks after all known trends."""
        monkeypatch.setattr(main, "inventory_items", [])
        monkeypatch.setattr(main, "demand_forecasts", [
            make_forecast("ODD-1", "volatile", 10, 50, 1.0),
            make_forecast("DEC-1", "decreasing", 10, 5, 1.0),
        ])
        data = get_recommendations(client, 0)
        assert [i["sku"] for i in data["items"]] == ["DEC-1", "ODD-1"]

    def test_unit_cost_reported_as_charged(self, client, monkeypatch):
        """Test that sub-cent prices are reported at the rounded price charged."""
        monkeypatch.setattr(main, "inventory_items", [])
        monkeypatch.setattr(main, "demand_forecasts", [
            make_forecast("SUB-1", "stable", 10, 10, 6.754),
        ])
        item = get_recommendations(client, 1000)["items"][0]
        assert item["unit_cost"] == 6.75
        assert abs(item["line_total"] - item["recommended_quantity"] * item["unit_cost"]) < 0.001


class TestRestockingLeadTimes:
    """Test suite for GET /api/restocking/lead-times."""

    def test_get_lead_times(self, client):
        """Test that each warehouse has a positive lead time."""
        response = client.get("/api/restocking/lead-times")
        assert response.status_code == 200

        data = response.json()
        by_warehouse = {d["warehouse"]: d["lead_time_days"] for d in data}
        assert set(by_warehouse) == {"San Francisco", "London", "Tokyo"}
        assert all(isinstance(days, int) and days > 0 for days in by_warehouse.values())


class TestRestockingOrders:
    """Test suite for POST/GET /api/restocking/orders."""

    def test_get_restocking_orders_empty(self, client):
        """Test that there are no restocking orders initially."""
        response = client.get("/api/restocking/orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_restocking_order(self, client):
        """Test submitting the recommended order."""
        recs = get_recommendations(client, 20000)
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Tokyo",
            "budget": 20000,
            "items": funded_lines(recs),
        })
        assert response.status_code == 201

        order = response.json()
        assert order["id"] == "1"
        assert order["order_number"].startswith("RST-")
        assert order["order_number"].endswith("-0001")
        assert order["warehouse"] == "Tokyo"
        assert order["status"] == "Submitted"
        assert abs(order["total_cost"] - recs["total_cost"]) < 0.01
        assert len(order["items"]) == len(funded_lines(recs))

    def test_create_restocking_order_lead_time(self, client):
        """Test that lead time and expected delivery follow the warehouse."""
        lead_times = {
            d["warehouse"]: d["lead_time_days"]
            for d in client.get("/api/restocking/lead-times").json()
        }
        for warehouse, days in lead_times.items():
            response = client.post("/api/restocking/orders", json={
                "warehouse": warehouse,
                "budget": 1000,
                "items": [{"sku": "WDG-001", "quantity": 10}],
            })
            assert response.status_code == 201
            order = response.json()
            assert order["lead_time_days"] == days

            created = datetime.fromisoformat(order["created_date"])
            expected = datetime.fromisoformat(order["expected_delivery"])
            assert (expected - created).days == days

    def test_create_restocking_order_uses_server_prices(self, client):
        """Test that line prices come from the demand forecast."""
        forecasts = {f["item_sku"]: f for f in client.get("/api/demand").json()}
        response = client.post("/api/restocking/orders", json={
            "warehouse": "London",
            "budget": 5000,
            "items": [{"sku": "GSK-203", "quantity": 100}, {"sku": "WDG-001", "quantity": 20}],
        })
        assert response.status_code == 201

        order = response.json()
        for line in order["items"]:
            assert line["unit_cost"] == forecasts[line["sku"]]["unit_cost"]
            assert line["item_name"] == forecasts[line["sku"]]["item_name"]
            assert abs(line["line_total"] - line["quantity"] * line["unit_cost"]) < 0.01
        assert abs(order["total_cost"] - sum(l["line_total"] for l in order["items"])) < 0.01

    def test_restocking_orders_listed_newest_first(self, client):
        """Test that submitted orders appear in the list, newest first."""
        for warehouse in ("San Francisco", "London"):
            client.post("/api/restocking/orders", json={
                "warehouse": warehouse,
                "budget": 1000,
                "items": [{"sku": "WDG-001", "quantity": 1}],
            })

        data = client.get("/api/restocking/orders").json()
        assert [o["id"] for o in data] == ["2", "1"]
        assert data[0]["warehouse"] == "London"

    def test_create_restocking_order_over_budget(self, client):
        """Test that an order costing more than the budget is rejected."""
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Tokyo",
            "budget": 10,
            "items": [{"sku": "WDG-001", "quantity": 5}],
        })
        assert response.status_code == 400
        assert "exceeds budget" in response.json()["detail"]
        assert client.get("/api/restocking/orders").json() == []

    def test_create_restocking_order_exactly_at_budget(self, client):
        """Test that an order exactly equal to the budget is accepted."""
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Tokyo",
            "budget": 94.95,
            "items": [{"sku": "PSU-501", "quantity": 5}],
        })
        assert response.status_code == 201
        assert response.json()["total_cost"] == 94.95

    def test_exact_budget_survives_float_rounding(self, client, monkeypatch):
        """Test a budget whose cents value float math puts just below a whole cent.

        0.29 * 100 is 28.999999999999996, so a plain floor would turn a $0.29
        budget into 28 cents and reject a $0.29 order.
        """
        assert 0.29 * 100 < 29
        monkeypatch.setattr(main, "demand_forecasts", [
            make_forecast("CNT-1", "stable", 10, 10, 0.29),
        ])
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Tokyo",
            "budget": 0.29,
            "items": [{"sku": "CNT-1", "quantity": 1}],
        })
        assert response.status_code == 201

    def test_create_restocking_order_one_cent_over_budget(self, client):
        """Test that an order one cent over the budget is rejected."""
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Tokyo",
            "budget": 94.94,
            "items": [{"sku": "PSU-501", "quantity": 5}],
        })
        assert response.status_code == 400

    def test_failed_order_does_not_consume_order_number(self, client):
        """Test that a rejected order leaves the order numbering unchanged."""
        client.post("/api/restocking/orders", json={
            "warehouse": "Berlin",
            "budget": 1000,
            "items": [{"sku": "WDG-001", "quantity": 1}],
        })
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Tokyo",
            "budget": 1000,
            "items": [{"sku": "WDG-001", "quantity": 1}],
        })
        assert response.json()["id"] == "1"

    def test_create_restocking_order_infinite_budget(self, client):
        """Test that an infinite budget is rejected rather than crashing."""
        response = client.post(
            "/api/restocking/orders",
            content='{"warehouse": "Tokyo", "budget": 1e999, "items": [{"sku": "WDG-001", "quantity": 1}]}',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422

    def test_create_restocking_order_unknown_warehouse(self, client):
        """Test that an unknown warehouse is rejected."""
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Berlin",
            "budget": 1000,
            "items": [{"sku": "WDG-001", "quantity": 1}],
        })
        assert response.status_code == 400
        assert "warehouse" in response.json()["detail"].lower()

    def test_create_restocking_order_unknown_sku(self, client):
        """Test that a SKU outside the demand forecast is rejected."""
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Tokyo",
            "budget": 1000,
            "items": [{"sku": "NOPE-999", "quantity": 1}],
        })
        assert response.status_code == 400
        assert "NOPE-999" in response.json()["detail"]

    def test_create_restocking_order_duplicate_sku(self, client):
        """Test that the same SKU listed twice is rejected."""
        response = client.post("/api/restocking/orders", json={
            "warehouse": "Tokyo",
            "budget": 1000,
            "items": [{"sku": "WDG-001", "quantity": 1}, {"sku": "WDG-001", "quantity": 2}],
        })
        assert response.status_code == 400

    @pytest.mark.parametrize("payload", [
        {"warehouse": "Tokyo", "budget": 1000, "items": []},
        {"warehouse": "Tokyo", "budget": 1000, "items": [{"sku": "WDG-001", "quantity": 0}]},
        {"warehouse": "Tokyo", "budget": 1000, "items": [{"sku": "WDG-001", "quantity": -5}]},
        {"warehouse": "Tokyo", "budget": -1, "items": [{"sku": "WDG-001", "quantity": 1}]},
        {"warehouse": "Tokyo", "items": [{"sku": "WDG-001", "quantity": 1}]},
    ])
    def test_create_restocking_order_invalid_payload(self, client, payload):
        """Test that malformed payloads fail validation."""
        response = client.post("/api/restocking/orders", json=payload)
        assert response.status_code == 422


class TestDemandForecastUnitCost:
    """Test that demand forecasts carry a unit cost for restocking."""

    def test_demand_forecasts_have_unit_cost(self, client):
        """Test that every forecast has a positive numeric unit_cost."""
        data = client.get("/api/demand").json()
        for forecast in data:
            assert isinstance(forecast["unit_cost"], (int, float))
            assert forecast["unit_cost"] > 0
