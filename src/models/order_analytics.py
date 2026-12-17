"""Order/sales analytics limited to fields present in source sales records."""
import pandas as pd
import numpy as np


def analyze_sales_records(source, start_date=None, end_date=None, product_id=None):
    if source is None:
        raise ValueError("Sales data is unavailable.")
    required = ["date", "product_id", "units_sold", "customer_demand_observed"]
    missing = [col for col in required if col not in source.columns]
    if missing:
        raise ValueError("Missing required columns: " + ", ".join(missing))
    optional = [c for c in ("selling_price_inr", "list_price_inr", "order_id", "order_status", "status") if c in source.columns]
    df = source[required + optional].copy()
    df["date"] = pd.to_datetime(df.date, errors="coerce")
    for c in ("units_sold", "customer_demand_observed", "selling_price_inr", "list_price_inr"):
        if c in df: df[c] = pd.to_numeric(df[c], errors="coerce")
    missing_sku = df.product_id.isna() | df.product_id.astype(str).str.strip().eq("")
    invalid_date = df.date.isna()
    invalid_qty = df.units_sold.isna() | df.customer_demand_observed.isna() | (df.units_sold < 0) | (df.customer_demand_observed < 0)
    invalid_price = pd.Series(False,index=df.index)
    for c in ("selling_price_inr", "list_price_inr"):
        if c in df: invalid_price |= df[c].notna() & ((df[c] < 0) | ~np.isfinite(df[c]))
    # Optional invalid prices do not exclude sales quantities; report them and omit affected revenue.
    invalid = missing_sku | invalid_date | invalid_qty
    quality={"input_records":int(len(df)),"invalid_dates_excluded":int(invalid_date.sum()),"missing_product_ids_excluded":int(missing_sku.sum()),"invalid_quantities_excluded":int((invalid_qty & ~missing_sku & ~invalid_date).sum()),"invalid_optional_prices":int(invalid_price.sum()),"duplicate_records_excluded":int(df.loc[~invalid].duplicated().sum())}
    df=df.loc[~invalid].drop_duplicates().copy()
    if start_date:
        start=pd.to_datetime(start_date,errors="coerce")
        if pd.isna(start): raise ValueError("Invalid start_date; use YYYY-MM-DD.")
        df=df[df.date>=start]
    if end_date:
        end=pd.to_datetime(end_date,errors="coerce")
        if pd.isna(end): raise ValueError("Invalid end_date; use YYYY-MM-DD.")
        df=df[df.date<end+pd.Timedelta(days=1)]
    if start_date and end_date and pd.to_datetime(end_date)<pd.to_datetime(start_date): raise ValueError("end_date must be on or after start_date.")
    if product_id: df=df[df.product_id.astype(str).str.contains(product_id,case=False,regex=False)]
    df["product_id"]=df.product_id.astype(str)
    out={"empty":df.empty,"source_label":"Historical sales records; these rows are not identified orders","order_count":None,"order_count_available":"order_id" in df.columns,"status_distribution":None,"status_available":bool("order_status" in df.columns or "status" in df.columns),"quality":quality}
    for grain, periods in (("daily",df.date.dt.strftime("%Y-%m-%d")),("weekly",df.date.dt.to_period("W-SUN").dt.start_time.dt.strftime("%Y-%m-%d")),("monthly",df.date.dt.to_period("M").dt.strftime("%Y-%m"))):
        s=df.groupby(periods).agg(units_sold=("units_sold","sum"),actual_customer_demand=("customer_demand_observed","sum")).sort_index()
        out[grain]={"labels":s.index.tolist(),"units_sold":s.units_sold.tolist(),"actual_customer_demand":s.actual_customer_demand.tolist()}
    grouped=df.groupby("product_id").agg(units_sold=("units_sold","sum"),actual_customer_demand=("customer_demand_observed","sum"))
    grouped=grouped.sort_values("units_sold",ascending=False)
    if "selling_price_inr" in df:
        valid_price=df.selling_price_inr.notna() & (df.selling_price_inr>=0)
        df["record_revenue"]=df.units_sold*df.selling_price_inr.where(valid_price)
        rev=df.groupby("product_id").record_revenue.sum(min_count=1)
        grouped["sales_value_inr"]=rev
        out["revenue_available"]=True
        out["total_sales_value_inr"]=float(df.record_revenue.sum(min_count=1)) if df.record_revenue.notna().any() else None
    else: out["revenue_available"]=False; out["total_sales_value_inr"]=None
    out["total_sales_units"]=float(df.units_sold.sum())
    out["sales_record_count"]=int(len(df))
    out["products"]=[]
    for sku,row in grouped.iterrows():
        item={"product_id":str(sku),"units_sold":float(row.units_sold),"actual_customer_demand":float(row.actual_customer_demand)}
        if "sales_value_inr" in grouped: item["sales_value_inr"]=None if pd.isna(row.sales_value_inr) else float(row.sales_value_inr)
        out["products"].append(item)
    out["top_products"]=[x["product_id"] for x in out["products"][:10]]
    out["low_products"]=[x["product_id"] for x in reversed(out["products"][-10:])]
    if "order_id" in df: out["order_count"]=int(df.order_id.dropna().nunique())
    status_col="order_status" if "order_status" in df else ("status" if "status" in df else None)
    if status_col: out["status_distribution"]={str(k):int(v) for k,v in df[status_col].fillna("Unknown").value_counts().items()}
    daily=df.groupby(df.date.dt.strftime("%Y-%m-%d")).units_sold.sum()
    out["peak_period"]={"date":str(daily.idxmax()),"units_sold":float(daily.max())} if not daily.empty else None
    return out, df
