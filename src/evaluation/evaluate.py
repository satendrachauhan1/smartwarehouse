
import pandas as pd
import joblib
import matplotlib.pyplot as plt

from pathlib import Path
from sklearn.metrics import (
    mean_absolute_error,
    mean_squared_error,
    r2_score
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

FEATURE_FILE = PROJECT_ROOT / "data/processed/electronics_demand_features.csv"
TARGET_FILE = PROJECT_ROOT / "data/processed/demand_target.csv"
MODEL_FILE = PROJECT_ROOT / "reports/results/random_forest.joblib"

OUTPUT_DIR = PROJECT_ROOT / "reports/results"
CHART_DIR = PROJECT_ROOT / "reports/charts"


def evaluate_model():
    print("Loading model and dataset...")

    X = pd.read_csv(FEATURE_FILE)
    y = pd.read_csv(TARGET_FILE)["customer_demand_observed"]

    dates = pd.to_datetime(X["date"])
    X = X.drop(columns=["date"], errors="ignore")

    # Reproduce the chronological test split used during training
    order = dates.sort_values().index
    X = X.loc[order].reset_index(drop=True)
    y = y.loc[order].reset_index(drop=True)

    split_index = int(len(X) * 0.80)

    X_test = X.iloc[split_index:]
    y_test = y.iloc[split_index:]

    model = joblib.load(MODEL_FILE)
    predictions = model.predict(X_test)

    mae = mean_absolute_error(y_test, predictions)
    rmse = mean_squared_error(y_test, predictions) ** 0.5
    r2 = r2_score(y_test, predictions)

    print("\nFINAL MODEL EVALUATION")
    print("----------------------")
    print("MAE:", round(mae, 4))
    print("RMSE:", round(rmse, 4))
    print("R2 Score:", round(r2, 4))

    results = pd.DataFrame({
        "Actual_Demand": y_test.values,
        "Predicted_Demand": predictions
    })

    results.to_csv(
        OUTPUT_DIR / "prediction_results.csv",
        index=False
    )

    # Actual vs predicted chart
    plt.figure(figsize=(8, 6))
    plt.scatter(y_test, predictions, alpha=0.5)

    min_value = min(y_test.min(), predictions.min())
    max_value = max(y_test.max(), predictions.max())

    plt.plot(
        [min_value, max_value],
        [min_value, max_value],
        linestyle="--"
    )

    plt.title("Actual vs Predicted Demand")
    plt.xlabel("Actual Demand")
    plt.ylabel("Predicted Demand")
    plt.tight_layout()
    plt.savefig(CHART_DIR / "actual_vs_predicted.png")
    plt.close()

    print("\nEvaluation results saved.")
    print("Chart saved in:", CHART_DIR)


if __name__ == "__main__":
    evaluate_model()
