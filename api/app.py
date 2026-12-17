
from flask import Flask, jsonify, render_template, request, send_file, redirect, url_for, abort
import io
import pandas as pd
import numpy as np
import math
import sqlite3
import hashlib
import json
import secrets
import logging
import os
from functools import lru_cache
from flask import session, g
from werkzeug.exceptions import HTTPException
from xml.sax.saxutils import escape
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys
from urllib.request import Request as UrlRequest, urlopen
from urllib.error import HTTPError, URLError

# Project configuration
PROJECT_ROOT = Path(__file__).resolve().parents[1]
from dotenv import load_dotenv

# Load local developer settings without overriding environment-provided values.
load_dotenv(PROJECT_ROOT / ".env", override=False)

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.models.forecasting import forecast_demand
from src.models.forecast_comparison import compare_forecast_models
from src.models.inventory_recommendations import recommend_inventory
from src.models.warehouse_optimization import analyze_warehouse
from src.models.order_analytics import analyze_sales_records
from src.models.benchmark_history import benchmark_history
from config.config import load_config
from src.models import portal_storage
import re
import uuid

app = Flask(
    __name__,
    template_folder=str(PROJECT_ROOT / "templates"),
    static_folder=str(PROJECT_ROOT / "static"),
    static_url_path="/static",
)
load_config(app)
try:
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=max(5, int(os.environ.get("SMARTWARE_SESSION_MINUTES", "60"))))
except ValueError:
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=60)


class JsonLogFormatter(logging.Formatter):
    def format(self, record):
        return json.dumps({"time":self.formatTime(record),"level":record.levelname,"message":record.getMessage(),"logger":record.name})


if not app.logger.handlers:
    handler=logging.StreamHandler();handler.setFormatter(JsonLogFormatter());app.logger.addHandler(handler)
app.logger.setLevel(logging.INFO)


@app.before_request
def protect_browser_mutations():
    if "csrf_token" not in session: session["csrf_token"]=secrets.token_urlsafe(32)
    if request.method in {"POST","PUT","PATCH","DELETE"}:
        supplied=request.headers.get("X-CSRF-Token","") or request.form.get("csrf_token", "")
        if not supplied or not secrets.compare_digest(supplied,session["csrf_token"]):
            return jsonify({"error":"Request security token is missing or invalid. Refresh the page and try again."}),400

    # Public marketing/auth pages are open; operational screens and their data APIs
    # require the same role as the screen that consumes them.
    path=request.path
    required_role=None
    if path == "/api/chatbot":
        required_role=session.get("role") if session.get("role") in {"admin", "customer", "delivery_agent"} else "admin"
    elif path == "/admin" or path == "/reports" or path == "/dashboard" or path.startswith("/api/admin/"):
        required_role="admin"
    elif path == "/customer" or path.startswith("/customer/") or path.startswith("/api/customer/"):
        required_role="customer"
    elif path.startswith("/api/delivery-agent/"):
        required_role="delivery_agent"
    elif path.startswith("/delivery-agent/") and path != "/delivery-agent/login":
        required_role="delivery_agent"
    elif path.startswith("/api/"):
        required_role="admin"
    if required_role:
        if not session.get("user_id"):
            if path.startswith("/api/"):
                return jsonify({"error":"Authentication is required."}),401
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if session.get("role") != required_role:
            if path.startswith("/api/"):
                return jsonify({"error":"This account is not authorized for this resource."}),403
            abort(403)
        try:
            if required_role=="delivery_agent":
                current_version=portal_storage.get_delivery_agent_session_version(int(session["user_id"]))
            else:
                current_version=portal_storage.get_session_version(int(session["user_id"]))
        except (sqlite3.Error,ValueError,TypeError):
            app.logger.exception("Session validation lookup failed")
            if path.startswith("/api/"):
                return jsonify({"error":"Account session could not be validated. Please retry."}),503
            abort(503)
        if current_version is None or session.get("session_version") != current_version:
            session.clear()
            if path.startswith("/api/"):
                return jsonify({"error":"Your session has expired. Please sign in again."}),401
            return redirect(url_for("login", next=request.full_path.rstrip("?")))


@app.context_processor
def inject_csrf_token():
    return {"csrf_token":session.get("csrf_token",""), "session_username":session.get("username", "")}


@app.route("/api/chatbot", methods=["POST"])
def smartware_chatbot_api():
    """Proxy a short SmartWare help conversation to Gemini without exposing the key."""
    api_key=os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return jsonify({"error":"Gemini is not configured yet. Add GEMINI_API_KEY to the local .env file and restart SmartWare."}),503
    payload=request.get_json(silent=True) or {}
    messages=payload.get("messages")
    if not isinstance(messages,list) or not messages or len(messages)>12:
        return jsonify({"error":"Send between 1 and 12 chat messages."}),400
    contents=[]
    for item in messages:
        if not isinstance(item,dict) or item.get("role") not in {"user","model"} or not isinstance(item.get("text"),str):
            return jsonify({"error":"Chat message format is invalid."}),400
        text_value=item["text"].strip()
        if not text_value or len(text_value)>2000:
            return jsonify({"error":"Each chat message must contain 1 to 2,000 characters."}),400
        contents.append({"role":item["role"],"parts":[{"text":text_value}]})
    model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}",model):
        return jsonify({"error":"The configured Gemini model name is invalid."}),500
    body={
        "systemInstruction":{"parts":[{"text":"You are SmartWare Assistant, a concise help chatbot for the SmartWare warehouse inventory and demand intelligence application. Explain how to use available modules: inventory, historical demand analytics, demand forecasting, inventory recommendations, warehouse optimization, customer order management, delivery tracking, reports, and notifications. Do not claim unsupported real-time stock, physical inventory updates, payments, or delivery capabilities. You do not have access to private account, customer, order, or inventory records; never imply that you looked them up. If asked for a live value or private record, explain that you cannot access it and direct the user to the relevant authenticated page. Keep replies practical and clear."}]},
        "contents":contents,
        "generationConfig":{"temperature":0.35,"maxOutputTokens":700},
    }
    endpoint=f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    outbound=UrlRequest(endpoint,data=json.dumps(body).encode("utf-8"),headers={"Content-Type":"application/json","x-goog-api-key":api_key},method="POST")
    try:
        with urlopen(outbound,timeout=25) as response:
            result=json.loads(response.read().decode("utf-8"))
        answer="".join(part.get("text","") for part in result.get("candidates",[{}])[0].get("content",{}).get("parts",[]) if isinstance(part,dict)).strip()
        if not answer:
            return jsonify({"error":"Gemini returned an empty response. Please try again."}),502
        return jsonify({"reply":answer})
    except HTTPError as error:
        app.logger.warning("Gemini chatbot request rejected with HTTP %s",error.code)
        return jsonify({"error":"Gemini could not complete that request. Check the API key, model access, and usage limits."}),502
    except (URLError,TimeoutError):
        app.logger.warning("Gemini chatbot service was unreachable or timed out")
        return jsonify({"error":"Gemini is temporarily unavailable. Please try again shortly."}),503
    except (ValueError,KeyError,IndexError,TypeError):
        app.logger.exception("Gemini chatbot returned an invalid response")
        return jsonify({"error":"Gemini returned an unreadable response. Please try again."}),502


def safe_next_url(value):
    from urllib.parse import urljoin, urlparse
    if not value:
        return None
    target=urlparse(urljoin(request.host_url, value))
    if target.scheme in {"http", "https"} and target.netloc == request.host:
        return value
    return None


@app.errorhandler(HTTPException)
def handle_http_error(error):
    if request.path.startswith("/api/"):
        return jsonify({"error":error.description}),error.code
    return error


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    if isinstance(error,HTTPException): return error
    app.logger.error("Unhandled request failure: %s",type(error).__name__)
    if request.path.startswith("/api/"):
        return jsonify({"error":"An unexpected server error occurred. Please try again."}),500
    return "An unexpected server error occurred. Please try again.",500


@app.after_request
def log_failed_request(response):
    if response.status_code >= 400:
        app.logger.warning("request_failed method=%s path=%s status=%s",request.method,request.path,response.status_code)
    return response


def json_safe(value):
    """Normalize pandas/numpy scalars and non-finite numbers at API boundary."""
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if value is None or value is pd.NA:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if pd.isna(value) if not isinstance(value, (str, bool, int, float)) else False:
        return None
    return value

RESULT_FILE = (
    PROJECT_ROOT
    / "reports"
    / "results"
    / "inventory_recommendations.csv"
)
PRODUCT_FILE = PROJECT_ROOT / "data" / "raw" / "electronics_products_master_100.csv"
HISTORICAL_SALES_FILE = PROJECT_ROOT / "data" / "raw" / "electronics_store_sales_history_45000.csv"


@app.route("/api/benchmark-history",methods=["GET"])
def benchmark_history_api():
    sales=load_historical_sales()
    if sales is None:return jsonify({"error":"Historical sales data not found"}),404
    predictions=load_inventory()
    try:
        result=benchmark_history(sales,predictions,request.args.get("start_date") or None,request.args.get("end_date") or None,request.args.get("product_id","").strip() or None)
        return jsonify(json_safe(result))
    except ValueError as error:return jsonify({"error":str(error)}),400
    except Exception:
        app.logger.exception("Benchmark history analytics failed")
        return jsonify({"error":"Unable to build benchmark history"}),500


@app.route("/api/benchmark-history/export",methods=["GET"])
def export_benchmark_history():
    sales=load_historical_sales()
    if sales is None:return jsonify({"error":"Historical sales data not found"}),404
    try:
        result=benchmark_history(sales,load_inventory(),request.args.get("start_date") or None,request.args.get("end_date") or None,request.args.get("product_id","").strip() or None)
        rows=[]
        for row in result["products"]:
            rows.append({"record_type":"product",**row})
        for metric,values in result["summary"].items():
            rows.append({"record_type":"period_summary","metric":metric,**values})
        accuracy=result["forecast_accuracy"]
        if accuracy:
            for row in accuracy["records"]: rows.append({"record_type":"matched_forecast_accuracy",**row})
        return send_file(io.BytesIO(pd.DataFrame(rows).to_csv(index=False).encode("utf-8")),mimetype="text/csv",as_attachment=True,download_name="smartware_benchmark_history.csv")
    except ValueError as error:return jsonify({"error":str(error)}),400
    except Exception:
        app.logger.exception("Benchmark history export failed")
        return jsonify({"error":"Unable to export benchmark history"}),500


def load_historical_sales():
    """Read original business-date sales data without modifying its source."""
    if not HISTORICAL_SALES_FILE.exists():
        return None
    return pd.read_csv(HISTORICAL_SALES_FILE, low_memory=False)


def prepare_historical_demand(df):
    required = ["date", "product_id", "units_sold", "customer_demand_observed"]
    missing = [column for column in required if column not in df.columns]
    if missing:
        raise ValueError("Missing required columns: " + ", ".join(missing))
    df = df[required].copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["units_sold"] = pd.to_numeric(df["units_sold"], errors="coerce")
    df["customer_demand_observed"] = pd.to_numeric(df["customer_demand_observed"], errors="coerce")
    invalid = df["date"].isna() | df["product_id"].isna() | df["product_id"].astype(str).str.strip().eq("") | df["units_sold"].isna() | df["customer_demand_observed"].isna() | (df["units_sold"] < 0) | (df["customer_demand_observed"] < 0)
    quality = {"source": "historical sales CSV", "input_records": int(len(df)), "invalid_records_excluded": int(invalid.sum()), "duplicate_records_excluded": int(df.loc[~invalid].duplicated().sum()), "valid_records": 0}
    df = df.loc[~invalid].drop_duplicates()
    quality["valid_records"] = int(len(df))
    return df.sort_values("date"), quality


def historical_date_filter(df):
    start_text = request.args.get("start_date", "").strip()
    end_text = request.args.get("end_date", "").strip()
    try:
        start = pd.to_datetime(start_text, errors="raise") if start_text else None
        end = pd.to_datetime(end_text, errors="raise") if end_text else None
    except (ValueError, TypeError):
        from werkzeug.exceptions import BadRequest
        raise BadRequest("Invalid date. Use YYYY-MM-DD.")
    if start is not None and end is not None and end < start:
        from werkzeug.exceptions import BadRequest
        raise BadRequest("End date must be on or after start date.")
    if start is not None: df = df[df.date >= start]
    if end is not None: df = df[df.date < end + pd.Timedelta(days=1)]
    return df


@app.route("/api/historical-demand", methods=["GET"])
def historical_demand():
    try:
        raw = load_historical_sales()
        if raw is None: return jsonify({"error": "Historical sales data not found"}), 404
        df, quality = prepare_historical_demand(raw)
        df = historical_date_filter(df)
        selected_sku = request.args.get("product_id", "").strip()
        if selected_sku:
            df = df[df.product_id.astype(str).str.strip() == selected_sku]
        df["week"] = df["date"].dt.to_period("W-SUN").dt.start_time.dt.strftime("%Y-%m-%d")
        df["month"] = df["date"].dt.to_period("M").dt.strftime("%Y-%m")
        groupings = {}
        for key, period in (("daily", df.date.dt.strftime("%Y-%m-%d")), ("weekly", df.week), ("monthly", df.month)):
            series = df.groupby(period)["customer_demand_observed"].sum().sort_index()
            groupings[key] = {"labels": series.index.tolist(), "values": series.tolist()}
        products = df.groupby("product_id").agg(actual_customer_demand=("customer_demand_observed", "sum"), units_sold=("units_sold", "sum")).sort_values("actual_customer_demand", ascending=False)
        return jsonify({"source_label": "Historical sales CSV; aggregated by original business date", "empty": df.empty, "aggregations": groupings, "products": [{"product_id": str(i), "actual_customer_demand": int(r.actual_customer_demand), "units_sold": int(r.units_sold)} for i,r in products.iterrows()], "high_demand": products.head(10).index.astype(str).tolist(), "low_demand": products.tail(10).sort_values("actual_customer_demand", ascending=True).index.astype(str).tolist(), "quality": quality})
    except Exception as error:
        from werkzeug.exceptions import BadRequest
        if isinstance(error, BadRequest): return jsonify({"error": error.description}), 400
        if isinstance(error, ValueError): return jsonify({"error": str(error)}), 500
        app.logger.exception("Historical demand analytics failed")
        return jsonify({"error": "Unable to load historical demand analytics"}), 500


