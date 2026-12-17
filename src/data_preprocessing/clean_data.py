
import pandas as pd
from pathlib import Path

# Project paths
PROJECT_ROOT = Path(__file__).resolve().parents[2]

RAW_FILE = (
    PROJECT_ROOT
    / "data"
    / "raw"
    / "electronics_store_sales_history_45000.csv"
)

OUTPUT_FILE = (
    PROJECT_ROOT
    / "data"
    / "processed"
    / "electronics_store_sales_cleaned.csv"
)


def clean_dataset():

    print("\nStarting Data Preprocessing...")

    # 1. Load dataset
    df = pd.read_csv(RAW_FILE, low_memory=False)

    original_rows = len(df)

    print("Original records:", original_rows)
    print("Original attributes:", len(df.columns))

    # 2. Remove exact duplicate rows
    duplicates = df.duplicated().sum()
    df = df.drop_duplicates()

    print("Duplicates removed:", duplicates)

    # 3. Convert date column
    df["date"] = pd.to_datetime(
        df["date"],
        errors="coerce"
    )

    if df["date"].isna().any():
        raise ValueError("Invalid dates found in dataset.")

    # 4. Handle promotion names
    df["promotion_name"] = df["promotion_name"].fillna(
        "No Promotion"
    )

    # 5. Handle holiday names
    df["holiday_name"] = df["holiday_name"].fillna(
        "No Holiday"
    )

    # 6. Convert numeric columns
    numeric_columns = [
        "units_sold",
        "customer_demand_observed",
        "stock_available_at_start",
        "ending_stock_units",
        "stockout_flag",
        "replenishment_received_units",
        "list_price_inr",
        "selling_price_inr",
        "unit_cost_inr",
        "discount_percent",
        "promotion_flag",
        "holiday_flag",
        "weekend_flag",
        "supplier_lead_time_days",
        "reorder_point_units",
        "inventory_value_inr"
    ]

    for column in numeric_columns:
        df[column] = pd.to_numeric(
            df[column],
            errors="coerce"
        )

    if df[numeric_columns].isna().any().any():
        raise ValueError(
            "Missing or invalid numeric values found."
        )

    # 7. Validate non-negative values
    if (df[numeric_columns] < 0).any().any():
        raise ValueError(
            "Negative numeric values found."
        )

    # 8. Validate stock calculation
    expected_ending_stock = (
        df["stock_available_at_start"]
        + df["replenishment_received_units"]
        - df["units_sold"]
    )

    if not (
        expected_ending_stock == df["ending_stock_units"]
    ).all():
        raise ValueError(
            "Stock calculation inconsistency detected."
        )

    # 9. Validate demand and sales
    if (
        df["units_sold"]
        > df["customer_demand_observed"]
    ).any():
        raise ValueError(
            "Units sold exceed observed customer demand."
        )

    # 10. Validate discount percentage
    if (df["discount_percent"] > 100).any():
        raise ValueError("Invalid discount percentage.")

    # 11. Save cleaned dataset
    OUTPUT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    df.to_csv(OUTPUT_FILE, index=False)

    # 12. Final report
    print("\nDATA CLEANING COMPLETED")
    print("-----------------------")
    print("Original records:", original_rows)
    print("Cleaned records:", len(df))
    print("Attributes:", len(df.columns))
    print("Remaining duplicates:", df.duplicated().sum())
    print("Remaining missing values:", df.isna().sum().sum())
    print("Output file:", OUTPUT_FILE)


if __name__ == "__main__":
    clean_dataset()
