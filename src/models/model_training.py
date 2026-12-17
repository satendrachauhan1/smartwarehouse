
import pandas as pd
import joblib

from pathlib import Path
from sklearn.model_selection import train_test_split
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor, GradientBoostingRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

PROJECT_ROOT = Path(__file__).resolve().parents[2]

FEATURE_FILE = PROJECT_ROOT / "data" / "processed" / "electronics_demand_features.csv"
TARGET_FILE = PROJECT_ROOT / "data" / "processed" / "demand_target.csv"

MODEL_DIR = PROJECT_ROOT / "reports" / "results"
MODEL_DIR.mkdir(parents=True, exist_ok=True)


def train_models():
    print("Loading feature dataset...")

    X = pd.read_csv(FEATURE_FILE)
    y = pd.read_csv(TARGET_FILE)["customer_demand_observed"]

    # Date is retained for reporting but not used as a feature
    X = X.drop(columns=["date"], errors="ignore")

    # Identify categorical and numerical columns
    categorical_columns = X.select_dtypes(
        include=["object", "category"]
    ).columns.tolist()

    numerical_columns = X.select_dtypes(
        include=["number", "bool"]
    ).columns.tolist()

    # Preprocessing
    numeric_pipeline = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler())
    ])

    categorical_pipeline = Pipeline([
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("encoder", OneHotEncoder(handle_unknown="ignore"))
    ])

    preprocessor = ColumnTransformer([
        ("numeric", numeric_pipeline, numerical_columns),
        ("categorical", categorical_pipeline, categorical_columns)
    ])

    # Time-aware split: earlier records train, later records test
    dates = pd.to_datetime(
        pd.read_csv(FEATURE_FILE)["date"]
    )

    order = dates.sort_values().index
    X = X.loc[order].reset_index(drop=True)
    y = y.loc[order].reset_index(drop=True)

    split_index = int(len(X) * 0.80)

    X_train = X.iloc[:split_index]
    X_test = X.iloc[split_index:]
    y_train = y.iloc[:split_index]
    y_test = y.iloc[split_index:]

    models = {
        "Linear Regression": LinearRegression(),
        "Random Forest": RandomForestRegressor(
            n_estimators=150,
            max_depth=12,
            random_state=42,
            n_jobs=-1
        ),
        "Gradient Boosting": GradientBoostingRegressor(
            n_estimators=100,
            learning_rate=0.05,
            max_depth=3,
            random_state=42
        )
    }

    results = []

    for name, model in models.items():
        print(f"\nTraining {name}...")

        pipeline = Pipeline([
            ("preprocessor", preprocessor),
            ("model", model)
        ])

        pipeline.fit(X_train, y_train)

        predictions = pipeline.predict(X_test)

        mae = mean_absolute_error(y_test, predictions)
        rmse = mean_squared_error(y_test, predictions) ** 0.5
        r2 = r2_score(y_test, predictions)

        results.append({
            "Model": name,
            "MAE": mae,
            "RMSE": rmse,
            "R2 Score": r2
        })

        safe_name = name.lower().replace(" ", "_")
        joblib.dump(
            pipeline,
            MODEL_DIR / f"{safe_name}.joblib"
        )

        print("MAE:", round(mae, 3))
        print("RMSE:", round(rmse, 3))
        print("R2 Score:", round(r2, 3))

    results_df = pd.DataFrame(results)
    results_df = results_df.sort_values("MAE")

    results_df.to_csv(
        MODEL_DIR / "model_comparison.csv",
        index=False
    )

    print("\nMODEL COMPARISON")
    print(results_df.to_string(index=False))
    print("\nSaved models in:", MODEL_DIR)


if __name__ == "__main__":
    train_models()