@app.route("/api/historical-demand/export", methods=["GET"])
def export_historical_demand():
    try:
        raw = load_historical_sales()
        if raw is None: return jsonify({"error": "Historical sales data not found"}), 404
        df, _ = prepare_historical_demand(raw)
        df = historical_date_filter(df)
        return send_file(io.BytesIO(df.to_csv(index=False).encode("utf-8")), mimetype="text/csv", as_attachment=True, download_name="smartware_historical_demand.csv")
    except Exception as error:
        from werkzeug.exceptions import BadRequest
        if isinstance(error, BadRequest): return jsonify({"error": error.description}), 400
        app.logger.exception("Historical demand export failed")
        return jsonify({"error": "Unable to export historical demand"}), 500


def build_forecast_response():
    raw = load_historical_sales()
    if raw is None:
        return None, ({"error": "Historical sales data not found"}, 404)
    frequency = request.args.get("frequency", "daily").strip().lower()
    sku = request.args.get("product_id", "").strip() or None
    horizon = request.args.get("horizon", "14")
    try:
        horizon = int(horizon)
        df, quality = prepare_historical_demand(raw)
        df = historical_date_filter(df)
        predictions, metrics, prepared = forecast_demand(df, frequency, horizon, sku)
    except ValueError as error:
        return None, ({"error": str(error)}, 400)
    # Inventory snapshot has stock/reorder fields, not future demand history.
    inventory = load_inventory()
    by_sku = {}
    if inventory is not None and {"product_id", "stock_available_at_start", "reorder_point_units"}.issubset(inventory.columns):
        for sku_id, rows in inventory.groupby("product_id"):
            by_sku[str(sku_id)] = {"available_stock": float(pd.to_numeric(rows.stock_available_at_start, errors="coerce").fillna(0).iloc[-1]), "reorder_point": float(pd.to_numeric(rows.reorder_point_units, errors="coerce").fillna(0).iloc[-1])}
    totals = {}
    for row in predictions:
        totals[row["product_id"]] = totals.get(row["product_id"], 0) + row["predicted_demand"]
    for row in predictions:
        stock = by_sku.get(row["product_id"])
        row["available_stock"] = stock["available_stock"] if stock else None
        row["reorder_point"] = stock["reorder_point"] if stock else None
        row["potential_shortage"] = bool(stock and totals[row["product_id"]] > stock["available_stock"])
    actual = prepared.groupby("period").demand.sum()
    return {"model":"RandomForestRegressor, per SKU", "frequency":frequency, "horizon":horizon, "training_data":{"source":"Historical sales CSV", "valid_rows":quality["valid_records"], "sku_count":int(prepared.product_id.nunique()), "period_count":int(prepared.period.nunique()), "last_training_period":prepared.period.max().strftime("%Y-%m-%d")}, "metrics":metrics, "predictions":predictions, "actual_series":{"labels":[d.strftime("%Y-%m-%d") for d in actual.index],"values":actual.tolist()}}, None


@app.route("/api/forecast", methods=["GET"])
def demand_forecast():
    result, error = build_forecast_response()
    if error:
        payload, status = error
        return jsonify(payload), status
    return jsonify(json_safe(result))


@app.route("/api/forecast/export", methods=["GET"])
def export_forecast():
    result, error = build_forecast_response()
    if error:
        payload, status = error
        return jsonify(payload), status
    return send_file(io.BytesIO(pd.DataFrame(result["predictions"]).to_csv(index=False).encode("utf-8")), mimetype="text/csv", as_attachment=True, download_name="smartware_demand_forecast.csv")


@lru_cache(maxsize=12)
def _cached_forecast_model_comparison(file_mtime_ns, file_size, frequency, product_id, start_text, end_text):
    # Cache by source-file signature and filters: historical CSV comparisons are
    # deterministic and should not refit the models every time the panel opens.
    raw = pd.read_csv(HISTORICAL_SALES_FILE, usecols=["date", "product_id", "units_sold", "customer_demand_observed"], low_memory=False)
    df, quality = prepare_historical_demand(raw)
    try:
        start = pd.to_datetime(start_text, errors="raise") if start_text else None
        end = pd.to_datetime(end_text, errors="raise") if end_text else None
    except (ValueError, TypeError) as error:
        raise ValueError("Invalid date. Use YYYY-MM-DD.") from error
    if start is not None and end is not None and end < start:
        raise ValueError("End date must be on or after start date.")
    if start is not None: df = df[df.date >= start]
    if end is not None: df = df[df.date < end + pd.Timedelta(days=1)]
    result = compare_forecast_models(df, frequency, product_id)
    result["training_data"] = {
        "source": "Historical sales CSV",
        "valid_rows_after_date_filter": int(len(df)),
        "invalid_or_duplicate_rows_excluded": int(quality["input_records"] - quality["valid_records"]),
        "last_business_date": df.date.max().strftime("%Y-%m-%d") if not df.empty else None,
    }
    return result


def build_forecast_model_comparison():
    if not HISTORICAL_SALES_FILE.exists():
        return None, ({"error": "Historical sales data not found"}, 404)
    frequency = request.args.get("frequency", "daily").strip().lower()
    product_id = request.args.get("product_id", "").strip() or None
    try:
        stat = HISTORICAL_SALES_FILE.stat()
        result = _cached_forecast_model_comparison(stat.st_mtime_ns, stat.st_size, frequency, product_id,
                                                   request.args.get("start_date", "").strip(), request.args.get("end_date", "").strip())
    except ValueError as error:
        return None, ({"error": str(error)}, 400)
    except Exception:
        app.logger.exception("Forecast model comparison failed")
        return None, ({"error": "Unable to compare forecasting models"}, 500)
    return result, None


@app.route("/api/forecast/model-comparison", methods=["GET"])
def forecast_model_comparison():
    result, error = build_forecast_model_comparison()
    if error:
        payload, status = error
        return jsonify(payload), status
    return jsonify(json_safe(result))


@app.route("/api/forecast/model-comparison/export", methods=["GET"])
def export_forecast_model_comparison():
    result, error = build_forecast_model_comparison()
    if error:
        payload, status = error
        return jsonify(payload), status
    rows = [{**row, "frequency": result["frequency"], "evaluation_method": result["evaluation_method"],
             "eligible_sku_count": result["eligible_sku_count"], "recommended_model": result["recommended_model"]}
            for row in result["models"]]
    return send_file(io.BytesIO(pd.DataFrame(rows).to_csv(index=False).encode("utf-8")),
                     mimetype="text/csv", as_attachment=True, download_name="smartware_forecast_model_comparison.csv")


def inventory_recommendation_response():
    result, error = build_forecast_response()
    if error:
        return None, error
    recommendations = recommend_inventory(result["predictions"], load_inventory(), request.args.get("product_id", "").strip() or None)
    result["recommendations"] = recommendations
    result["recommendation_summary"] = {"total_skus":int(len(recommendations)),"critical_skus":int(sum(bool(x["critical_sku"]) for x in recommendations)),"overstock_skus":int(sum(bool(x["overstock"]) for x in recommendations)),"basis":"Demand values are ML forecasts; stock, reorder point, and lead time are recorded inventory inputs; actions and priority use stated rules."}
    return result, None


@app.route("/api/inventory-recommendations", methods=["GET"])
def inventory_recommendations():
    result, error = inventory_recommendation_response()
    if error:
        payload, status = error
        return jsonify(payload), status
    return jsonify(json_safe(result))


@app.route("/api/inventory-recommendations/export", methods=["GET"])
def export_inventory_recommendations():
    result, error = inventory_recommendation_response()
    if error:
        payload, status = error
        return jsonify(payload), status
    return send_file(io.BytesIO(pd.DataFrame(result["recommendations"]).to_csv(index=False).encode("utf-8")), mimetype="text/csv", as_attachment=True, download_name="smartware_inventory_recommendations.csv")


def warehouse_optimization_payload():
    raw = load_historical_sales()
    if raw is None:
        return None, ({"error":"Historical sales data not found"},404)
    try:
        sales, _ = prepare_historical_demand(raw)
        sales = historical_date_filter(sales)
        result = analyze_warehouse(sales, load_inventory(), request.args.get("product_id", "").strip() or None)
        return result, None
    except Exception as error:
        from werkzeug.exceptions import BadRequest
        if isinstance(error, BadRequest): return None, ({"error":error.description},400)
        if isinstance(error, ValueError): return None, ({"error":str(error)},400)
        app.logger.exception("Warehouse optimization analysis failed")
        return None, ({"error":"Unable to analyze warehouse data"},500)


@app.route("/api/warehouse-optimization", methods=["GET"])
def warehouse_optimization():
    result, error = warehouse_optimization_payload()
    if error:
        payload,status=error
        return jsonify(payload),status
    return jsonify(json_safe(result))


@app.route("/api/warehouse-optimization/export", methods=["GET"])
def export_warehouse_optimization():
    result,error=warehouse_optimization_payload()
    if error:
        payload,status=error
        return jsonify(payload),status
    return send_file(io.BytesIO(pd.DataFrame(result["products"]).to_csv(index=False).encode("utf-8")),mimetype="text/csv",as_attachment=True,download_name="smartware_warehouse_optimization.csv")


def order_analytics_payload():
    raw=load_historical_sales()
    if raw is None: return None,None,({"error":"Historical sales data not found"},404)
    try:
        result,filtered=analyze_sales_records(raw,request.args.get("start_date") or None,request.args.get("end_date") or None,request.args.get("product_id","").strip() or None)
        return result,filtered,None
    except ValueError as error: return None,None,({"error":str(error)},400)
    except Exception:
        app.logger.exception("Order analytics failed")
        return None,None,({"error":"Unable to analyze historical sales records"},500)


@app.route("/api/order-analytics",methods=["GET"])
def order_analytics():
    result,_,error=order_analytics_payload()
    if error:
        payload,status=error
        return jsonify(payload),status
    return jsonify(json_safe(result))


@app.route("/api/order-analytics/export",methods=["GET"])
def export_order_analytics():
    result,filtered,error=order_analytics_payload()
    if error:
        payload,status=error
        return jsonify(payload),status
    return send_file(io.BytesIO(filtered.to_csv(index=False).encode("utf-8")),mimetype="text/csv",as_attachment=True,download_name="smartware_order_analytics.csv")


# Load inventory data
def load_inventory():
    if not RESULT_FILE.exists():
        return None

    return pd.read_csv(RESULT_FILE)


def load_products():
    if not PRODUCT_FILE.exists():
        return None
    return pd.read_csv(PRODUCT_FILE)


def filter_inventory(df):
    product_id = request.args.get("product_id", "").strip()
    query = request.args.get("q", "").strip()
    product_name = request.args.get("product_name", "").strip()
    category = request.args.get("category", "").strip()
    store_id = request.args.get("store_id", "").strip()
    status = request.args.get("status", "").strip()
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()

    if product_id:
        df = df[
            df["product_id"].astype(str).str.contains(
                product_id, case=False, na=False
            )
        ]

    if store_id:
        df = df[
            df["store_id"].astype(str).str.contains(
                store_id, case=False, na=False
            )
        ]

    if status:
        df = df[df["inventory_status"] == status]

    if product_name or category or query or request.args.get("include_product", "") == "1":
        products = load_products()
        if products is None:
            if category:
                from werkzeug.exceptions import BadRequest
                raise BadRequest("Category filtering is unavailable: product data is missing.")
            df = df.iloc[0:0]
        else:
            df = df.merge(products, on="product_id", how="left", suffixes=("", "_product"))
            if product_name:
                if "product_name" not in df:
                    from werkzeug.exceptions import BadRequest
                    raise BadRequest("Product name filtering is unavailable.")
                df = df[df.product_name.astype(str).str.contains(product_name, case=False, na=False, regex=False)]
            if category:
                if "category" not in df:
                    from werkzeug.exceptions import BadRequest
                    raise BadRequest("Category filtering is unavailable.")
                df = df[df.category.astype(str).str.casefold() == category.casefold()]
            if query:
                fields = [c for c in ("product_id", "product_name", "category", "brand", "store_id") if c in df]
                matches = pd.Series(False, index=df.index)
                for column in fields:
                    matches |= df[column].astype(str).str.contains(query, case=False, na=False, regex=False)
                df = df[matches]

    stock_min, stock_max = request.args.get("stock_min", "").strip(), request.args.get("stock_max", "").strip()
    if stock_min or stock_max:
        if "stock_available_at_start" not in df:
            from werkzeug.exceptions import BadRequest
            raise BadRequest("Stock-level filtering is unavailable.")
        try:
            low = float(stock_min) if stock_min else None
            high = float(stock_max) if stock_max else None
            if (low is not None and (not math.isfinite(low) or low < 0)) or (high is not None and (not math.isfinite(high) or high < 0)) or (low is not None and high is not None and low > high):
                raise ValueError
        except ValueError:
            from werkzeug.exceptions import BadRequest
            raise BadRequest("Stock filters must be non-negative numbers and minimum cannot exceed maximum.")
        stock = pd.to_numeric(df.stock_available_at_start, errors="coerce")
        if low is not None: df = df[stock >= low]
        if high is not None: df = df[pd.to_numeric(df.stock_available_at_start, errors="coerce") <= high]

    demand_class = request.args.get("demand_class", "").strip().casefold()
    if demand_class:
        if demand_class not in {"high", "medium", "low"}:
            from werkzeug.exceptions import BadRequest
            raise BadRequest("demand_class must be high, medium, or low.")
        demand = pd.to_numeric(df.get("predicted_demand"), errors="coerce")
        reorder = pd.to_numeric(df.get("reorder_point_units"), errors="coerce")
        if demand_class == "high": df = df[demand >= reorder]
        elif demand_class == "low": df = df[demand < reorder * .5]
        else: df = df[(demand >= reorder * .5) & (demand < reorder)]

    if start_date or end_date:
        if "date" not in df.columns:
            from werkzeug.exceptions import BadRequest
            raise BadRequest("Date filtering is unavailable for this dataset.")

        df = df.copy()
        df["date"] = pd.to_datetime(df["date"], errors="coerce")

        try:
            start = pd.to_datetime(start_date, errors="raise") if start_date else None
            end = pd.to_datetime(end_date, errors="raise") if end_date else None
        except (ValueError, TypeError):
            from werkzeug.exceptions import BadRequest
            raise BadRequest("Invalid date. Use YYYY-MM-DD.")
        if start is not None and end is not None and end < start:
            from werkzeug.exceptions import BadRequest
            raise BadRequest("End date must be on or after start date.")
        if start is not None:
            df = df[df["date"] >= start]
        if end is not None:
            df = df[df["date"] < end + pd.Timedelta(days=1)]

    return df


