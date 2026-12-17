"""Rule-based inventory actions using SKU forecasts and observed stock inputs."""
import math
import pandas as pd


def recommend_inventory(predictions, inventory, priority_product=None):
    """Return SKU rules; preserve unknowns where inventory inputs are unavailable."""
    if inventory is None or inventory.empty or "product_id" not in inventory:
        stock = pd.DataFrame(columns=["product_id"])
    else:
        stock = inventory.copy()
        stock["product_id"] = stock.product_id.astype(str)
        for col in ("stock_available_at_start", "reorder_point_units", "supplier_lead_time_days", "safety_stock"):
            if col in stock:
                stock[col] = pd.to_numeric(stock[col], errors="coerce")
        stock = stock.drop_duplicates("product_id", keep="last").set_index("product_id")
    grouped = {}
    for row in predictions:
        grouped.setdefault(str(row["product_id"]), []).append(float(row["predicted_demand"]))
    result=[]
    for sku, demands in grouped.items():
        if priority_product and priority_product.lower() not in sku.lower():
            continue
        row = stock.loc[sku] if sku in stock.index else None
        def val(key):
            return row.get(key) if row is not None and key in row and pd.notna(row.get(key)) else None
        available, reorder = val("stock_available_at_start"), val("reorder_point_units")
        lead, safety = val("supplier_lead_time_days"), val("safety_stock")
        horizon_demand = sum(demands)
        daily_rate = horizon_demand / len(demands) if demands else 0
        safety_calc = max(0, math.ceil(daily_rate * float(lead))) if lead is not None else None
        if safety_calc is None and safety is not None:
            safety_calc = max(0, math.ceil(float(safety)))
        shortage = available is not None and horizon_demand > available
        overstock = available is not None and reorder is not None and available > reorder + horizon_demand
        target = (horizon_demand + (safety_calc or 0)) if available is not None else None
        reorder_qty = max(0, math.ceil(target - available)) if target is not None else None
        reasons=[]
        if available is None: reasons.append("Current available stock is unavailable; stock risk cannot be assessed.")
        elif shortage: reasons.append("Forecast demand over the selected horizon exceeds available stock.")
        elif overstock: reasons.append("Available stock exceeds reorder point plus forecast horizon demand.")
        else: reasons.append("Available stock covers forecast horizon demand.")
        if reorder is None: reasons.append("Reorder point is unavailable.")
        if lead is not None: reasons.append("Safety stock is calculated as average forecast demand per period multiplied by recorded lead time.")
        elif safety is None: reasons.append("No recorded lead time or safety stock; safety stock is not estimated.")
        priority = "Critical" if shortage else ("High" if available is not None and reorder is not None and available <= reorder else ("Low" if overstock else "Normal"))
        result.append({"product_id":sku,"forecast_periods":len(demands),"forecast_demand":round(horizon_demand,2),"available_stock":available,"reorder_point":reorder,"safety_stock_recommendation":safety_calc,"recommended_reorder_quantity":reorder_qty,"stockout_risk":"High" if shortage else ("Unknown" if available is None else "Low"),"overstock":bool(overstock),"priority":priority,"critical_sku":priority=="Critical","reason":" ".join(reasons),"basis":"ML forecast for demand; rule-based inventory recommendation"})
    rank={"Critical":0,"High":1,"Normal":2,"Low":3}
    return sorted(result,key=lambda x:(rank[x["priority"]],-x["forecast_demand"],x["product_id"]))
