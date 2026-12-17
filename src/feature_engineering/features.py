
import pandas as pd
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

INPUT_FILE = (
    PROJECT_ROOT / "data" / "processed"
    / "electronics_store_sales_cleaned.csv"
)

OUTPUT_FILE = (
    PROJECT_ROOT / "data" / "processed"
    / "electronics_demand_features.csv"
)


def create_features():
    print("Loading cleaned dataset...")

    df = pd.read_csv(INPUT_FILE)
    df["date"] = pd.to_datetime(df["date"])

    # Calendar features
    df["year"] = df["date"].dt.year
    df["month"] = df["date"].dt.month
    df["day"] = df["date"].dt.day
    df["day_of_week"] = df["date"].dt.dayofweek
    df["week_of_year"] = df["date"].dt.isocalendar().week.astype(int)
    df["is_weekend"] = (df["day_of_week"] >= 5).astype(int)

    # Price and promotion features
    df["discount_amount"] = (
        df["list_price_inr"] - df["selling_price_inr"]
    )
    df["discount_ratio"] = (
        df["discount_percent"] / 100
    )

    # Inventory features
    df["available_inventory"] = (
        df["stock_available_at_start"]
        + df["replenishment_received_units"]
    )

    df["inventory_coverage_ratio"] = (
        df["stock_available_at_start"]
        / df["customer_demand_observed"].clip(lower=1)
    )

    # Historical demand features
    df = df.sort_values(
        ["product_id", "store_id", "date"]
    ).reset_index(drop=True)

    grouped = df.groupby(["product_id", "store_id"])[
        "customer_demand_observed"
    ]

    df["previous_day_demand"] = grouped.shift(1)

    df["rolling_7_day_demand"] = (
        df.groupby(["product_id", "store_id"])[
            "customer_demand_observed"
        ]
        .transform(lambda s: s.shift(1).rolling(7, min_periods=1).mean())
    )

    df["rolling_30_day_demand"] = (
        df.groupby(["product_id", "store_id"])[
            "customer_demand_observed"
        ]
        .transform(lambda s: s.shift(1).rolling(30, min_periods=1).mean())
    )

    # Fill unavailable historical values
    df["previous_day_demand"] = (
        df["previous_day_demand"].fillna(0)
    )

    df["rolling_7_day_demand"] = (
        df["rolling_7_day_demand"].fillna(0)
    )

    df["rolling_30_day_demand"] = (
        df["rolling_30_day_demand"].fillna(0)
    )

    # Remove columns that could leak the target into prediction
    leakage_columns = [
        "customer_demand_observed",
        "units_sold",
        "ending_stock_units",
        "stockout_flag",
        "inventory_value_inr"
    ]

    # Save features and target separately
    target = df["customer_demand_observed"]
    features = df.drop(columns=leakage_columns, errors="ignore")

    # Keep date for reporting, not as a model feature
    features.to_csv(OUTPUT_FILE, index=False)

    target_file = (
        PROJECT_ROOT / "data" / "processed"
        / "demand_target.csv"
    )
    target.to_frame().to_csv(target_file, index=False)

    print("\nFEATURE ENGINEERING COMPLETED")
    print("Feature records:", len(features))
    print("Feature attributes:", len(features.columns))
    print("Target records:", len(target))
    print("Features saved:", OUTPUT_FILE)
    print("Target saved:", target_file)


if __name__ == "__main__":
    create_features()
