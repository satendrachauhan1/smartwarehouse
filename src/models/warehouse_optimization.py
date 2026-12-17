"""Warehouse analysis constrained to fields actually present in source data."""
import pandas as pd


def analyze_warehouse(sales, inventory, product_filter=None):
    required = {"date", "product_id", "customer_demand_observed"}
    if sales is None or not required.issubset(sales.columns):
        raise ValueError("Historical sales requires date, product_id, and customer_demand_observed.")
    demand = sales[list(required)].copy()
    demand["date"] = pd.to_datetime(demand.date, errors="coerce")
    demand["customer_demand_observed"] = pd.to_numeric(demand.customer_demand_observed, errors="coerce")
    demand = demand.dropna(subset=["date", "product_id", "customer_demand_observed"])
    demand = demand[(demand.customer_demand_observed >= 0) & demand.product_id.astype(str).str.strip().ne("")]
    demand["product_id"] = demand.product_id.astype(str)
    if product_filter:
        demand = demand[demand.product_id.str.contains(product_filter, case=False, regex=False)]
    daily = demand.groupby(["product_id", demand.date.dt.normalize()]).customer_demand_observed.sum().reset_index(name="demand")
    if daily.empty:
        return {"products": [], "data_availability": {"storage_locations": False, "warehouse_coordinates": False, "capacity": False, "movement_records": False}, "route": {"available": False, "reason": "No warehouse location or pick movement data exists."}, "congestion": {"available": False, "reason": "No operational throughput or aisle occupancy data exists."}}
    stats = daily.groupby("product_id").agg(total_demand=("demand", "sum"), average_daily_demand=("demand", "mean"), demand_days=("demand", "size")).sort_values("average_daily_demand", ascending=False)
    upper, lower = stats.average_daily_demand.quantile(.75), stats.average_daily_demand.quantile(.25)
    inv = inventory.copy() if inventory is not None else pd.DataFrame()
    if not inv.empty and "product_id" in inv:
        inv["product_id"] = inv.product_id.astype(str)
        for c in ("stock_available_at_start", "reorder_point_units"):
            if c in inv: inv[c] = pd.to_numeric(inv[c], errors="coerce")
        inv = inv.drop_duplicates("product_id", keep="last").set_index("product_id")
    else: inv = pd.DataFrame()
    products=[]
    for sku, r in stats.iterrows():
        velocity = "Fast-moving" if r.average_daily_demand >= upper and r.average_daily_demand > 0 else ("Slow-moving" if r.average_daily_demand <= lower else "Moderate")
        has_stock = not inv.empty and sku in inv.index and "stock_available_at_start" in inv.columns and pd.notna(inv.loc[sku,"stock_available_at_start"])
        stock = float(inv.loc[sku,"stock_available_at_start"]) if has_stock else None
        products.append({"product_id":sku,"total_observed_demand":float(r.total_demand),"average_demand_per_observed_day":float(r.average_daily_demand),"observed_days":int(r.demand_days),"velocity_class":velocity,"placement_recommendation":"Prefer an accessible pick location" if velocity=="Fast-moving" else ("Lower-access location may be suitable" if velocity=="Slow-moving" else "Keep current access priority"),"placement_basis":"Demand velocity heuristic; exact storage location unavailable.","current_stock":stock})
    return {"products":products,"data_availability":{"storage_locations":False,"warehouse_coordinates":False,"capacity":False,"movement_records":False},"route":{"available":False,"existing_distance":None,"proposed_distance":None,"distance_change":None,"reason":"Route optimization and distance comparison require warehouse coordinates or aisle/bin layout and pick sequence; none are present."},"congestion":{"available":False,"reason":"No throughput, occupancy, or movement data is present; congestion cannot be measured."},"capacity":{"available":False,"reason":"No warehouse capacity or product volume/dimensions are present."}}