# Public site and account access
@app.route("/", methods=["GET"])
def home():
    if session.get("role") == "admin":
        return redirect(url_for("analytics_dashboard"))
    if session.get("role") == "customer":
        return redirect(url_for("customer_dashboard"))
    if session.get("role") == "delivery_agent":
        return redirect(url_for("delivery_agent_dashboard"))
    return render_template("landing.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    errors=[]
    values={"full_name":"", "username":"", "email":""}
    if request.method == "POST":
        values={key:request.form.get(key, "").strip() for key in values}
        password=request.form.get("password", "")
        confirmation=request.form.get("confirm_password", "")
        if not values["full_name"] or len(values["full_name"]) > 120: errors.append("Enter your full name (up to 120 characters).")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}", values["username"]): errors.append("Username must be 3–40 characters using letters, numbers, dots, underscores, or hyphens.")
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", values["email"]) or len(values["email"]) > 254: errors.append("Enter a valid email address.")
        if len(password) < 10 or len(password) > 256: errors.append("Password must contain at least 10 characters.")
        if password != confirmation: errors.append("Password confirmation does not match.")
        if not errors:
            try:
                portal_storage.create_customer(values["full_name"], values["username"], values["email"], password)
                return render_template("register.html", values=values, errors=[], registered=True)
            except sqlite3.IntegrityError:
                errors.append("That username or email address is already registered.")
            except Exception:
                app.logger.exception("Customer registration failed")
                errors.append("Registration could not be completed. Please try again.")
    return render_template("register.html", values=values, errors=errors, registered=False)


@app.route("/login", methods=["GET", "POST"])
def login():
    error=None
    next_url=safe_next_url(request.args.get("next") or request.form.get("next", ""))
    if request.method == "POST":
        username=request.form.get("username", "").strip()
        password=request.form.get("password", "")
        try:
            user=portal_storage.authenticate_user(username, password)
        except Exception:
            app.logger.exception("Account authentication lookup failed")
            user=None
        if user:
            session.clear()
            session["user_id"]=user["id"]
            session["username"]=user["username"]
            session["full_name"]=user["full_name"]
            session["role"]=user["role"]
            session["session_version"]=int(user.get("session_version",1))
            session["csrf_token"]=secrets.token_urlsafe(32)
            session.permanent=True
            destination={
                "admin":url_for("admin_dashboard"),
                "customer":url_for("customer_dashboard"),
            }[user["role"]]
            return redirect(next_url or destination)
        error="Invalid username or password."
    return render_template("login.html", error=error, next_url=next_url or "")


@app.route("/delivery-agent/login", methods=["GET","POST"])
def delivery_agent_login():
    if session.get("role")=="delivery_agent":
        return redirect(url_for("delivery_agent_dashboard"))
    error=None
    if request.method=="POST":
        identifier=request.form.get("identifier","").strip()
        password=request.form.get("password","")
        if not identifier or len(identifier)>254 or not password:
            error="Enter your registered username or email and password."
        else:
            try:
                agent=portal_storage.authenticate_delivery_agent(identifier,password)
            except sqlite3.Error:
                app.logger.exception("Delivery agent authentication lookup failed")
                error="Sign in is temporarily unavailable. Please try again."
            else:
                if agent:
                    session.clear()
                    session["user_id"]=agent["id"]
                    session["username"]=agent["username"]
                    session["full_name"]=agent["full_name"]
                    session["role"]="delivery_agent"
                    session["session_version"]=int(agent["session_version"])
                    session["csrf_token"]=secrets.token_urlsafe(32)
                    session.permanent=True
                    return redirect(url_for("delivery_agent_dashboard"))
                error="Invalid credentials or this account is not active."
    return render_template("delivery_agent_login.html",error=error)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/delivery-agent/logout",methods=["POST"])
def delivery_agent_logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/delivery-agent/dashboard",methods=["GET"])
def delivery_agent_dashboard():
    return render_template("delivery_agent_dashboard.html",agent_name=session.get("full_name","Delivery Agent"))


@app.route("/dashboard", methods=["GET"])
def analytics_dashboard():
    return render_template("index.html")


def customer_catalogue_rows(con=None):
    sales=load_historical_sales()
    products=load_products()
    required={"date", "product_id", "store_id", "ending_stock_units"}
    if sales is None or not required.issubset(sales.columns):
        raise ValueError("Recorded product availability data is unavailable.")
    data=sales.copy()
    data["date"]=pd.to_datetime(data["date"], errors="coerce")
    data["ending_stock_units"]=pd.to_numeric(data["ending_stock_units"], errors="coerce")
    data=data.dropna(subset=["date", "product_id", "store_id", "ending_stock_units"])
    data=data[data.product_id.astype(str).str.strip().ne("") & data.store_id.astype(str).str.strip().ne("")]
    data=data[data.ending_stock_units >= 0]
    data=data.sort_values("date").drop_duplicates(["product_id", "store_id"], keep="last")
    if products is not None:
        data=data.merge(products.drop_duplicates("product_id"), on="product_id", how="left", suffixes=("", "_master"))
        for field in ("product_name", "category", "brand"):
            master=field+"_master"
            if master in data:
                data[field]=data[master].fillna(data[field] if field in data else "")
    else:
        for field in ("product_name", "category", "brand"):
            if field not in data: data[field]=""
    if "reorder_point_units" in data:
        data["reorder_point_units"]=pd.to_numeric(data.reorder_point_units, errors="coerce")
    reserved={}
    if con is not None:
        for row in con.execute("SELECT product_id,store_id,SUM(requested_quantity) AS quantity FROM customer_orders WHERE status IN ('Pending','Approved','Confirmed','Processing','Packed','Shipped','Delivered') GROUP BY product_id,store_id"):
            reserved[(row["product_id"], row["store_id"])]=int(row["quantity"])
    records=[]
    for row in data.to_dict(orient="records"):
        sku=str(row["product_id"]);store=str(row["store_id"])
        recorded=int(row["ending_stock_units"])
        outstanding=reserved.get((sku,store), 0)
        available=max(0, recorded-outstanding)
        reorder=row.get("reorder_point_units")
        reorder=None if pd.isna(reorder) else int(reorder)
        status="Out of stock" if available <= 0 else ("Low stock" if reorder is not None and available <= reorder else "Available")
        records.append({"product_id":sku,"product_name":str(row.get("product_name") or ""),"category":str(row.get("category") or ""),"brand":str(row.get("brand") or ""),"store_id":store,"recorded_stock":recorded,"reserved_quantity":outstanding,"available_stock":available,"reorder_point":reorder,"availability_status":status,"stock_as_of":row["date"].strftime("%Y-%m-%d")})
    return records


def order_json(row):
    return {key:row[key] for key in ("order_id","customer_id","customer_name","username","email","product_id","product_name","store_id","requested_quantity","order_date","status","created_at","updated_at") if key in row.keys()}


def validate_delivery_details(body, account):
    raw=body.get("delivery", body)
    if not isinstance(raw,dict): raise ValueError("Delivery details must be an object.")
    fields={"contact_number":"Contact number","house_flat":"House or flat","street_area":"Street or area","city":"City","state":"State","pin_code":"Postal code"}
    values={}
    for key,label in fields.items():
        value=raw.get(key)
        if not isinstance(value,str): raise ValueError(f"{label} is required.")
        value=value.strip()
        if not value or len(value)>120 or any(ord(c)<32 for c in value): raise ValueError(f"Enter a valid {label.lower()} (maximum 120 characters).")
        values[key]=value
    digits=re.sub(r"\D","",values["contact_number"])
    if not re.fullmatch(r"[+0-9() .-]+",values["contact_number"]) or not 7<=len(digits)<=15:
        raise ValueError("Enter a valid contact number containing 7 to 15 digits.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{2,11}",values["pin_code"]):
        raise ValueError("Enter a valid postal code (3 to 12 letters, digits, spaces or hyphens).")
    landmark=raw.get("landmark","")
    if not isinstance(landmark,str) or len(landmark.strip())>120 or any(ord(c)<32 for c in landmark):
        raise ValueError("Landmark must be text up to 120 characters.")
    values.update(full_name=account["full_name"],email=account["email"],landmark=landmark.strip())
    fingerprint=hashlib.sha256(json.dumps({k:values[k] for k in fields}|{"landmark":values["landmark"]},sort_keys=True).encode()).hexdigest()
    return values,fingerprint


