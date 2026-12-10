"""Dated XLSX observations; no API calls, persisted uploads or coverage claims."""
from datetime import timedelta


METRICS = ("revenue", "units", "orders", "price", "adsRevenue", "investment",
           "roas", "tacos", "visits", "cancelledOrders")


def attach_history(sales, observations, start, end, *, order_ids_available=False):
    if start is None or end is None or end < start:
        return
    previous_start = end - timedelta(days=13)
    current_start = end - timedelta(days=6)
    for code, item in sales.items():
        days = observations.get(code, {})
        series = []
        cursor = start
        while cursor <= end:
            found = days.get(cursor, {})
            revenue_ok = found.get("revenue_ok", True)
            orders_ok = order_ids_available and found.get("orders_ok", True)
            units = found.get("units", 0)
            revenue = found.get("revenue", 0)
            series.append({
                "date": cursor.isoformat(), "units": units,
                "orders": len(found.get("orders", ())) if orders_ok else None,
                "revenue": revenue if revenue_ok else None,
                "price": revenue / units if units and revenue_ok else None,
                "partial": True, "salesPresent": True, "adsPresent": False,
                "source": "offline_xlsx_observation",
                "availableMetrics": {name: valid for name, valid in (
                    ("revenue", revenue_ok), ("units", True), ("orders", orders_ok),
                    ("price", revenue_ok and units > 0))},
            })
            for name in METRICS:
                series[-1]["availableMetrics"].setdefault(name, False)
            cursor += timedelta(days=1)
        # Count a sale once per listing/week, including split rows/variations.
        enough_days = start <= previous_start
        weekly = []
        for lower, upper in ((previous_start, current_start - timedelta(days=1)), (current_start, end)):
            selected = [value for date, value in days.items() if lower <= date <= upper]
            complete = order_ids_available and enough_days and all(day["orders_ok"] for day in selected)
            orders = set().union(*(day["orders"] for day in selected)) if selected else set()
            weekly.append(len(orders) if complete else None)
        item["dailySeries"] = series
        item["performance7d"] = {
            "date_from": previous_start.isoformat(),
            "previous_to": (current_start - timedelta(days=1)).isoformat(),
            "current_from": current_start.isoformat(), "date_to": end.isoformat(),
            "source": "offline_xlsx_observation", "coverageCertified": False,
            "sales": {"previous": weekly[0], "current": weekly[1],
                      "complete": all(value is not None for value in weekly)},
            "visits": {"previous": None, "current": None, "complete": False},
        }


def account_series(items):
    """Orders are item-orders (not unique account orders), as in the item table."""
    by_date = {}
    for item in items:
        for row in item.get("dailySeries", []):
            day = by_date.setdefault(row["date"], {
                "date": row["date"], "units": 0, "orders": 0, "revenue": 0,
                "partial": True, "salesPresent": True, "adsPresent": False,
                "source": "offline_xlsx_observation",
                "availableMetrics": dict(row["availableMetrics"]),
            })
            for name in ("units", "orders", "revenue"):
                day[name] += row.get(name) or 0
            for name, available in row["availableMetrics"].items():
                if name != "price":
                    day["availableMetrics"][name] &= available
    for day in by_date.values():
        available = day["availableMetrics"]
        available["price"] = available["revenue"] and day["units"] > 0
        day["price"] = day["revenue"] / day["units"] if available["price"] else None
        for name in ("orders", "revenue"):
            if not available[name]:
                day[name] = None
    return [by_date[date] for date in sorted(by_date)]
