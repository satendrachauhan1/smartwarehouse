"""Period and SKU benchmarks from observed historical sales and matched forecasts."""
import numpy as np
import pandas as pd


def pct_change(current, previous):
    if previous is None or pd.isna(previous): return None
    if previous == 0: return 0.0 if current == 0 else None
    return float((current-previous)/abs(previous)*100)


def benchmark_history(sales, forecasts=None, start_date=None, end_date=None, product_id=None):
    if sales is None or not {"date","product_id","units_sold","customer_demand_observed"}.issubset(sales.columns):
        raise ValueError("Sales data requires date, product_id, units_sold, and customer_demand_observed.")
    df=sales[["date","product_id","units_sold","customer_demand_observed"]].copy()
    df["date"]=pd.to_datetime(df.date,errors="coerce");
    for col in ("units_sold","customer_demand_observed"):df[col]=pd.to_numeric(df[col],errors="coerce")
    invalid_date=df.date.isna(); invalid_product=df.product_id.isna()|df.product_id.astype(str).str.strip().eq(""); invalid_qty=df.units_sold.isna()|df.customer_demand_observed.isna()|(df.units_sold<0)|(df.customer_demand_observed<0)
    quality={"input_records":int(len(df)),"invalid_dates_excluded":int(invalid_date.sum()),"missing_product_ids_excluded":int(invalid_product.sum()),"invalid_quantities_excluded":int(invalid_qty.sum()),"duplicates_excluded":int(df.loc[~(invalid_date|invalid_product|invalid_qty)].duplicated().sum())}
    df=df.loc[~(invalid_date|invalid_product|invalid_qty)].drop_duplicates().copy()
    start=pd.to_datetime(start_date,errors="coerce") if start_date else None;end=pd.to_datetime(end_date,errors="coerce") if end_date else None
    if start_date and pd.isna(start):raise ValueError("Invalid start_date; use YYYY-MM-DD.")
    if end_date and pd.isna(end):raise ValueError("Invalid end_date; use YYYY-MM-DD.")
    if start is not None and end is not None and end<start:raise ValueError("end_date must be on or after start_date.")
    # Current period is requested interval when both edges provided; infer matching previous duration.
    if start is None and end is None:
        end=df.date.max().normalize();start=df.date.min().normalize()
    elif start is None:start=df.date.min().normalize()
    elif end is None:end=df.date.max().normalize()
    span=(end.normalize()-start.normalize()).days+1
    prev_end=start.normalize()-pd.Timedelta(days=1);prev_start=prev_end-pd.Timedelta(days=span-1)
    if product_id:
        df=df[df.product_id.astype(str).str.contains(product_id,case=False,regex=False)]
    current=df[(df.date>=start)&(df.date<end+pd.Timedelta(days=1))]
    previous=df[(df.date>=prev_start)&(df.date<prev_end+pd.Timedelta(days=1))]
    comps={}
    for grain,freq in (("daily","D"),("weekly","W-SUN"),("monthly","MS")):
        c=current.set_index("date").resample(freq).agg(units_sold=("units_sold","sum"),actual_customer_demand=("customer_demand_observed","sum"))
        p=previous.set_index("date").resample(freq).agg(units_sold=("units_sold","sum"),actual_customer_demand=("customer_demand_observed","sum"))
        comps[grain]={"current_labels":[x.strftime("%Y-%m-%d") for x in c.index],"current_units_sold":c.units_sold.tolist(),"current_actual_demand":c.actual_customer_demand.tolist(),"previous_labels":[x.strftime("%Y-%m-%d") for x in p.index],"previous_units_sold":p.units_sold.tolist(),"previous_actual_demand":p.actual_customer_demand.tolist()}
    def metrics(frame):return {"units_sold":float(frame.units_sold.sum()),"actual_demand":float(frame.customer_demand_observed.sum())}
    cur,prev=metrics(current),metrics(previous)
    summary={k:{"current":v,"previous":prev[k],"change_percent":pct_change(v,prev[k])} for k,v in cur.items()}
    cp=current.groupby("product_id").agg(units_sold=("units_sold","sum"),actual_demand=("customer_demand_observed","sum"));pp=previous.groupby("product_id").agg(units_sold=("units_sold","sum"),actual_demand=("customer_demand_observed","sum"))
    products=[]
    for sku in cp.index.union(pp.index):
        c=cp.loc[sku] if sku in cp.index else None;p=pp.loc[sku] if sku in pp.index else None
        cu=float(c.units_sold) if c is not None else 0.;pu=float(p.units_sold) if p is not None else 0.;cd=float(c.actual_demand) if c is not None else 0.;pdv=float(p.actual_demand) if p is not None else 0.
        change=pct_change(cd,pdv);trend="Stable" if change is None or abs(change)<5 else ("Improving" if change>0 else "Declining")
        products.append({"product_id":str(sku),"current_units_sold":cu,"previous_units_sold":pu,"units_change_percent":pct_change(cu,pu),"current_actual_demand":cd,"previous_actual_demand":pdv,"demand_change_percent":change,"trend":trend})
    actual_forecast=None
    if forecasts is not None and {"date","product_id","predicted_demand"}.issubset(forecasts.columns):
        f=forecasts.copy();f.date=pd.to_datetime(f.date,errors="coerce");f.predicted_demand=pd.to_numeric(f.predicted_demand,errors="coerce");f["product_id"]=f.product_id.astype("string").str.strip()
        f=f.dropna(subset=["date","product_id","predicted_demand"])
        f=f[(f.product_id!="")&(f.predicted_demand>=0)&np.isfinite(f.predicted_demand)]
        matched=current.merge(f,on=["date","product_id"],how="inner")
        if not matched.empty:
            err=matched.customer_demand_observed-matched.predicted_demand
            actual_forecast={"matched_records":int(len(matched)),"mae":float(np.abs(err).mean()),"rmse":float(np.sqrt(np.square(err).mean())),"records":[{"date":r.date.strftime("%Y-%m-%d"),"product_id":str(r.product_id),"actual_demand":float(r.customer_demand_observed),"predicted_demand":float(r.predicted_demand)} for r in matched.itertuples()]}
    return {"period":{"current_start":start.strftime("%Y-%m-%d"),"current_end":end.strftime("%Y-%m-%d"),"previous_start":prev_start.strftime("%Y-%m-%d"),"previous_end":prev_end.strftime("%Y-%m-%d")},"summary":summary,"comparisons":comps,"products":products,"forecast_accuracy":actual_forecast,"forecast_accuracy_available":actual_forecast is not None,"forecast_accuracy_message":None if actual_forecast is not None else "Matching valid forecast and actual demand records are unavailable.","recommendation_comparison":None,"recommendation_comparison_available":False,"quality":quality,"source_label":"Measured historical sales records; period changes are calculated comparisons. Forecast accuracy requires matching SKU/date predictions."}