def insert_delivery_snapshot(con,order_id,details,now):
    con.execute("""INSERT INTO customer_order_delivery(order_id,full_name,email,contact_number,house_flat,street_area,city,state,pin_code,landmark,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",(order_id,details["full_name"],details["email"],details["contact_number"],details["house_flat"],details["street_area"],details["city"],details["state"],details["pin_code"],details["landmark"],now,now))


def record_delivery_assignment_event(con,*,assignment_id,from_status,to_status,changed_at,actor_role,actor_id,note=None,outcome=None,outcome_confirmed=False):
    con.execute(
        "INSERT INTO delivery_assignment_events(assignment_id,from_status,to_status,changed_at,actor_role,actor_id,note,outcome,outcome_confirmed) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (assignment_id,from_status,to_status,changed_at,actor_role,actor_id,note,outcome,int(outcome_confirmed)),
    )


def cancel_active_delivery_assignments(con,order_id,changed_at,actor_role,actor_id,note):
    assignments=con.execute(
        "SELECT assignment_id,status FROM delivery_assignments WHERE order_id=? AND status IN ('Assigned','Accepted','In Transit')",
        (order_id,),
    ).fetchall()
    for assignment in assignments:
        con.execute(
            "UPDATE delivery_assignments SET status='Cancelled',updated_at=? WHERE assignment_id=?",
            (changed_at,assignment["assignment_id"]),
        )
        record_delivery_assignment_event(
            con,assignment_id=assignment["assignment_id"],from_status=assignment["status"],to_status="Cancelled",
            changed_at=changed_at,actor_role=actor_role,actor_id=actor_id,note=note,
        )


@app.route("/customer", methods=["GET"])
def customer_dashboard():
    return render_template("customer.html", customer_name=session.get("full_name", "Customer"))


@app.route("/customer/profile", methods=["GET"])
def customer_profile_page():
    try:
        profile=portal_storage.get_customer_profile(int(session["user_id"]))
    except sqlite3.Error:
        app.logger.exception("Customer profile lookup failed")
        abort(503)
    if profile is None:
        session.clear()
        return redirect(url_for("login"))
    return render_template("customer_profile.html", profile=profile)


@app.route("/api/customer/profile", methods=["GET","PUT"])
def customer_profile_api():
    user_id=int(session["user_id"])
    if request.method == "GET":
        try:
            profile=portal_storage.get_customer_profile(user_id)
        except sqlite3.Error:
            app.logger.exception("Customer profile API lookup failed")
            return jsonify({"error":"Unable to load account details."}),500
        if profile is None:return jsonify({"error":"Customer account not found."}),404
        return jsonify({"profile":profile})

    body=request.get_json(silent=True) or {}
    full_name_value=body.get("full_name", "")
    email_value=body.get("email", "")
    if not isinstance(full_name_value,str) or not isinstance(email_value,str):
        return jsonify({"error":"Full name and email address must be text values."}),400
    full_name=full_name_value.strip()
    email=email_value.strip().lower()
    if not full_name or len(full_name)>120:
        return jsonify({"error":"Full name is required and must be at most 120 characters."}),400
    if len(email)>254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",email):
        return jsonify({"error":"Enter a valid email address."}),400
    try:
        portal_storage.update_customer_profile(user_id,full_name,email)
    except sqlite3.IntegrityError:
        return jsonify({"error":"That email address is already in use."}),409
    except LookupError:
        return jsonify({"error":"Customer account not found."}),404
    except sqlite3.Error:
        app.logger.exception("Customer profile update failed")
        return jsonify({"error":"Unable to save profile changes."}),500
    session["full_name"]=full_name
    return jsonify({"profile":{"full_name":full_name,"username":session.get("username"),"email":email,"role":"customer"},"message":"Profile updated successfully."})


@app.route("/api/customer/profile/password", methods=["POST"])
def customer_change_password_api():
    body=request.get_json(silent=True) or {}
    current_password=body.get("current_password", "")
    new_password=body.get("new_password", "")
    confirmation=body.get("confirm_password", "")
    if not isinstance(current_password,str) or not current_password:
        return jsonify({"error":"Enter your current password."}),400
    if not isinstance(new_password,str) or len(new_password)<10 or len(new_password)>256:
        return jsonify({"error":"New password must contain 10 to 256 characters."}),400
    if new_password != confirmation:
        return jsonify({"error":"New password confirmation does not match."}),400
    try:
        updated=portal_storage.change_customer_password(int(session["user_id"]),current_password,new_password)
    except sqlite3.Error:
        app.logger.exception("Customer password change failed")
        return jsonify({"error":"Unable to update password."}),500
    if not updated:return jsonify({"error":"Current password is incorrect."}),400
    session.clear()
    return jsonify({"message":"Password changed. Sign in again with your new password."})


@app.route("/api/customer/products", methods=["GET"])
def customer_products_api():
    con=portal_storage.connect()
    try:
        rows=customer_catalogue_rows(con)
    except ValueError as error:
        return jsonify({"error":str(error)}),404
    finally:
        con.close()
    try:
        page = int(request.args.get("page", "1"))
        page_size = int(request.args.get("page_size", "50"))
    except (TypeError, ValueError):
        return jsonify({"error": "page and page_size must be integers."}), 400
    if page < 1 or page_size < 1:
        return jsonify({"error": "page and page_size must be positive."}), 400
    page_size = min(page_size, 50)

    query=request.args.get("q", "").strip().casefold()
    category=request.args.get("category", "").strip().casefold()
    store=request.args.get("store_id", "").strip().casefold()
    product_id=request.args.get("product_id", "").strip().casefold()
    categories = sorted({r["category"] for r in rows if r["category"]})
    if query: rows=[r for r in rows if query in r["product_id"].casefold() or query in r["product_name"].casefold()]
    if category: rows=[r for r in rows if r["category"].casefold() == category]
    if store: rows=[r for r in rows if store in r["store_id"].casefold()]
    if product_id: rows=[r for r in rows if product_id in r["product_id"].casefold()]
    total_records = len(rows)
    total_pages = (total_records + page_size - 1) // page_size
    page = min(page, max(total_pages, 1))
    start = (page - 1) * page_size
    page_rows = rows[start:start + page_size]
    return jsonify({"products":page_rows,"total_records":total_records,"page":page,"page_size":page_size,"total_pages":total_pages,"categories":categories,"stock_basis":"Recorded ending stock from each product/store's latest historical business date; pending and approved requests reserved.","stock_as_of":max((row["stock_as_of"] for row in rows), default=None)})


def fetch_my_order(order_id, customer_id):
    con=portal_storage.connect()
    try:
        return con.execute("SELECT * FROM customer_orders WHERE order_id=? AND customer_id=?",(order_id,customer_id)).fetchone()
    finally: con.close()


@app.route("/api/customer/orders", methods=["GET", "POST"])
def customer_orders_api():
    customer_id=int(session["user_id"])
    con=portal_storage.connect()
    try:
        if request.method == "GET":
            status=request.args.get("status", "").strip()
            query=request.args.get("q", "").strip()
            if status and status not in {"Pending","Approved","Rejected","Cancelled","Confirmed","Processing","Packed","Shipped","Delivered"}:
                return jsonify({"error":"Invalid order status filter."}),400
            sql="SELECT * FROM customer_orders WHERE customer_id=?";args=[customer_id]
            if status: sql+=" AND status=?";args.append(status)
            if query: sql+=" AND (order_id LIKE ? OR product_id LIKE ? OR product_name LIKE ?)";args.extend([f"%{query}%"]*3)
            sql+=" ORDER BY created_at DESC"
            rows=[order_json(row) for row in con.execute(sql,args)]
            return jsonify({"orders":rows,"total_records":len(rows)})

        body=request.get_json(silent=True) or request.form
        sku=str(body.get("product_id", "")).strip()
        store=str(body.get("store_id", "")).strip()
        qty_text=str(body.get("quantity", body.get("requested_quantity", ""))).strip()
        client_request_id=request.headers.get("Idempotency-Key","").strip() or str(body.get("client_request_id","")).strip()
        if not sku or not store or not re.fullmatch(r"[1-9][0-9]{0,5}", qty_text):
            return jsonify({"error":"Select an available product and store, and enter a whole quantity greater than zero."}),400
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}",client_request_id):
            return jsonify({"error":"A valid order request key is required. Please retry the order."}),400
        quantity=int(qty_text)
        account=con.execute("SELECT full_name,email FROM users WHERE id=? AND role='customer'",(customer_id,)).fetchone()
        if account is None:return jsonify({"error":"Customer account not found."}),404
        try: delivery,fingerprint=validate_delivery_details(body,account)
        except ValueError as error:return jsonify({"error":str(error)}),400
        con.execute("BEGIN IMMEDIATE")
        existing=con.execute("SELECT * FROM customer_order_requests WHERE customer_id=? AND request_id=?",(customer_id,client_request_id)).fetchone()
        if existing is not None:
            if (existing["product_id"],existing["store_id"],int(existing["requested_quantity"])) != (sku,store,quantity):
                con.rollback()
                return jsonify({"error":"This order request key was already used for a different order."}),409
            if existing["delivery_fingerprint"] and existing["delivery_fingerprint"] != fingerprint:
                con.rollback()
                return jsonify({"error":"This order request key was already used with different delivery details."}),409
            if existing["outcome"] == "Unavailable":
                con.commit()
                message=f"Only {existing['available_quantity']} unreserved units were recorded as available. The order was not confirmed."
                return jsonify({"error":message,"order_confirmed":False,"idempotent_replay":True,"availability":{"requested_quantity":quantity,"available_quantity":int(existing["available_quantity"]),"stock_as_of":existing["stock_as_of"]}}),409
            order=con.execute("SELECT * FROM customer_orders WHERE order_id=? AND customer_id=?",(existing["order_id"],customer_id)).fetchone()
            if order is None:
                con.rollback();return jsonify({"error":"The prior order request record is incomplete. Contact support."}),409
            snapshot=con.execute("SELECT 1 FROM customer_order_delivery WHERE order_id=?",(order["order_id"],)).fetchone()
            if snapshot is None:
                insert_delivery_snapshot(con,order["order_id"],delivery,datetime.now(timezone.utc).isoformat())
                con.execute("UPDATE customer_order_requests SET delivery_fingerprint=? WHERE customer_id=? AND request_id=?",(fingerprint,customer_id,client_request_id))
            con.commit()
            replay_message=(f"Order {order['order_id']} is already confirmed. Its quantity remains reserved against recorded stock; physical inventory has not been updated." if order["status"]=="Confirmed" else f"This request was already processed. Order {order['order_id']} currently has status {order['status']}; no additional order was created.")
            return jsonify({"order":order_json(order),"idempotent_replay":True,"message":replay_message}),200
        rows=customer_catalogue_rows(con)
        product=next((row for row in rows if row["product_id"] == sku and row["store_id"] == store), None)
        if product is None:
            now=datetime.now(timezone.utc).isoformat();message="No recorded availability exists for this product and store. The order was not confirmed."
            con.execute("INSERT INTO customer_order_requests(customer_id,request_id,product_id,store_id,requested_quantity,outcome,available_quantity,stock_as_of,created_at,delivery_fingerprint) VALUES(?,?,?,?,?,'Unavailable',0,NULL,?,?)",(customer_id,client_request_id,sku,store,quantity,now,fingerprint))
            portal_storage.create_customer_notification(con,customer_id=customer_id,event_key=f"order-unavailable:{client_request_id}",event_type="OrderUnavailable",order_id=None,title="Product unavailable",message=message,created_at=now)
            con.commit();return jsonify({"error":message,"availability":{"requested_quantity":quantity,"available_quantity":0,"stock_as_of":None},"order_confirmed":False}),404
        if quantity > product["available_stock"]:
            message=f"Only {product['available_stock']} unreserved units are currently recorded as available. The order was not confirmed."
            now=datetime.now(timezone.utc).isoformat()
            con.execute("INSERT INTO customer_order_requests(customer_id,request_id,product_id,store_id,requested_quantity,outcome,available_quantity,stock_as_of,created_at,delivery_fingerprint) VALUES(?,?,?,?,?,'Unavailable',?,?,?,?)",(customer_id,client_request_id,sku,store,quantity,int(product["available_stock"]),product["stock_as_of"],now,fingerprint))
            portal_storage.create_customer_notification(con,customer_id=customer_id,event_key=f"order-unavailable:{client_request_id}",event_type="OrderUnavailable",order_id=None,title="Product unavailable",message=message,created_at=now)
            con.commit()
            return jsonify({"error":message,"availability":{"requested_quantity":quantity,"available_quantity":int(product["available_stock"]),"stock_as_of":product["stock_as_of"]},"order_confirmed":False}),409
        now=datetime.now(timezone.utc).isoformat()
        order_id="SW-"+uuid.uuid4().hex.upper()
        portal_storage.create_order_record(con,order_id=order_id,customer_id=customer_id,product_id=sku,product_name=product["product_name"] or sku,store_id=store,quantity=quantity,order_date=datetime.now(timezone.utc).date().isoformat(),now=now,client_request_id=client_request_id)
        insert_delivery_snapshot(con,order_id,delivery,now)
        con.execute("INSERT INTO customer_order_requests(customer_id,request_id,product_id,store_id,requested_quantity,outcome,order_id,available_quantity,stock_as_of,created_at,delivery_fingerprint) VALUES(?,?,?,?,?,'Confirmed',?,?,?,?,?)",(customer_id,client_request_id,sku,store,quantity,order_id,int(product["available_stock"]),product["stock_as_of"],now,fingerprint))
        portal_storage.record_order_event(con,order_id=order_id,from_status=None,to_status="Confirmed",changed_at=now,actor_user_id=customer_id,available_stock_at_confirmation=int(product["available_stock"]),note="Customer order placed and automatically confirmed. Quantity reserved against recorded stock; no physical inventory transaction was recorded.")
        portal_storage.create_customer_notification(con,customer_id=customer_id,event_key=f"order-confirmed:{order_id}",event_type="OrderConfirmed",order_id=order_id,title="Order confirmed",message=f"Order {order_id} is confirmed for {quantity} units of {product['product_name'] or sku}.",created_at=now)
        con.commit()
        row=con.execute("SELECT * FROM customer_orders WHERE order_id=? AND customer_id=?",(order_id,customer_id)).fetchone()
        return jsonify({"order":order_json(row),"notification_created":True,"message":f"Order {order_id} confirmed. {quantity} units are reserved against the latest recorded stock snapshot; physical inventory has not been updated."}),201
    except sqlite3.Error:
        con.rollback()
        app.logger.exception("Customer order request could not be stored")
        return jsonify({"error":"Unable to save the order request. Please retry."}),500
    except ValueError as error:
        con.rollback();return jsonify({"error":str(error)}),404
    finally:
        con.close()


@app.route("/api/customer/orders/<order_id>", methods=["GET"])
def customer_order_detail(order_id):
    row=fetch_my_order(order_id,int(session["user_id"]))
    if row is None:return jsonify({"error":"Order not found."}),404
    con=portal_storage.connect()
    try:
        events=[dict(event) for event in con.execute("SELECT event_id,from_status,to_status,changed_at,note,available_stock_at_confirmation,actor_role,actor_name FROM customer_order_events WHERE order_id=? ORDER BY event_id",(order_id,))]
    finally:con.close()
    con=portal_storage.connect()
    try:
        delivery=con.execute("SELECT full_name,email,contact_number,house_flat,street_area,city,state,pin_code,landmark FROM customer_order_delivery WHERE order_id=?",(order_id,)).fetchone()
        assignment=con.execute("""SELECT a.status AS assignment_status,da.full_name,da.username,da.status AS agent_status FROM delivery_assignments a JOIN delivery_agents da ON da.id=a.agent_id WHERE a.order_id=? ORDER BY a.assignment_id DESC LIMIT 1""",(order_id,)).fetchone()
    finally:con.close()
    reached={event["to_status"]:event for event in events}
    stages=["Confirmed","Processing","Packed","Shipped","Delivered"]
    timeline=[{"label":"Order Placed","complete":True,"timestamp":row["created_at"]}]
    for stage in stages:
        event=reached.get(stage)
        timeline.append({"label":"Order Confirmed" if stage=="Confirmed" else "Order "+stage,"complete":event is not None,"timestamp":event["changed_at"] if event else None,"note":event["note"] if event else None})
    if row["status"]=="Cancelled":
        event=reached.get("Cancelled")
        timeline.append({"label":"Cancelled","complete":True,"timestamp":event["changed_at"] if event else row["updated_at"],"note":event["note"] if event else None})
    verified_agent={"name":assignment["full_name"],"username":assignment["username"],"assignment_status":assignment["assignment_status"]} if assignment and assignment["agent_status"]=="active" and assignment["assignment_status"] in {"Assigned","Accepted","In Transit","Completed"} else None
    return jsonify({"order":order_json(row),"delivery":dict(delivery) if delivery else None,"delivery_agent":verified_agent,"history":events,"timeline":timeline})


@app.route("/api/customer/orders/<order_id>/delivery", methods=["PUT"])
def update_customer_delivery(order_id):
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        owner=int(session["user_id"])
        row=con.execute("SELECT status FROM customer_orders WHERE order_id=? AND customer_id=?",(order_id,owner)).fetchone()
        if row is None:con.rollback();return jsonify({"error":"Order not found."}),404
        if row["status"] not in {"Confirmed","Processing","Packed"}:
            con.rollback();return jsonify({"error":"Delivery details can no longer be edited after shipment or completion."}),409
        account=con.execute("SELECT full_name,email FROM users WHERE id=?",(owner,)).fetchone()
        try:details,_=validate_delivery_details(request.get_json(silent=True) or {},account)
        except ValueError as error:con.rollback();return jsonify({"error":str(error)}),400
        now=datetime.now(timezone.utc).isoformat()
        con.execute("""INSERT INTO customer_order_delivery(order_id,full_name,email,contact_number,house_flat,street_area,city,state,pin_code,landmark,created_at,updated_at)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET full_name=excluded.full_name,email=excluded.email,contact_number=excluded.contact_number,house_flat=excluded.house_flat,street_area=excluded.street_area,city=excluded.city,state=excluded.state,pin_code=excluded.pin_code,landmark=excluded.landmark,updated_at=excluded.updated_at""",
          (order_id,details["full_name"],details["email"],details["contact_number"],details["house_flat"],details["street_area"],details["city"],details["state"],details["pin_code"],details["landmark"],now,now))
        con.commit();return jsonify({"message":"Delivery details saved for this order."})
    except sqlite3.Error:
        con.rollback();app.logger.exception("Customer delivery details update failed");return jsonify({"error":"Unable to update delivery details."}),500
    finally:con.close()


@app.route("/api/customer/orders/<order_id>/cancel", methods=["POST"])
def cancel_customer_order(order_id):
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        owner_id=int(session["user_id"])
        row=con.execute("SELECT status FROM customer_orders WHERE order_id=? AND customer_id=?",(order_id,owner_id)).fetchone()
        if row is None:
            con.rollback();return jsonify({"error":"Order not found or no longer eligible for cancellation."}),404
        old_status=row["status"]
        if old_status not in {"Pending","Confirmed","Processing","Packed"}:
            con.rollback();return jsonify({"error":"Orders can only be cancelled before shipment."}),409
        now=datetime.now(timezone.utc).isoformat()
        cur=con.execute("UPDATE customer_orders SET status='Cancelled',updated_at=? WHERE order_id=? AND customer_id=? AND status=?",(now,order_id,owner_id,old_status))
        if cur.rowcount:
            portal_storage.record_order_event(con,order_id=order_id,from_status=old_status,to_status="Cancelled",changed_at=now,actor_user_id=owner_id,note="Customer cancelled the order. Reserved quantity released; physical inventory was not changed.")
            portal_storage.create_customer_notification(con,customer_id=owner_id,event_key=f"order-cancelled:{order_id}",event_type="OrderCancelled",order_id=order_id,title="Order cancelled",message=f"Order {order_id} was cancelled. Its stock reservation has been released.",created_at=now)
            cancel_active_delivery_assignments(con,order_id,now,"customer",owner_id,"Order cancelled by the customer.")
        con.commit()
        if not cur.rowcount:return jsonify({"error":"Order not found or no longer eligible for cancellation."}),404
        return jsonify({"order_id":order_id,"status":"Cancelled","message":f"Order {order_id} cancelled. Its reservation has been released."})
    except sqlite3.Error:
        con.rollback();app.logger.exception("Customer order cancellation failed");return jsonify({"error":"Unable to cancel the order."}),500
    finally:con.close()


@app.route("/api/customer/notifications", methods=["GET"])
def customer_order_notifications_api():
    con=portal_storage.connect()
    try:
        customer_id=int(session["user_id"])
        rows=[dict(row) for row in con.execute("SELECT id,event_key,event_type,order_id,title,message,created_at,is_read FROM customer_notifications WHERE customer_id=? ORDER BY created_at DESC,id DESC LIMIT 100",(customer_id,))]
        unread=int(con.execute("SELECT COUNT(*) FROM customer_notifications WHERE customer_id=? AND is_read=0",(customer_id,)).fetchone()[0])
        return jsonify({"notifications":rows,"unread_count":unread,"total_records":len(rows)})
    finally:con.close()


@app.route("/api/customer/notifications/<int:notification_id>/read", methods=["POST"])
def mark_customer_notification_read(notification_id):
    con=portal_storage.connect()
    try:
        cur=con.execute("UPDATE customer_notifications SET is_read=1 WHERE id=? AND customer_id=?",(notification_id,int(session["user_id"])))
        if not cur.rowcount:return jsonify({"error":"Notification not found."}),404
        return jsonify({"notification_id":notification_id,"is_read":True})
    finally:con.close()


@app.route("/api/customer/notifications/read-all", methods=["POST"])
def mark_all_customer_notifications_read():
    con=portal_storage.connect()
    try:
        cur=con.execute("UPDATE customer_notifications SET is_read=1 WHERE customer_id=? AND is_read=0",(int(session["user_id"]),))
        return jsonify({"updated":cur.rowcount,"unread_count":0})
    finally:con.close()


@app.route("/api/admin/orders", methods=["GET"])
def admin_orders_api():
    status=request.args.get("status", "").strip()
    if status and status not in {"Pending","Approved","Rejected","Cancelled","Confirmed","Processing","Packed","Shipped","Delivered"}:return jsonify({"error":"Invalid order status filter."}),400
    query=request.args.get("q", "").strip()
    store=request.args.get("store_id", "").strip()
    start=request.args.get("start_date", request.args.get("start", "")).strip()
    end=request.args.get("end_date", request.args.get("end", "")).strip()
    sort=request.args.get("sort", "created_at").strip()
    direction=request.args.get("direction", "desc").strip().lower()
    sort_fields={"created_at":"o.created_at","order_date":"o.order_date","order_id":"o.order_id","customer":"u.username","product":"o.product_name","quantity":"o.requested_quantity","status":"o.status","store":"o.store_id"}
    if sort not in sort_fields:return jsonify({"error":"Invalid order sort field."}),400
    if direction not in {"asc","desc"}:return jsonify({"error":"Sort direction must be asc or desc."}),400
    try:
        start_value=pd.to_datetime(start,errors="raise").date().isoformat() if start else ""
        end_value=pd.to_datetime(end,errors="raise").date().isoformat() if end else ""
    except (ValueError,TypeError):return jsonify({"error":"Date filters must use valid calendar dates."}),400
    if start_value and end_value and end_value < start_value:return jsonify({"error":"End date must be on or after start date."}),400
    try:
        page=int(request.args.get("page", "1"));per_page=int(request.args.get("per_page", "25"))
    except ValueError:return jsonify({"error":"Page and page size must be whole numbers."}),400
    if page < 1 or per_page < 1 or per_page > 100:return jsonify({"error":"Page must be positive and page size must be from 1 to 100."}),400
    con=portal_storage.connect()
    try:
        where=[];args=[]
        if status:where.append("o.status=?");args.append(status)
        if store:where.append("o.store_id=?");args.append(store)
        if start_value:where.append("o.order_date>=?");args.append(start_value)
        if end_value:where.append("o.order_date<=?");args.append(end_value)
        if query:
            where.append("(o.order_id LIKE ? OR u.username LIKE ? OR u.full_name LIKE ? OR u.email LIKE ? OR o.product_id LIKE ? OR o.product_name LIKE ?)")
            args.extend([f"%{query}%"]*6)
        condition=(" WHERE "+" AND ".join(where)) if where else ""
        base=" FROM customer_orders o JOIN users u ON u.id=o.customer_id"+condition
        total=int(con.execute("SELECT COUNT(*)"+base,args).fetchone()[0])
        offset=(page-1)*per_page
        sql="SELECT o.*,u.full_name AS customer_name,u.username,u.email"+base+f" ORDER BY {sort_fields[sort]} {direction.upper()},o.order_id ASC LIMIT ? OFFSET ?"
        rows=[order_json(row) for row in con.execute(sql,[*args,per_page,offset])]
        summary={row["status"].lower():int(row["count"]) for row in con.execute("SELECT status,COUNT(*) AS count FROM customer_orders GROUP BY status")}
        return jsonify({"orders":rows,"total_records":total,"page":page,"per_page":per_page,"total_pages":(total+per_page-1)//per_page,"summary":{"total":sum(summary.values()),"pending":summary.get("pending",0),"approved":summary.get("approved",0),"rejected":summary.get("rejected",0),"cancelled":summary.get("cancelled",0),"confirmed":summary.get("confirmed",0)}})
    finally:con.close()


@app.route("/api/admin/orders/summary", methods=["GET"])
def admin_orders_summary_api():
    con=portal_storage.connect()
    try:
        counts={row["status"].lower():int(row["count"]) for row in con.execute("SELECT status,COUNT(*) AS count FROM customer_orders GROUP BY status")}
        return jsonify({"total":sum(counts.values()),"pending":counts.get("pending",0),"approved":counts.get("approved",0),"rejected":counts.get("rejected",0),"cancelled":counts.get("cancelled",0),"confirmed":counts.get("confirmed",0)})
    finally:con.close()


@app.route("/api/admin/orders/<order_id>", methods=["GET"])
def admin_order_detail_api(order_id):
    con=portal_storage.connect()
    try:
        row=con.execute("SELECT o.*,u.full_name AS customer_name,u.username,u.email FROM customer_orders o JOIN users u ON u.id=o.customer_id WHERE o.order_id=?",(order_id,)).fetchone()
        if row is None:return jsonify({"error":"Order not found."}),404
        events=[dict(event) for event in con.execute("SELECT e.event_id,e.from_status,e.to_status,e.changed_at,e.actor_user_id,e.actor_role,e.actor_name,e.available_stock_at_review,e.available_stock_at_confirmation,e.note,u.username AS actor_username FROM customer_order_events e LEFT JOIN users u ON u.id=e.actor_user_id WHERE e.order_id=? ORDER BY e.event_id",(order_id,))]
        saved_stock=next((event["available_stock_at_confirmation"] for event in reversed(events) if event["available_stock_at_confirmation"] is not None),None)
        stock_context={"available_units":saved_stock,"basis":"recorded immediately before order confirmation" if saved_stock is not None else "unavailable"}
        if saved_stock is None:
            saved_stock=next((event["available_stock_at_review"] for event in reversed(events) if event["available_stock_at_review"] is not None),None)
            if saved_stock is not None:stock_context={"available_units":saved_stock,"basis":"recorded at the most recent legacy admin review"}
        if saved_stock is None and row["status"] in {"Pending","Confirmed","Processing","Packed","Shipped","Delivered"}:
            try:
                product=next((item for item in customer_catalogue_rows(con) if item["product_id"]==row["product_id"] and item["store_id"]==row["store_id"]),None)
                if product is not None:
                    reserved=int(con.execute("SELECT COALESCE(SUM(requested_quantity),0) FROM customer_orders WHERE product_id=? AND store_id=? AND status IN ('Pending','Approved','Confirmed','Processing','Packed','Shipped','Delivered') AND order_id<>?",(row["product_id"],row["store_id"],order_id)).fetchone()[0])
                    stock_context={"available_units":max(0,int(product["recorded_stock"])-reserved),"basis":"calculated from current recorded stock, excluding other active reservations","stock_as_of":product["stock_as_of"]}
            except (ValueError,KeyError,TypeError):
                pass
        active_reservation=row["status"] in {"Pending","Approved","Confirmed","Processing","Packed","Shipped","Delivered"}
        return jsonify({"order":order_json(row),"history":events,"stock_context":stock_context,"reservation":{"quantity":int(row["requested_quantity"]) if active_reservation else 0,"active":active_reservation,"basis":"order quantity held against recorded stock; physical inventory is unchanged" if active_reservation else "no active reservation"}})
    finally:con.close()


@app.route("/api/admin/orders/<order_id>/cancel", methods=["POST"])
def cancel_admin_order(order_id):
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        row=con.execute("SELECT customer_id,status FROM customer_orders WHERE order_id=?",(order_id,)).fetchone()
        if row is None:
            con.rollback();return jsonify({"error":"Order not found."}),404
        if row["status"] not in {"Pending","Confirmed","Processing","Packed"}:
            con.rollback();return jsonify({"error":"Orders can only be cancelled before shipment."}),409
        now=datetime.now(timezone.utc).isoformat();admin_id=int(session["user_id"]);customer_id=int(row["customer_id"])
        con.execute("UPDATE customer_orders SET status='Cancelled',updated_at=? WHERE order_id=? AND status=?",(now,order_id,row["status"]))
        portal_storage.record_order_event(con,order_id=order_id,from_status=row["status"],to_status="Cancelled",changed_at=now,actor_user_id=admin_id,note="Administrator cancelled the order before shipment. Reservation released; physical inventory was not changed.")
        portal_storage.create_customer_notification(con,customer_id=customer_id,event_key=f"order-cancelled:{order_id}",event_type="OrderCancelled",order_id=order_id,title="Order cancelled",message=f"Order {order_id} was cancelled by the administrator. Its stock reservation has been released.",created_at=now)
        cancel_active_delivery_assignments(con,order_id,now,"admin",admin_id,"Order cancelled by an administrator.")
        con.commit()
        return jsonify({"order_id":order_id,"status":"Cancelled","message":"Order cancelled and reservation released. Physical inventory was not changed."})
    except sqlite3.Error:
        con.rollback();app.logger.exception("Admin order cancellation failed")
        return jsonify({"error":"Unable to cancel the order."}),500
    finally:con.close()


@app.route("/api/admin/delivery-orders/summary", methods=["GET"])
def admin_delivery_summary_api():
    con=portal_storage.connect()
    try:
        counts={row["status"].lower():int(row["count"]) for row in con.execute("SELECT status,COUNT(*) AS count FROM customer_orders GROUP BY status")}
        return jsonify({"total":sum(counts.values()),**{key:counts.get(key,0) for key in ("confirmed","processing","packed","shipped","delivered","cancelled")}})
    finally:con.close()


@app.route("/api/admin/delivery-orders", methods=["GET"])
def admin_delivery_orders_api():
    status=request.args.get("status","").strip();city=request.args.get("city","").strip();q=request.args.get("q","").strip()
    start=request.args.get("start_date","").strip();end=request.args.get("end_date","").strip()
    allowed={"Confirmed","Processing","Packed","Shipped","Delivered","Cancelled","Pending","Approved","Rejected"}
    if status and status not in allowed:return jsonify({"error":"Invalid delivery status filter."}),400
    try:
        start=pd.to_datetime(start,errors="raise").date().isoformat() if start else ""
        end=pd.to_datetime(end,errors="raise").date().isoformat() if end else ""
        page=int(request.args.get("page","1"));per=int(request.args.get("per_page","25"))
    except (ValueError,TypeError):return jsonify({"error":"Use valid dates and whole-number page values."}),400
    if start and end and end<start:return jsonify({"error":"End date must be on or after start date."}),400
    if page<1 or per<1 or per>100:return jsonify({"error":"Page must be positive and page size must be 1 to 100."}),400
    con=portal_storage.connect()
    try:
        where=[];args=[]
        if status:where.append("o.status=?");args.append(status)
        if city:where.append("d.city LIKE ?");args.append(f"%{city}%")
        if start:where.append("o.order_date>=?");args.append(start)
        if end:where.append("o.order_date<=?");args.append(end)
        if q:
            where.append("(o.order_id LIKE ? OR o.product_id LIKE ? OR o.product_name LIKE ? OR u.username LIKE ? OR u.full_name LIKE ? OR d.contact_number LIKE ? OR d.pin_code LIKE ?)")
            args.extend([f"%{q}%"]*7)
        clause=" WHERE "+" AND ".join(where) if where else ""
        base=" FROM customer_orders o JOIN users u ON u.id=o.customer_id LEFT JOIN customer_order_delivery d ON d.order_id=o.order_id"+clause
        total=int(con.execute("SELECT COUNT(*)"+base,args).fetchone()[0])
        records=[dict(r) for r in con.execute("SELECT o.order_id,o.product_id,o.product_name,o.store_id,o.requested_quantity,o.order_date,o.status,o.created_at,o.updated_at,u.full_name AS customer_name,u.username,u.email,d.contact_number,d.city,d.state,d.pin_code"+base+" ORDER BY o.created_at DESC,o.order_id LIMIT ? OFFSET ?",[*args,per,(page-1)*per])]
        return jsonify({"orders":records,"total_records":total,"page":page,"per_page":per,"total_pages":(total+per-1)//per})
    finally:con.close()


@app.route("/api/admin/delivery-orders/<order_id>", methods=["GET"])
def admin_delivery_order_detail_api(order_id):
    con=portal_storage.connect()
    try:
        order=con.execute("""SELECT o.*,u.full_name AS customer_name,u.username,u.email,d.full_name,d.contact_number,d.house_flat,d.street_area,d.city,d.state,d.pin_code,d.landmark,d.created_at AS delivery_created_at,d.updated_at AS delivery_updated_at,
            da.full_name AS agent_name,da.username AS agent_username,da.status AS agent_status,a.status AS assignment_status
            FROM customer_orders o JOIN users u ON u.id=o.customer_id LEFT JOIN customer_order_delivery d ON d.order_id=o.order_id
            LEFT JOIN delivery_assignments a ON a.assignment_id=(SELECT MAX(ax.assignment_id) FROM delivery_assignments ax WHERE ax.order_id=o.order_id)
            LEFT JOIN delivery_agents da ON da.id=a.agent_id WHERE o.order_id=?""",(order_id,)).fetchone()
        if order is None:return jsonify({"error":"Order not found."}),404
        history=[dict(e) for e in con.execute("SELECT e.event_id,e.from_status,e.to_status,e.changed_at,e.actor_user_id,e.actor_role,e.actor_name,e.note,u.username AS actor_username FROM customer_order_events e LEFT JOIN users u ON u.id=e.actor_user_id WHERE e.order_id=? ORDER BY e.event_id",(order_id,))]
        active=order["status"] in {"Pending","Approved","Confirmed","Processing","Packed","Shipped","Delivered"}
        assignment={"name":order["agent_name"],"username":order["agent_username"],"status":order["assignment_status"]} if order["agent_name"] and order["agent_status"]=="active" else None
        return jsonify({"order":order_json(order),"delivery":{k:order[k] for k in ("full_name","email","contact_number","house_flat","street_area","city","state","pin_code","landmark","delivery_created_at","delivery_updated_at") if k in order.keys()} if order["contact_number"] else None,"delivery_agent":assignment,"reservation":{"quantity":int(order["requested_quantity"]) if active else 0,"active":active,"basis":"Reserved against recorded stock; physical inventory is unchanged." if active else "No active reservation."},"history":history})
    finally:con.close()


@app.route("/api/admin/delivery-orders/<order_id>/status", methods=["POST"])
def admin_delivery_order_status_api(order_id):
    return update_admin_order_status(order_id)


@app.route("/api/admin/orders/<order_id>/status", methods=["POST"])
def update_admin_order_status(order_id):
    body=request.get_json(silent=True) or request.form
    new_status=str(body.get("status", "")).strip()
    note_value=body.get("note","")
    if not isinstance(note_value,str) or len(note_value)>500:return jsonify({"error":"Admin note must be text up to 500 characters."}),400
    note=note_value.strip()
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        row=con.execute("SELECT o.*,u.full_name,u.email FROM customer_orders o JOIN users u ON u.id=o.customer_id WHERE o.order_id=?",(order_id,)).fetchone()
        if row is None:con.rollback();return jsonify({"error":"Order not found."}),404
        delivery=con.execute("SELECT 1 FROM customer_order_delivery WHERE order_id=?",(order_id,)).fetchone()
        progression={"Confirmed":"Processing","Processing":"Packed","Packed":"Shipped","Shipped":"Delivered"}
        is_legacy_review=row["status"]=="Pending" and new_status in {"Approved","Rejected"}
        if not is_legacy_review and progression.get(row["status"])!=new_status:
            con.rollback();return jsonify({"error":"Invalid order status transition. Fulfillment must proceed Confirmed → Processing → Packed → Shipped → Delivered."}),409
        if new_status=="Delivered":
            active_assignment=con.execute(
                "SELECT 1 FROM delivery_assignments WHERE order_id=? AND status IN ('Assigned','Accepted','In Transit')",
                (order_id,),
            ).fetchone()
            if active_assignment:
                con.rollback()
                return jsonify({"error":"The assigned delivery agent must complete the delivery with a confirmed outcome first."}),409
        if not is_legacy_review and not delivery:
            con.rollback();return jsonify({"error":"Saved delivery details are required before fulfillment can advance."}),409
        if new_status not in {"Approved","Rejected","Processing","Packed","Shipped","Delivered"}:
            con.rollback();return jsonify({"error":"Invalid order status."}),400
        if new_status == "Approved":
            catalogue=customer_catalogue_rows(con)
            product=next((p for p in catalogue if p["product_id"] == row["product_id"] and p["store_id"] == row["store_id"]),None)
            other_reserved=con.execute("SELECT COALESCE(SUM(requested_quantity),0) FROM customer_orders WHERE product_id=? AND store_id=? AND status IN ('Pending','Approved','Confirmed','Processing','Packed','Shipped','Delivered') AND order_id<>?",(row["product_id"],row["store_id"],order_id)).fetchone()[0]
            if product is None or product["recorded_stock"]-int(other_reserved) < row["requested_quantity"]:
                con.rollback();return jsonify({"error":"Available recorded stock is insufficient after accounting for other pending and approved requests."}),409
            available_stock=max(0,int(product["recorded_stock"])-int(other_reserved))
        else:
            available_stock=None
            try:
                product=next((p for p in customer_catalogue_rows(con) if p["product_id"]==row["product_id"] and p["store_id"]==row["store_id"]),None)
                if product is not None:
                    other_reserved=con.execute("SELECT COALESCE(SUM(requested_quantity),0) FROM customer_orders WHERE product_id=? AND store_id=? AND status IN ('Pending','Approved','Confirmed','Processing','Packed','Shipped','Delivered') AND order_id<>?",(row["product_id"],row["store_id"],order_id)).fetchone()[0]
                    available_stock=max(0,int(product["recorded_stock"])-int(other_reserved))
            except (ValueError,KeyError,TypeError):
                available_stock=None
        now=datetime.now(timezone.utc).isoformat()
        con.execute("UPDATE customer_orders SET status=?,updated_at=? WHERE order_id=?",(new_status,now,order_id))
        event_note=note or (f"Admin reviewed legacy request as {new_status}." if is_legacy_review else f"Order status updated to {new_status} by administrator.")
        portal_storage.record_order_event(con,order_id=order_id,from_status=row["status"],to_status=new_status,changed_at=now,actor_user_id=int(session["user_id"]),available_stock_at_review=available_stock,note=event_note)
        if new_status in progression.values():
            title=f"Order {new_status.lower()}"
            portal_storage.create_customer_notification(con,customer_id=int(row["customer_id"]),event_key=f"order-status:{order_id}:{new_status}",event_type=f"Order{new_status}",order_id=order_id,title=title,message=f"Order {order_id} is now {new_status.lower()}."+(f" Admin note: {note}" if note else ""),created_at=now)
        con.commit()
        return jsonify({"order_id":order_id,"status":new_status,"inventory_updated":False,"message":f"Order status updated to {new_status}. No physical inventory transaction was recorded."})
    except (sqlite3.Error, ValueError):
        con.rollback();app.logger.exception("Admin order review failed")
        return jsonify({"error":"Unable to update the order request."}),500
    finally:con.close()


@app.route("/api/admin/delivery-agents",methods=["GET","POST"])
def admin_delivery_agents_api():
    if request.method=="GET":
        portal_storage.initialize_database()
        con=portal_storage.connect()
        try:
            agents=[dict(row) for row in con.execute("""
                SELECT a.id,a.full_name,a.username,a.email,a.status,a.created_at,a.updated_at,a.approved_at,
                    (SELECT COUNT(*) FROM delivery_assignments d WHERE d.agent_id=a.id AND d.status IN ('Assigned','Accepted','In Transit')) AS assigned_count,
                    (SELECT COUNT(*) FROM delivery_assignments d WHERE d.agent_id=a.id AND d.status='Completed') AS completed_count
                FROM delivery_agents a
                ORDER BY a.created_at DESC,a.id DESC
            """)]
            return jsonify({"agents":agents})
        except sqlite3.Error:
            app.logger.exception("Admin delivery agent listing failed")
            return jsonify({"error":"Unable to load delivery agent accounts."}),500
        finally:
            con.close()

    body=request.get_json(silent=True)
    if not isinstance(body,dict):return jsonify({"error":"Delivery agent details must be a JSON object."}),400
    full_name=body.get("full_name")
    username=body.get("username")
    email=body.get("email")
    password=body.get("password")
    if not isinstance(full_name,str) or not full_name.strip() or len(full_name.strip())>120:
        return jsonify({"error":"Full name is required and must be at most 120 characters."}),400
    if not isinstance(username,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}",username.strip()):
        return jsonify({"error":"Username must be 3–40 characters using letters, numbers, dots, underscores, or hyphens."}),400
    if not isinstance(email,str) or len(email.strip())>254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",email.strip()):
        return jsonify({"error":"Enter a valid email address."}),400
    if not isinstance(password,str) or len(password)<10 or len(password)>256:
        return jsonify({"error":"Password must contain 10 to 256 characters."}),400
    full_name=full_name.strip()
    username=username.strip()
    email=email.strip().lower()
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        existing=con.execute(
            "SELECT 1 FROM users WHERE username=? COLLATE NOCASE OR username=? COLLATE NOCASE OR email=? COLLATE NOCASE OR email=? COLLATE NOCASE "
            "UNION ALL SELECT 1 FROM delivery_agents WHERE username=? COLLATE NOCASE OR username=? COLLATE NOCASE OR email=? COLLATE NOCASE OR email=? COLLATE NOCASE LIMIT 1",
            (username,email,username,email,username,email,username,email),
        ).fetchone()
        if existing:
            con.rollback()
            return jsonify({"error":"That username or email address is already in use."}),409
        agent_id=portal_storage.insert_delivery_agent(
            con,full_name,username,email,password,datetime.now(timezone.utc).isoformat(),
        )
        con.commit()
        return jsonify({"agent_id":agent_id,"status":"inactive","message":"Delivery agent account created as inactive. Activate it to allow sign in."}),201
    except sqlite3.IntegrityError:
        con.rollback()
        return jsonify({"error":"That username or email address is already in use."}),409
    except sqlite3.Error:
        con.rollback()
        app.logger.exception("Admin delivery agent creation failed")
        return jsonify({"error":"Unable to create the delivery agent account."}),500
    finally:
        con.close()


@app.route("/api/admin/delivery-agents/<int:agent_id>/status",methods=["POST"])
def update_delivery_agent_status(agent_id):
    if agent_id<1:return jsonify({"error":"Delivery agent ID must be positive."}),400
    body=request.get_json(silent=True)
    if not isinstance(body,dict):return jsonify({"error":"Account status must be active or inactive."}),400
    status=body.get("status")
    if not isinstance(status,str) or status not in {"active","inactive"}:
        return jsonify({"error":"Account status must be active or inactive."}),400
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        current=con.execute("SELECT status FROM delivery_agents WHERE id=?",(agent_id,)).fetchone()
        if current is None:
            con.rollback()
            return jsonify({"error":"Delivery agent not found."}),404
        changed=current["status"]!=status
        now=datetime.now(timezone.utc).isoformat()
        if changed:
            admin_id=int(session["user_id"])
            con.execute(
                "UPDATE delivery_agents SET status=?,session_version=session_version+1,updated_at=?,"
                "approved_at=CASE WHEN ?='active' THEN ? ELSE approved_at END,"
                "approved_by=CASE WHEN ?='active' THEN ? ELSE approved_by END WHERE id=?",
                (status,now,status,now,status,admin_id,agent_id),
            )
            if status!="active":
                order_ids=[row["order_id"] for row in con.execute(
                    "SELECT order_id FROM delivery_assignments WHERE agent_id=? AND status IN ('Assigned','Accepted','In Transit')",
                    (agent_id,),
                )]
                for order_id in order_ids:
                    cancel_active_delivery_assignments(
                        con,order_id,now,"admin",admin_id,
                        "Delivery agent account deactivated; assignment released for reassignment.",
                    )
        con.commit()
        messages={"active":"Delivery agent account activated.","inactive":"Delivery agent account deactivated."}
        return jsonify({"agent_id":agent_id,"status":status,"sessions_revoked":changed,"message":messages[status]})
    except sqlite3.Error:
        con.rollback()
        app.logger.exception("Admin delivery agent status change failed")
        return jsonify({"error":"Unable to update delivery agent account status."}),500
    finally:
        con.close()


@app.route("/api/admin/delivery-assignments",methods=["GET","POST"])
def admin_delivery_assignments_api():
    if request.method=="GET":
        con=portal_storage.connect()
        try:
            eligible_orders=[dict(row) for row in con.execute("""
                SELECT o.order_id,o.product_id,o.product_name,o.requested_quantity,o.status,o.created_at,
                       d.full_name AS customer_name
                FROM customer_orders o
                JOIN customer_order_delivery d ON d.order_id=o.order_id
                JOIN users u ON u.id=o.customer_id AND u.role='customer'
                WHERE o.status IN ('Confirmed','Processing','Packed','Shipped')
                  AND NOT EXISTS (
                      SELECT 1 FROM delivery_assignments active
                      WHERE active.order_id=o.order_id AND active.status IN ('Assigned','Accepted','In Transit')
                  )
                ORDER BY o.created_at DESC,o.order_id
            """)]
            assignments=[dict(row) for row in con.execute("""
                SELECT a.assignment_id,a.order_id,a.agent_id,a.assigned_at,a.updated_at,a.status,
                       da.full_name AS agent_name,da.username AS agent_username,
                       COALESCE(d.full_name,u.full_name) AS customer_name
                FROM delivery_assignments a
                JOIN delivery_agents da ON da.id=a.agent_id
                JOIN customer_orders o ON o.order_id=a.order_id
                JOIN users u ON u.id=o.customer_id
                LEFT JOIN customer_order_delivery d ON d.order_id=o.order_id
                ORDER BY a.assigned_at DESC,a.assignment_id DESC
            """)]
            events_by_assignment={}
            for event in con.execute(
                "SELECT event_id,assignment_id,from_status,to_status,changed_at,actor_role,actor_id,note,outcome,outcome_confirmed "
                "FROM delivery_assignment_events ORDER BY event_id DESC"
            ):
                events_by_assignment.setdefault(int(event["assignment_id"]),[]).append(dict(event))
            for assignment in assignments:
                assignment["history"]=events_by_assignment.get(int(assignment["assignment_id"]),[])
                assignment["history"].reverse()
            return jsonify({"eligible_orders":eligible_orders,"assignments":assignments})
        except sqlite3.Error:
            app.logger.exception("Admin delivery assignment listing failed")
            return jsonify({"error":"Unable to load delivery assignments."}),500
        finally:
            con.close()

    body=request.get_json(silent=True)
    if not isinstance(body,dict):return jsonify({"error":"Assignment details must be a JSON object."}),400
    order_id=body.get("order_id")
    agent_id=body.get("agent_id")
    if not isinstance(order_id,str) or not order_id.strip() or len(order_id)>100:
        return jsonify({"error":"A valid order ID is required."}),400
    if isinstance(agent_id,bool) or not isinstance(agent_id,int) or agent_id<1:
        return jsonify({"error":"A positive delivery agent ID is required."}),400
    order_id=order_id.strip()
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        order=con.execute(
            "SELECT status FROM customer_orders WHERE order_id=?",
            (order_id,),
        ).fetchone()
        if order is None:
            con.rollback()
            return jsonify({"error":"Order not found."}),404
        if order["status"] not in {"Confirmed","Processing","Packed","Shipped"}:
            con.rollback()
            return jsonify({"error":"Only confirmed, undelivered orders can be assigned."}),409
        if con.execute("SELECT 1 FROM customer_order_delivery WHERE order_id=?",(order_id,)).fetchone() is None:
            con.rollback()
            return jsonify({"error":"Saved delivery details are required before an order can be assigned."}),409
        agent=con.execute("SELECT status FROM delivery_agents WHERE id=?",(agent_id,)).fetchone()
        if agent is None:
            con.rollback()
            return jsonify({"error":"Delivery agent not found."}),404
        if agent["status"]!="active":
            con.rollback()
            return jsonify({"error":"Only active delivery agents can receive assignments."}),409
        if con.execute(
            "SELECT 1 FROM delivery_assignments WHERE order_id=? AND status IN ('Assigned','Accepted','In Transit')",
            (order_id,),
        ).fetchone():
            con.rollback()
            return jsonify({"error":"This order already has an active delivery assignment."}),409
        now=datetime.now(timezone.utc).isoformat()
        cursor=con.execute(
            "INSERT INTO delivery_assignments(order_id,agent_id,assigned_at,assigned_by,status,updated_at) VALUES(?,?,?,?, 'Assigned',?)",
            (order_id,agent_id,now,int(session["user_id"]),now),
        )
        assignment_id=int(cursor.lastrowid)
        record_delivery_assignment_event(
            con,assignment_id=assignment_id,from_status=None,to_status="Assigned",
            changed_at=now,actor_role="admin",actor_id=int(session["user_id"]),
            note="Delivery assignment created by an administrator.",
        )
        con.commit()
        return jsonify({"assignment_id":assignment_id,"order_id":order_id,"agent_id":agent_id,"status":"Assigned","message":"Delivery assignment created."}),201
    except sqlite3.IntegrityError:
        con.rollback()
        return jsonify({"error":"This order already has an active delivery assignment."}),409
    except sqlite3.Error:
        con.rollback()
        app.logger.exception("Admin delivery assignment creation failed")
        return jsonify({"error":"Unable to create the delivery assignment."}),500
    finally:
        con.close()


@app.route("/api/delivery-agent/assignments",methods=["GET"])
def delivery_agent_assignments_api():
    agent_id=int(session["user_id"])
    con=portal_storage.connect()
    try:
        agent=con.execute("SELECT status FROM delivery_agents WHERE id=?",(agent_id,)).fetchone()
        if agent is None or agent["status"]!="active":
            return jsonify({"error":"Delivery agent account is not active."}),403
        assignments=[dict(row) for row in con.execute("""
            SELECT a.assignment_id,a.order_id,a.assigned_at,a.updated_at,a.status,
                   o.product_id,o.product_name,o.requested_quantity AS quantity,
                   d.full_name AS customer_name,d.contact_number,d.house_flat,d.street_area,
                   d.city,d.state,d.pin_code,d.landmark
            FROM delivery_assignments a
            JOIN customer_orders o ON o.order_id=a.order_id
            JOIN customer_order_delivery d ON d.order_id=o.order_id
            WHERE a.agent_id=?
            ORDER BY a.assigned_at DESC,a.assignment_id DESC
        """,(agent_id,))]
        for assignment in assignments:
            assignment["history"]=[dict(event) for event in con.execute(
                "SELECT from_status,to_status,changed_at,actor_role,actor_id,note,outcome,outcome_confirmed "
                "FROM delivery_assignment_events WHERE assignment_id=? ORDER BY event_id",
                (assignment["assignment_id"],),
            )]
        return jsonify({"assignments":assignments,"total_records":len(assignments)})
    except sqlite3.Error:
        app.logger.exception("Delivery agent assignment listing failed")
        return jsonify({"error":"Unable to load your delivery assignments."}),500
    finally:
        con.close()


@app.route("/api/delivery-agent/assignments/<int:assignment_id>/status",methods=["POST"])
def update_delivery_agent_assignment(assignment_id):
    if assignment_id<1:return jsonify({"error":"Assignment ID must be positive."}),400
    body=request.get_json(silent=True)
    if not isinstance(body,dict):return jsonify({"error":"Delivery update must be a JSON object."}),400
    target=body.get("status")
    note=body.get("note","")
    if not isinstance(target,str) or target not in {"Accepted","Rejected","In Transit","Completed"}:
        return jsonify({"error":"Delivery status must be Accepted, Rejected, In Transit, or Completed."}),400
    if not isinstance(note,str) or len(note)>500:
        return jsonify({"error":"Delivery note must be text up to 500 characters."}),400
    note=note.strip()
    if target=="Rejected" and not note:
        return jsonify({"error":"Add a reason before rejecting an assignment."}),400
    outcome=body.get("outcome")
    outcome_confirmed=body.get("outcome_confirmed")
    if target=="Completed" and (
        outcome_confirmed is not True
        or not isinstance(outcome,str)
        or outcome not in {"received_by_customer","left_at_address"}
    ):
        return jsonify({"error":"Confirm a successful delivery outcome before completing this assignment."}),400
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        assignment=con.execute(
            "SELECT a.status,o.status AS order_status,o.order_id,o.customer_id,da.status AS agent_status,da.full_name AS agent_name "
            "FROM delivery_assignments a JOIN customer_orders o ON o.order_id=a.order_id "
            "JOIN delivery_agents da ON da.id=a.agent_id "
            "WHERE a.assignment_id=? AND a.agent_id=?",
            (assignment_id,int(session["user_id"])),
        ).fetchone()
        if assignment is None:
            con.rollback()
            return jsonify({"error":"Delivery assignment not found."}),404
        if assignment["agent_status"]!="active":
            con.rollback()
            return jsonify({"error":"Delivery agent account is not active."}),403
        if assignment["order_status"] in {"Cancelled","Delivered"}:
            con.rollback()
            return jsonify({"error":"This order is already cancelled or delivered."}),409
        transitions={"Assigned":{"Accepted","Rejected"},"Accepted":{"In Transit"},"In Transit":{"Completed"}}
        if target not in transitions.get(assignment["status"],set()):
            con.rollback()
            return jsonify({"error":"Invalid delivery assignment status transition."}),409
        if target in {"In Transit","Completed"} and assignment["order_status"]!="Shipped":
            con.rollback()
            return jsonify({"error":"The admin must record the Shipped order status before delivery can enter transit or complete."}),409
        now=datetime.now(timezone.utc).isoformat()
        con.execute(
            "UPDATE delivery_assignments SET status=?,updated_at=? WHERE assignment_id=? AND agent_id=?",
            (target,now,assignment_id,int(session["user_id"])),
        )
        record_delivery_assignment_event(
            con,assignment_id=assignment_id,from_status=assignment["status"],to_status=target,
            changed_at=now,actor_role="delivery_agent",actor_id=int(session["user_id"]),
            note=note or None,outcome=outcome if target=="Completed" else None,
            outcome_confirmed=target=="Completed",
        )
        if target=="Completed":
            customer_note=f"Delivery confirmed by {assignment['agent_name']} ({outcome.replace('_',' ')})."+(f" {note}" if note else "")
            con.execute("UPDATE customer_orders SET status='Delivered',updated_at=? WHERE order_id=? AND status='Shipped'",(now,assignment["order_id"]))
            portal_storage.record_order_event(con,order_id=assignment["order_id"],from_status="Shipped",to_status="Delivered",changed_at=now,actor_user_id=None,actor_role="delivery_agent",actor_name=assignment["agent_name"],note=customer_note)
            portal_storage.create_customer_notification(con,customer_id=int(assignment["customer_id"]),event_key=f"order-status:{assignment['order_id']}:Delivered",event_type="OrderDelivered",order_id=assignment["order_id"],title="Order delivered",message=f"Order {assignment['order_id']} has been delivered. {customer_note}",created_at=now)
        con.commit()
        return jsonify({"assignment_id":assignment_id,"status":target,"changed_at":now,"message":f"Delivery assignment updated to {target}."})
    except sqlite3.Error:
        con.rollback()
        app.logger.exception("Delivery agent status update failed")
        return jsonify({"error":"Unable to update the delivery assignment."}),500
    finally:
        con.close()


def admin_customer_summary(con):
    row=con.execute("""
        SELECT COUNT(*) AS total,
               COALESCE(SUM(is_active),0) AS active,
               SUM(CASE WHEN EXISTS (
                   SELECT 1 FROM customer_orders o WHERE o.customer_id=u.id
               ) THEN 1 ELSE 0 END) AS with_orders
        FROM users u
        WHERE u.role='customer'
    """).fetchone()
    total=int(row["total"])
    with_orders=int(row["with_orders"] or 0)
    return {
        "total":total,
        "active":int(row["active"]),
        "with_orders":with_orders,
        "without_orders":total-with_orders,
    }


@app.route("/api/admin/customers", methods=["GET"])
def admin_customers_api():
    name=request.args.get("name", "").strip()
    username=request.args.get("username", "").strip()
    email=request.args.get("email", "").strip()
    start=request.args.get("start_date", "").strip()
    end=request.args.get("end_date", "").strip()
    activity=request.args.get("activity", "").strip()
    status=request.args.get("status", "").strip()
    sort=request.args.get("sort", "created_at").strip()
    direction=request.args.get("direction", "desc").strip().lower()
    sort_fields={
        "id":"u.id",
        "full_name":"u.full_name COLLATE NOCASE",
        "username":"u.username COLLATE NOCASE",
        "email":"u.email COLLATE NOCASE",
        "created_at":"u.created_at",
        "order_count":"order_count",
        "status":"u.is_active",
    }
    if sort not in sort_fields:return jsonify({"error":"Invalid customer sort field."}),400
    if direction not in {"asc","desc"}:return jsonify({"error":"Sort direction must be asc or desc."}),400
    if activity not in {"", "with_orders", "without_orders"}:return jsonify({"error":"Order activity must be with_orders or without_orders."}),400
    if status not in {"", "active", "disabled"}:return jsonify({"error":"Account status must be active or disabled."}),400
    try:
        start_value=datetime.strptime(start,"%Y-%m-%d").date().isoformat() if start else ""
        end_value=datetime.strptime(end,"%Y-%m-%d").date().isoformat() if end else ""
    except ValueError:return jsonify({"error":"Registration date filters must use YYYY-MM-DD calendar dates."}),400
    if start_value and end_value and end_value < start_value:return jsonify({"error":"End date must be on or after start date."}),400
    try:
        page=int(request.args.get("page", "1"))
        per_page=int(request.args.get("per_page", "25"))
    except ValueError:return jsonify({"error":"Page and page size must be whole numbers."}),400
    if page<1 or per_page<1 or per_page>100:return jsonify({"error":"Page must be positive and page size must be from 1 to 100."}),400

    where=["u.role='customer'"]
    args=[]
    for column,value in (("u.full_name",name),("u.username",username),("u.email",email)):
        if value:
            where.append(f"{column} LIKE ? COLLATE NOCASE")
            args.append(f"%{value}%")
    if start_value:
        where.append("date(u.created_at)>=?")
        args.append(start_value)
    if end_value:
        where.append("date(u.created_at)<=?")
        args.append(end_value)
    if activity=="with_orders":
        where.append("EXISTS (SELECT 1 FROM customer_orders activity_order WHERE activity_order.customer_id=u.id)")
    elif activity=="without_orders":
        where.append("NOT EXISTS (SELECT 1 FROM customer_orders activity_order WHERE activity_order.customer_id=u.id)")
    if status:
        where.append("u.is_active=?")
        args.append(1 if status=="active" else 0)
    condition=" WHERE "+" AND ".join(where)
    con=portal_storage.connect()
    try:
        total=int(con.execute("SELECT COUNT(*) FROM users u"+condition,args).fetchone()[0])
        offset=(page-1)*per_page
        rows=[{
            "id":int(row["id"]),
            "full_name":row["full_name"],
            "username":row["username"],
            "email":row["email"],
            "created_at":row["created_at"],
            "order_count":int(row["order_count"]),
            "is_active":bool(row["is_active"]),
            "status":"active" if row["is_active"] else "disabled",
        } for row in con.execute(
            "SELECT u.id,u.full_name,u.username,u.email,u.created_at,u.is_active,"
            "(SELECT COUNT(*) FROM customer_orders o WHERE o.customer_id=u.id) AS order_count "
            "FROM users u"+condition+
            f" ORDER BY {sort_fields[sort]} {direction.upper()},u.id ASC LIMIT ? OFFSET ?",
            [*args,per_page,offset],
        )]
        return jsonify({
            "customers":rows,
            "total_records":total,
            "page":page,
            "per_page":per_page,
            "total_pages":(total+per_page-1)//per_page,
            "summary":admin_customer_summary(con),
        })
    except sqlite3.Error:
        app.logger.exception("Admin customer listing failed")
        return jsonify({"error":"Unable to load customer accounts."}),500
    finally:con.close()


@app.route("/api/admin/customers/<int:customer_id>", methods=["GET"])
def admin_customer_detail_api(customer_id):
    if customer_id<1:return jsonify({"error":"Customer ID must be positive."}),400
    con=portal_storage.connect()
    try:
        row=con.execute(
            "SELECT id,full_name,username,email,created_at,is_active FROM users WHERE id=? AND role='customer'",
            (customer_id,),
        ).fetchone()
        if row is None:return jsonify({"error":"Customer not found."}),404
        orders=[dict(order) for order in con.execute(
            "SELECT order_id,product_id,product_name,store_id,requested_quantity,order_date,status,created_at,updated_at "
            "FROM customer_orders WHERE customer_id=? ORDER BY created_at DESC,order_id ASC",
            (customer_id,),
        )]
        counts={item["status"].lower():int(item["count"]) for item in con.execute(
            "SELECT status,COUNT(*) AS count FROM customer_orders WHERE customer_id=? GROUP BY status",
            (customer_id,),
        )}
        order_events=[dict(event) for event in con.execute(
            "SELECT e.event_id,e.order_id,e.from_status,e.to_status,e.changed_at,e.note,"
            "o.product_name,o.product_id,o.store_id,o.requested_quantity,u.username AS actor_username "
            "FROM customer_order_events e JOIN customer_orders o ON o.order_id=e.order_id "
            "LEFT JOIN users u ON u.id=e.actor_user_id WHERE o.customer_id=? ORDER BY e.changed_at DESC,e.event_id DESC",
            (customer_id,),
        )]
        notifications=[dict(item) for item in con.execute(
            "SELECT id,event_type,order_id,title,message,created_at,is_read "
            "FROM customer_notifications WHERE customer_id=? ORDER BY created_at DESC,id DESC",
            (customer_id,),
        )]
        profile={
            "id":int(row["id"]),
            "full_name":row["full_name"],
            "username":row["username"],
            "email":row["email"],
            "created_at":row["created_at"],
            "is_active":bool(row["is_active"]),
            "status":"active" if row["is_active"] else "disabled",
        }
        return jsonify({
            "customer":profile,
            "orders":orders,
            "order_summary":{
                "total":len(orders),
                "pending":counts.get("pending",0),
                "approved":counts.get("approved",0),
                "rejected":counts.get("rejected",0),
                "confirmed":counts.get("confirmed",0),
                "cancelled":counts.get("cancelled",0),
            },
            "activity":{
                "registered_at":row["created_at"],
                "order_events":order_events,
                "notifications":notifications,
            },
        })
    except sqlite3.Error:
        app.logger.exception("Admin customer detail lookup failed")
        return jsonify({"error":"Unable to load customer details."}),500
    finally:con.close()


@app.route("/api/admin/customers/<int:customer_id>/status", methods=["POST"])
def update_admin_customer_status(customer_id):
    if customer_id<1:return jsonify({"error":"Customer ID must be positive."}),400
    body=request.get_json(silent=True)
    if body is None:body=request.form
    if not isinstance(body,dict) and not hasattr(body,"get"):
        return jsonify({"error":"Account status must be active or disabled."}),400
    requested_status=body.get("status")
    if requested_status not in {"active","disabled"}:
        return jsonify({"error":"Account status must be active or disabled."}),400
    is_active=1 if requested_status=="active" else 0
    con=portal_storage.connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        current=con.execute("SELECT is_active FROM users WHERE id=? AND role='customer'",(customer_id,)).fetchone()
        if current is None:
            con.rollback()
            return jsonify({"error":"Customer not found."}),404
        changed=int(current["is_active"])!=is_active
        if changed:
            con.execute(
                "UPDATE users SET is_active=?,session_version=session_version+1 WHERE id=? AND role='customer'",
                (is_active,customer_id),
            )
        con.commit()
        return jsonify({
            "customer_id":customer_id,
            "status":requested_status,
            "is_active":bool(is_active),
            "sessions_revoked":changed,
        })
    except sqlite3.Error:
        con.rollback()
        app.logger.exception("Admin customer account status update failed")
        return jsonify({"error":"Unable to update customer account status."}),500
    finally:con.close()


@app.route("/admin", methods=["GET"])
def admin_dashboard():
    return render_template("admin.html")


@app.route("/reports", methods=["GET"])
def reports_page():
    return render_template("reports.html")


def report_export_response(report_type):
    exporters={"inventory":export_inventory,"historical-demand":export_historical_demand,"forecast":export_forecast,"recommendations":export_inventory_recommendations,"warehouse":export_warehouse_optimization,"sales":export_order_analytics,"benchmark":export_benchmark_history}
    if report_type not in exporters:return None,({"error":"Unsupported report type."},400)
    response=exporters[report_type]()
    if not hasattr(response,"status_code"):return None,({"error":"Unable to create report."},500)
    if response.status_code>=400:
        try: payload=response.get_json(silent=True) or {"error":"Report data is unavailable."}
        except Exception: payload={"error":"Report data is unavailable."}
        return None,(payload,response.status_code)
    try:
        # Export views use send_file(), whose response may be direct-passthrough.
        # Materialize its in-memory CSV before parsing it for the combined report.
        response.direct_passthrough = False
        content=pd.read_csv(io.BytesIO(response.get_data()))
    except Exception:return None,({"error":"Report data is empty or invalid."},400)
    return content,None


@app.route("/api/reports/<report_type>/<file_format>",methods=["GET"])
def download_report(report_type,file_format):
    if file_format not in {"csv","pdf"}:return jsonify({"error":"Format must be csv or pdf."}),400
    data,error=report_export_response(report_type)
    if error:
        payload,status=error
        return jsonify(payload),status
    title=report_type.replace("-"," ").replace("_"," ").title()+" Report"
    filename="smartware_"+report_type.replace("-","_")+"_report"
    if file_format=="csv":
        return send_file(io.BytesIO(data.to_csv(index=False).encode("utf-8")),mimetype="text/csv",as_attachment=True,download_name=filename+".csv")
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import landscape, letter
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
        output=io.BytesIO();doc=SimpleDocTemplate(output,pagesize=landscape(letter),rightMargin=28,leftMargin=28,topMargin=30,bottomMargin=35)
        styles=getSampleStyleSheet();story=[Paragraph("SmartWare",styles["Title"]),Paragraph(title,styles["Heading2"]),Paragraph("Generated: "+datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"),styles["Normal"]),Paragraph("Applied filters: "+escape(request.query_string.decode("utf-8") or "None"),styles["Normal"]),Spacer(1,12)]
        unavailable={"sales":"Order IDs and order status are not present in source data; order counts and status metrics are unavailable.","warehouse":"Warehouse coordinates, capacity, and movement data are unavailable; route distance and utilization are not reported.","benchmark":"Historical recommendation snapshots are unavailable; recommendation improvement is not reported."}
        if report_type in unavailable: story.extend([Paragraph(unavailable[report_type],styles["Normal"]),Spacer(1,8)])
        if data.empty: story.append(Paragraph("No records matched the selected filters.",styles["Normal"]))
        else:
            safe=data.fillna("").astype(str); rows=[list(safe.columns)]+safe.head(2000).values.tolist(); widths=[(landscape(letter)[0]-56)/max(1,len(safe.columns))]*len(safe.columns)
            table=Table(rows,repeatRows=1,colWidths=widths);table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#172554")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("FONTSIZE",(0,0),(-1,-1),7),("GRID",(0,0),(-1,-1),.25,colors.HexColor("#d7deea")),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f3f6fb")]),("VALIGN",(0,0),(-1,-1),"TOP")]));story.append(table)
            if len(safe)>2000:story.append(Paragraph("PDF table limited to first 2,000 rows. Download CSV for the complete filtered data.",styles["Italic"]))
        doc.build(story,onFirstPage=_pdf_page_number,onLaterPages=_pdf_page_number);output.seek(0)
        return send_file(output,mimetype="application/pdf",as_attachment=True,download_name=filename+".pdf")
    except Exception:
        app.logger.exception("PDF report generation failed")
        return jsonify({"error":"Unable to generate PDF report."}),500


def _pdf_page_number(canvas,doc):
    canvas.saveState();canvas.setFont("Helvetica",8);canvas.drawRightString(doc.pagesize[0]-28,18,"Page %s"%doc.page);canvas.restoreState()


NOTIFICATION_DB=PROJECT_ROOT/"instance"/"smartware_notifications.sqlite3"
def notification_db():
    NOTIFICATION_DB.parent.mkdir(parents=True,exist_ok=True)
    con=sqlite3.connect(NOTIFICATION_DB);con.row_factory=sqlite3.Row
    con.execute("CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY, alert_key TEXT UNIQUE NOT NULL, category TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL, is_read INTEGER NOT NULL DEFAULT 0)")
    return con


def sync_notifications():
    generated=[]
    recs,error=inventory_recommendation_response()
    if not error:
        for item in recs["recommendations"]:
            if item["critical_sku"]: generated.append(("Critical","critical_inventory",item["product_id"],"Critical inventory: "+item["product_id"],item["reason"]))
            elif item["stockout_risk"]=="High": generated.append(("Critical","potential_stockout",item["product_id"],"Potential stockout: "+item["product_id"],item["reason"]))
            if item["overstock"]: generated.append(("Information","overstock",item["product_id"],"Overstock indication: "+item["product_id"],item["reason"]))
            if item["available_stock"] is not None and item["reorder_point"] is not None and item["available_stock"]<=item["reorder_point"]: generated.append(("Warning","low_stock",item["product_id"],"Low stock: "+item["product_id"],"Recorded stock is at or below the recorded reorder point."))
    sales=load_historical_sales()
    if sales is not None:
        try:
            clean,quality=prepare_historical_demand(sales)
            if quality["invalid_records_excluded"] or quality["duplicate_records_excluded"]: generated.append(("Warning","data_quality","sales_dataset","Historical sales data quality warning",f"{quality['invalid_records_excluded']} invalid and {quality['duplicate_records_excluded']} duplicate records excluded from analytics."))
            if not clean.empty:
                demand=clean.groupby("product_id").customer_demand_observed.sum().sort_values(ascending=False)
                for sku in demand.head(min(5,len(demand))).index: generated.append(("Information","high_demand",str(sku),"High observed demand: "+str(sku),"Among the five highest products by total observed historical customer demand."))
        except Exception: app.logger.exception("Could not evaluate sales data quality notifications")
    now=datetime.now(timezone.utc).isoformat()
    con=notification_db()
    try:
        for severity,category,sku,title,message in generated:
            key=hashlib.sha256(f"{category}|{sku}".encode()).hexdigest()
            con.execute("INSERT INTO notifications(alert_key,category,severity,title,message,created_at) VALUES(?,?,?,?,?,?) ON CONFLICT(alert_key) DO UPDATE SET severity=excluded.severity,title=excluded.title,message=excluded.message,created_at=excluded.created_at",(key,category,severity,title,message,now))
        con.commit()
    finally:con.close()


@app.route("/api/notifications",methods=["GET"])
def list_notifications():
    severity=request.args.get("severity","").strip().title()
    if severity and severity not in {"Critical","Warning","Information"}:return jsonify({"error":"severity must be Critical, Warning, or Information."}),400
    sync_notifications()
    con=notification_db()
    try:
        query="SELECT * FROM notifications";args=[]
        if severity:query+=" WHERE severity=?";args.append(severity)
        query+=" ORDER BY CASE severity WHEN 'Critical' THEN 0 WHEN 'Warning' THEN 1 ELSE 2 END, created_at DESC"
        return jsonify({"notifications":[dict(row) for row in con.execute(query,args)],"unread_count":con.execute("SELECT COUNT(*) FROM notifications WHERE is_read=0").fetchone()[0]})
    finally:con.close()


@app.route("/api/notifications/count",methods=["GET"])
def notification_count():
    sync_notifications();con=notification_db()
    try:return jsonify({"unread_count":con.execute("SELECT COUNT(*) FROM notifications WHERE is_read=0").fetchone()[0],"total_count":con.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]})
    finally:con.close()


@app.route("/api/notifications/read-all",methods=["POST"])
def notifications_read_all():
    con=notification_db()
    try:con.execute("UPDATE notifications SET is_read=1 WHERE is_read=0");con.commit();return jsonify({"updated":con.total_changes})
    finally:con.close()


@app.route("/api/notifications/<int:notification_id>/read",methods=["POST"])
def notification_read(notification_id):
    con=notification_db()
    try:
        cursor=con.execute("UPDATE notifications SET is_read=1 WHERE id=?",(notification_id,));con.commit()
        if not cursor.rowcount:return jsonify({"error":"Notification not found."}),404
        return jsonify({"id":notification_id,"is_read":True})
    finally:con.close()


# All inventory records with optional filters
@app.route("/api/inventory", methods=["GET"])
def inventory():
    df = load_inventory()

    if df is None:
        return jsonify({"error": "Inventory results not found"}), 404

    try:
        result = filter_inventory(df)
    except Exception as error:
        from werkzeug.exceptions import BadRequest
        if isinstance(error, BadRequest):
            return jsonify({"error": error.description}), 400
        raise

    return jsonify({
        "total_records": int(len(result)),
        "records": result.fillna("").to_dict(orient="records")
    })


# Export filtered inventory as CSV
@app.route("/api/export", methods=["GET"])
def export_inventory():
    df = load_inventory()

    if df is None:
        return jsonify({"error": "Inventory results not found"}), 404

    try:
        result = filter_inventory(df)
    except Exception as error:
        from werkzeug.exceptions import BadRequest
        if isinstance(error, BadRequest):
            return jsonify({"error": error.description}), 400
        raise
    csv_data = result.to_csv(index=False)

    return send_file(
        io.BytesIO(csv_data.encode("utf-8")),
        mimetype="text/csv",
        as_attachment=True,
        download_name="smartware_inventory_report.csv"
    )


# Inventory summary
@app.route("/api/summary", methods=["GET"])
def summary():
    df = load_inventory()

    if df is None:
        return jsonify({"error": "Inventory results not found"}), 404

    return jsonify({
        "total_records": int(len(df)),
        "unique_products": int(df["product_id"].nunique()),
        "healthy": int((df["inventory_status"] == "Healthy").sum()),
        "medium_risk": int((df["inventory_status"] == "Medium Risk").sum()),
        "high_risk": int((df["inventory_status"] == "High Risk").sum()),
        "total_reorder_units": int(df["reorder_quantity"].sum())
    })


# High-risk inventory
@app.route("/api/high-risk", methods=["GET"])
def high_risk():
    df = load_inventory()

    if df is None:
        return jsonify({"error": "Inventory results not found"}), 404

    result = df[df["inventory_status"] == "High Risk"]

    return jsonify(result.fillna("").to_dict(orient="records"))


# Search product by ID
@app.route("/api/product/<product_id>", methods=["GET"])
def product(product_id):
    df = load_inventory()

    if df is None:
        return jsonify({"error": "Inventory results not found"}), 404

    result = df[df["product_id"].astype(str) == product_id]

    if result.empty:
        return jsonify({"error": "Product not found"}), 404

    return jsonify(result.fillna("").to_dict(orient="records"))


# Analytics API
@app.route("/api/analytics", methods=["GET"])
def analytics():
    df = load_inventory()

    if df is None:
        return jsonify({"error": "Inventory results not found"}), 404

    required_columns = [
        "date",
        "predicted_demand",
        "store_id",
        "inventory_status"
    ]

    missing_columns = [
        column for column in required_columns
        if column not in df.columns
    ]

    if missing_columns:
        return jsonify({
            "error": "Required analytics columns are missing",
            "missing_columns": missing_columns
        }), 500

    try:
        df = filter_inventory(df)
    except Exception as error:
        from werkzeug.exceptions import BadRequest
        if isinstance(error, BadRequest):
            return jsonify({"error": error.description}), 400
        raise
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["predicted_demand"] = pd.to_numeric(
        df["predicted_demand"], errors="coerce"
    )

    df = df.dropna(
        subset=["date", "predicted_demand", "store_id"]
    )

    # Daily demand
    daily_demand = (
        df.groupby(df["date"].dt.strftime("%Y-%m-%d"))
        ["predicted_demand"]
        .sum()
        .sort_index()
    )

    # Store-wise demand
    store_demand = (
        df.groupby("store_id")["predicted_demand"]
        .sum()
        .sort_values(ascending=False)
    )

    # Inventory risk distribution
    risk_distribution = (
        df["inventory_status"].value_counts()
    )

    return jsonify({
        "empty": bool(df.empty),
        "daily_labels": daily_demand.index.tolist(),
        "daily_values": daily_demand.round(2).tolist(),

        "store_labels": store_demand.index.astype(str).tolist(),
        "store_values": store_demand.round(2).tolist(),

        "risk_labels": risk_distribution.index.tolist(),
        "risk_values": risk_distribution.tolist()
    })


# Start Flask server
if __name__ == "__main__":
    app.run(
        debug=app.config["DEBUG"],
        host=os.environ.get("SMARTWARE_HOST", "127.0.0.1"),
        port=int(os.environ.get("SMARTWARE_PORT", "5000")),
    )

