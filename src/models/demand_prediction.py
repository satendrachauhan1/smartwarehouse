
import pandas as pd
import joblib

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

FEATURE_FILE = (
    PROJECT_ROOT / "data" / "processed"
    / "electronics_demand_features.csv"
)

MODEL_FILE = (
    PROJECT_ROOT / "reports" / "results"
    / "random_forest.joblib"
)

OUTPUT_FILE = (
    PROJECT_ROOT / "reports" / "results"
    / "inventory_recommendations.csv"
)


def generate_inventory_recommendations():

    print("Loading demand prediction model...")

    df = pd.read_csv(FEATURE_FILE)

    model = joblib.load(MODEL_FILE)

    # Keep date and identifiers for reporting
    report_columns = [
        column for column in [
            "date", "product_id", "store_id",
            "stock_available_at_start",
            "supplier_lead_time_days",
            "reorder_point_units"
        ]
        if column in df.columns
    ]

    report = df[report_columns].copy()

    # Remove date from model input
    X = df.drop(columns=["date"], errors="ignore")

    # Predict demand
    predictions = model.predict(X)

    report["predicted_demand"] = predictions.clip(min=0)

    # Calculate safety stock and reorder quantity
    report["safety_stock"] = (
        report["predicted_demand"] * 0.20
    ).round().astype(int)

    report["required_stock"] = (
        report["predicted_demand"] + report["safety_stock"]
    ).round().astype(int)

    # Calculate reorder quantity
    report["reorder_quantity"] = (
        report["required_stock"]
        - report["stock_available_at_start"]
    ).clip(lower=0)

    # Inventory risk
    report["inventory_status"] = "Healthy"

    report.loc[
        report["stock_available_at_start"]
        < report["predicted_demand"],
        "inventory_status"
    ] = "High Risk"

    report.loc[
        (report["stock_available_at_start"]
         >= report["predicted_demand"])
        &
        (report["stock_available_at_start"]
         < report["required_stock"]),
        "inventory_status"
    ] = "Medium Risk"

    # Save results
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    report.to_csv(OUTPUT_FILE, index=False)

    print("\nINVENTORY INTELLIGENCE COMPLETED")
    print("--------------------------------")
    print(report["inventory_status"].value_counts())

    print("\nTotal recommended units:")
    print(report["reorder_quantity"].sum())

    print("\nSaved file:", OUTPUT_FILE)


if __name__ == "__main__":
    generate_inventory_recommendations()
