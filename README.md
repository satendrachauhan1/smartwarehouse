# SmartWare — Predictive Demand Intelligence

SmartWare is a Flask dashboard for inventory risk, observed historical demand, SKU demand forecasting, inventory recommendations, warehouse analysis, sales analytics, benchmark comparisons, notifications, and downloadable reports. Analytics use the CSV files included in `data/`; they do not create synthetic historical transactions. Historical customer demand and recorded sales units remain separate measures.

## Features

- Inventory overview, searchable inventory records, date/product/store filters, and existing inventory analytics.
- Historical demand trends and data-quality reporting.
- SKU-level daily and weekly demand forecasting, with monthly forecasts only where the history supports them. Forecast evaluation uses chronological holdouts.
- Forecast-based inventory recommendations, warehouse analysis, advanced sales analytics, and benchmark history.
- SQLite-backed notifications with severity filtering and read status.
- Admin-managed delivery agent accounts, order assignments, and an isolated delivery agent portal with audited delivery progress.
- CSV exports and formatted PDF reports.
- Responsive dashboard, admin workspace, and reporting page.
- Gemini-powered SmartWare help assistant available in the admin, customer, and delivery agent portals.

## Technology

- Python 3.11 (recommended), Flask 3.0.3, pandas 2.2.3, NumPy 1.26.4, scikit-learn 1.9.0.
- ReportLab 4.2.2 for PDF reports; matplotlib 3.11.0 for the existing offline visualization utilities.
- SQLite for notification state; Chart.js 4.6.3 is served locally from `static/vendor/` for dashboard charts.

## Project layout

```text
api/app.py                         Flask routes and API handlers
config/config.py                   Development and production configuration
data/raw/                          Original source CSV datasets
data/processed/                    Existing derived model inputs
instance/                          Runtime SQLite notification database
reports/charts/                    Existing generated analysis charts
reports/results/                   Existing model and recommendation outputs
src/models/                        Forecasting and analytics modules
templates/                         Dashboard, admin, and reports pages
static/vendor/                     Pinned browser libraries served by Flask
tests/                             unittest suite
wsgi.py                            WSGI application entry point
```

## Install and run locally

From the project directory, using Python 3.11:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python main.py
```

Open `http://127.0.0.1:5000`. The Flask development server binds only to loopback by default. To run with the Flask CLI, use `python -m flask --app wsgi run` (development only).

## Environment configuration

The application reads an optional project-root `.env` file without overriding variables already set by the host. `.env` is ignored by Git. `.env.example` contains placeholders only.

| Variable | Default | Purpose |
| --- | --- | --- |
| `SMARTWARE_ENV` | `development` | Selects `development` or `production` configuration. |
| `SMARTWARE_SECRET_KEY` | Random per process in development | Flask session signing key. Required in production; use a unique random value with at least 32 characters. |
| `SMARTWARE_HOST` | `127.0.0.1` | Bind address for `python main.py`; configure deliberately if exposing a local network service. |
| `SMARTWARE_PORT` | `5000` | Port for `python main.py`. |
| `GEMINI_API_KEY` | unset | Optional server-side Google AI Studio key used by the SmartWare Assistant. Never add it to templates or JavaScript. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model name for assistant responses. |

To enable the assistant, copy your key from Google AI Studio into the project-root `.env` as `GEMINI_API_KEY=...`, then restart Flask. The browser sends chat messages only to the authenticated SmartWare server; the API key stays server-side. The assistant is for application help and does not read private customer/order records or live inventory data.

Generate a key for a deployment secret store with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Put the result into the hosting environment, not into source control. Production configuration disables debug mode and sets secure, HTTP-only, SameSite=Lax session cookies. Serve production traffic behind HTTPS. The app requires a production secret at startup rather than silently creating an ephemeral one.

## Production startup

