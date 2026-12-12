# MẶC — Clothing Store

A server-rendered clothing storefront with a product catalog, cart, checkout flow, and order dashboard. Order priority is estimated by a TF-IDF / Logistic Regression model. High-priority orders get a Gemini-written Gmail confirmation after sandbox checkout succeeds.

## Run locally

1. Use Python 3.11 or newer and install the dependencies:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   python train_model.py
   Copy-Item .env.example .env
   uvicorn app.main:app --reload
   ```

2. Visit `http://127.0.0.1:8000`. SQLite is used when `DATABASE_URL` is empty. The first run seeds a small editable sample clothing catalog.
3. Configure `API_KEY` in `.env` to access the admin pages at `/admin` and `/admin/products`. Replace the sample product prices, stock, descriptions, and image links with the actual shop details there.
4. To send real email, set `GEMINI_API_KEY`, `GMAIL_ADDRESS`, and `GMAIL_APP_PASSWORD` in `.env`. For Gmail, enable 2-Step Verification and create an App Password; do not use your normal Google password. No email credentials are required just to browse the store or test the sandbox checkout.

The sample training set in `data/training_orders.csv` is synthetic and intentionally small for demonstration. Add reviewed, representative, appropriately licensed examples and evaluate the model before using it for real orders.

### Priority policy

For an explicitly stated delivery deadline, the app applies these fixed rules before the ML model: within 0–3 days (up to 72 hours) is High, 4–7 days (73–168 hours) is Medium, and over 7 days is Low. The parser recognizes numeric and common written numbers, hour/day/week units, and same-day/tomorrow wording; ranges use the later value as the deadline (for example, 0–24 hours and 1–3 days are High, while 3–7 days is Medium because its latest day is 7). A clear deadline takes precedence over vague urgency/no-rush wording. Damaged, defective, missing, or incorrectly sent items needing resolution are High regardless of the stated deadline. Standard shipping estimates or no-rush wording without a requested deadline are Low. When there is no clear deadline or override phrase, the TF-IDF / Logistic Regression model predicts the priority.

These are operational thresholds chosen for this project, not universal shipping standards. The training dataset is a small synthetic demonstration set; evaluate on representative held-out orders before relying on its predictions.

## Deploy to Vercel and Supabase

1. Push this project to a Git repository and import it in Vercel.
   Vercel detects the FastAPI application at `app/main.py`; `vercel.json` adds baseline security response headers.
2. In Vercel Project Settings → Environment Variables, set:
   - `DATABASE_URL`: Supabase PostgreSQL connection string. Use the Supavisor Transaction pooler if required by the network/runtime; configure its username, password, host, and port exactly as Supabase provides them. Do not use the pgAdmin login password unless it is also the database password.
   - `LLM_PROVIDER=gemini` and `GEMINI_API_KEY`, or `LLM_PROVIDER=openai` and `OPENAI_API_KEY`.
   - `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD`: a dedicated Gmail sender account and its Google App Password.
   - `API_KEY`: a long, unique secret. Use it to sign in at `/login`; API clients must send it in the `X-API-Key` header.
3. Redeploy after setting environment variables. Vercel bundles the project files, including `app/model/order_priority.pkl` and the Jinja templates. Regenerate the model with `python train_model.py` when training data or dependencies change, and include the updated `.pkl` artifact in your source repository.
4. Verify `/health`, the order-management page, and `/docs`. The API endpoints under `/api/` require `X-API-Key` in production.

The checkout payment flow is explicitly a sandbox simulation: clicking “Mô phỏng thanh toán thành công” records a simulated payment, decrements stock, and does not charge a card or contact a bank. It is not suitable for real sales until integrated with a payment provider and verified payment callbacks. For High-priority orders, the app then generates and sends a confirmation through Gmail; this email can be real if Gmail credentials are configured. Use your own test inbox while testing. Email status and content are stored in `OrderLogs`; repeat sandbox payment submissions do not decrement stock or resend an already-sent email. FastAPI `BackgroundTasks` is not a durable queue: a serverless instance may stop before a task finishes.

The original assignment specifies OpenAI for email drafting and does not specify payment-triggered Gmail delivery. Gemini and the paid-order Gmail workflow follow the requested project behavior, but confirm with your instructor whether this deviation is acceptable for grading.

## API examples

With the app running locally:

- `GET /` renders the storefront.
- `GET /api/products` returns the active catalog.
- `GET /cart` and `GET /checkout` manage the shopping flow.
- `GET /admin` and `GET /admin/products` require the admin API key login.
- `GET /api/orders` requires the `X-API-Key` header when `API_KEY` is configured.
- The order API is for order-management operations; payment status cannot be set via its create/update schemas. Store checkout uses the sandbox payment flow instead.
- `DELETE /api/orders/{order_id}`
- `POST /api/classify` with `{"product_description": "..."}`. Classification is run off the event loop.
