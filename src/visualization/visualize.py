
import pandas as pd
import matplotlib.pyplot as plt
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

DATA_FILE = (
    PROJECT_ROOT / "data" / "processed"
    / "electronics_store_sales_cleaned.csv"
)

OUTPUT_DIR = PROJECT_ROOT / "reports" / "charts"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def run_eda():
    print("Loading cleaned dataset...")

    df = pd.read_csv(DATA_FILE)
    df["date"] = pd.to_datetime(df["date"])

    print("\nDataset shape:", df.shape)
    print("\nDataset information:")
    print(df.info())

    print("\nStatistical summary:")
    print(df.describe())

    print("\nMissing values:")
    print(df.isnull().sum())

    # 1. Daily demand trend
    daily = df.groupby("date")["customer_demand_observed"].sum()

    plt.figure(figsize=(12, 5))
    daily.plot()
    plt.title("Daily Customer Demand")
    plt.xlabel("Date")
    plt.ylabel("Demand")
    plt.tight_layout()
    plt.savefig(OUTPUT_DIR / "daily_demand.png")
    plt.close()

    # 2. Product-wise demand
    product = df.groupby("product_id")[
        "customer_demand_observed"
    ].sum().sort_values(ascending=False).head(10)

    plt.figure(figsize=(10, 5))
    product.plot(kind="bar")
    plt.title("Top 10 Products by Demand")
    plt.xlabel("Product ID")
    plt.ylabel("Total Demand")
    plt.tight_layout()
    plt.savefig(OUTPUT_DIR / "top_products.png")
    plt.close()

    # 3. Store-wise sales
    store = df.groupby("store_id")["units_sold"].sum()

    plt.figure(figsize=(8, 5))
    store.plot(kind="bar")
    plt.title("Store-wise Sales")
    plt.xlabel("Store ID")
    plt.ylabel("Units Sold")
    plt.tight_layout()
    plt.savefig(OUTPUT_DIR / "store_sales.png")
    plt.close()

    # 4. Stockout analysis
    stockout = df["stockout_flag"].value_counts().sort_index()

    plt.figure(figsize=(7, 5))
    stockout.plot(kind="bar")
    plt.title("Stockout Analysis")
    plt.xlabel("Stockout Flag (0 = No, 1 = Yes)")
    plt.ylabel("Number of Records")
    plt.tight_layout()
    plt.savefig(OUTPUT_DIR / "stockout_analysis.png")
    plt.close()

    # 5. Promotion impact
    promotion = df.groupby("promotion_flag")[
        "customer_demand_observed"
    ].mean()

    plt.figure(figsize=(7, 5))
    promotion.plot(kind="bar")
    plt.title("Average Demand: Promotion vs No Promotion")
    plt.xlabel("Promotion Flag")
    plt.ylabel("Average Demand")
    plt.tight_layout()
    plt.savefig(OUTPUT_DIR / "promotion_impact.png")
    plt.close()

    print("\nEDA completed successfully!")
    print("Charts saved in:", OUTPUT_DIR)


if __name__ == "__main__":
    run_eda()