`wsgi.py` exports `app` for a WSGI server. On a Linux host with the pinned dependencies installed, set `SMARTWARE_ENV=production` and inject `SMARTWARE_SECRET_KEY` from the host's secret manager, then start (for example):

```sh
gunicorn --workers 2 --bind 127.0.0.1:8000 wsgi:app
```

Place a TLS-enabled reverse proxy in front of the WSGI server and restrict access according to the deployment environment. `gunicorn` is not needed for Windows development; use `python main.py` there. No public deployment is performed by this project setup.

## Data sources

- `data/raw/electronics_store_sales_history_45000.csv` — historical store sales and observed customer demand. Its original `date` column is used as the business date.
- `data/raw/electronics_products_master_100.csv` — product master attributes used where available.
- `data/raw/electronics_stores_master_5.csv` — store master data.
- `data/processed/electronics_store_sales_cleaned.csv`, `electronics_demand_features.csv`, and `demand_target.csv` — existing derived data used by earlier model workflows.
- `reports/results/inventory_recommendations.csv`, prediction outputs, and model files — existing generated model artifacts.

Original CSV data is read in place and is not rewritten by the web app. The notification database is created lazily at `instance/smartware_notifications.sqlite3`; keep `instance/` on persistent storage in a deployment and include it in backups if notification read state matters. Runtime SQLite state is ignored by Git.

## API

Portal pages: `GET /` (public SmartWare homepage), `GET /login`, `GET /register`, `GET /customer`, `GET /admin`, `GET /dashboard`, `GET /reports`, `GET /delivery-agent/login`, and `GET /delivery-agent/dashboard`. Operational pages require the appropriate signed-in role; delivery agent accounts are provisioned and activated by administrators.

| Method and path | Description |
| --- | --- |
| `GET /api/inventory` | Inventory records; supports the existing product, store, status, and date filters. |
| `GET /api/summary` | Inventory overview KPIs. |
| `GET /api/high-risk` | High-risk inventory records. |
| `GET /api/product/<product_id>` | Product detail. |
| `GET /api/analytics` | Existing inventory analytics series. |
| `GET /api/export` | Filtered inventory CSV export. |
| `GET /api/historical-demand` | Historical demand analytics; accepts `start_date`, `end_date`. |
| `GET /api/historical-demand/export` | Historical demand CSV export with the same date filters. |
| `GET /api/forecast` | Forecast predictions and evaluation; accepts `frequency`, `horizon`, `start_date`, `end_date`, and supported SKU filtering. |
| `GET /api/forecast/export` | Forecast CSV export using forecast query parameters. |
| `GET /api/inventory-recommendations` | Stock, forecast, and reorder recommendations. |
| `GET /api/inventory-recommendations/export` | Recommendations CSV export. |
| `GET /api/warehouse-optimization` | Data-supported warehouse analysis. |
| `GET /api/warehouse-optimization/export` | Warehouse analysis CSV export. |
| `GET /api/order-analytics` | Historical sales/order analytics (order counts/status only where the source supports them). |
| `GET /api/order-analytics/export` | Sales analytics CSV export. |
| `GET /api/benchmark-history` | Current/previous benchmark comparisons and matching forecast evaluation where available. |
| `GET /api/benchmark-history/export` | Benchmark CSV export. |
| `GET /api/reports/<report_type>/<file_format>` | Report download; supported formats are `csv` and `pdf`, with filters available by report type. |
| `GET /api/notifications` | List generated notifications; optional `severity` filter. |
| `GET /api/notifications/count` | Unread and total notification counts. |
| `GET|POST /api/admin/delivery-agents` | List delivery agents or create an account pending administrator activation. |
| `POST /api/admin/delivery-agents/<agent_id>/status` | Approve, activate, deactivate, or return an agent to pending; deactivation releases active assignments to history. |
| `GET|POST /api/admin/delivery-assignments` | Review eligible orders and assignment history, or assign an active agent to an eligible undelivered order. |
| `GET /api/delivery-agent/assignments` | List only the signed-in agent's deliveries and delivery history. |
| `POST /api/delivery-agent/assignments/<assignment_id>/status` | Accept/reject, start delivery, or complete after confirming a supported delivery outcome. |
| `POST /api/notifications/read-all` | Mark notifications read. Requires the session CSRF token in `X-CSRF-Token`. |
| `POST /api/notifications/<id>/read` | Mark one notification read. Requires the session CSRF token in `X-CSRF-Token`. |

State-changing browser requests require a CSRF token. Obtain the current token from the `csrf-token` meta tag on an HTML page and send it in `X-CSRF-Token`. API errors return a generic server message; application logs record failures without including credentials.

## Tests

Run the complete standard-library unittest suite from the project root:

```powershell
python -m unittest discover -s tests -v
```

## Known limitations

- Forecast quality depends on the volume and coverage of genuine historical observations; the API reports insufficient history rather than manufacturing data.
- Source data does not provide order identifiers/status, warehouse movement logs, warehouse location coordinates, or capacity measurements. Corresponding counts, status distributions, measured route distances, congestion, and capacity utilization are therefore unavailable unless those source fields are added legitimately.
- Benchmark forecast accuracy is available only for genuine exact SKU/date matches between forecast and actual observed demand. Historical recommendation snapshots are not available, so recommendation improvements over time are not claimed.
- Notifications are generated from current supported inventory and demand analytics and persisted with a stable alert key; they are not an independent event/audit log.

## Deployment checklist

1. Install the pinned Python dependencies in a clean environment and verify the tests.
2. Configure `SMARTWARE_ENV=production` and inject a strong `SMARTWARE_SECRET_KEY` through the host's secret manager.
3. Make the source datasets available at the documented relative paths and mount `instance/` persistently.
4. Run behind HTTPS using a production WSGI server; leave debug mode off.
5. Verify the dashboard, API routes, PDF/CSV downloads, SQLite persistence, and scheduled backup/retention procedures in the target environment.



## Customer portal and administrator access

The `/` page is the public SmartWare homepage, with links to `/register`, `/login`, and the dedicated `/delivery-agent/login` page. Signed-in administrators, customers, and delivery agents are redirected from `/` to their respective workspaces. Customer registration is available at `/register`; customer and admin accounts use `/login`. Delivery agent accounts are created by admins in the Delivery Agent Accounts section of `/admin`, start pending approval, and can sign in only after activation. There is no public delivery agent registration or password-recovery workflow. The delivery agent workspace is `/delivery-agent/dashboard`; admins manage assignments in the Delivery Status dashboard and customers use `/customer`. Admin accounts cannot be registered through the site.

Set `SMARTWARE_ADMIN_USERNAME` and `SMARTWARE_ADMIN_PASSWORD_HASH` in the local environment before an administrator signs in. Generate a hash interactively with `python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass('Admin password: ')))"` and store the printed value in the environment (never in source control). On initialization, SmartWare creates that administrator only when both settings are present and never replaces an existing password hash. If either is missing, no initial administrator is silently created. A local account/order database is stored at `instance/smartware_accounts_orders.sqlite3`; delivery agent credentials are stored separately from customer/admin identities and use password hashes. Customer registration creates customer-role accounts only. Delivery-agent assignment events retain actor role, actor ID, timestamp, notes, and confirmed outcome; cancelling an order or deactivating an agent releases active assignments without deleting their history. Agent actions do not edit customer/order details, stock, or payments. Sessions expire after `SMARTWARE_SESSION_MINUTES` (default 60); state-changing requests, including logout, require CSRF protection.

Customer catalogue availability is based on the latest business date present in the source sales history and its recorded ending stock. The catalogue labels the snapshot date and subtracts pending and approved order requests as reservations. Admin approval changes the request status and keeps it reserved; it does not modify CSV inventory or assert that stock was physically moved.

