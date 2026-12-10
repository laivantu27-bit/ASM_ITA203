import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

_original_environment = {
    name: os.environ.get(name)
    for name in ("DATABASE_URL", "API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER")
}
_test_database = Path(tempfile.gettempdir()) / f"orders-test-{uuid4().hex}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_test_database.as_posix()}"
os.environ["API_KEY"] = "test-api-key"
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("OPENAI_API_KEY", None)
os.environ["LLM_PROVIDER"] = "openai"

from fastapi.testclient import TestClient

from app.main import app
from app.database import engine


def tearDownModule():
    engine.dispose()
    if _test_database.exists():
        _test_database.unlink()
    for name, value in _original_environment.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


class OrderApplicationTests(unittest.TestCase):
    def test_admin_can_retry_failed_paid_high_priority_email(self):
        headers = {"X-API-Key": "test-api-key"}
        with TestClient(app) as client:
            client.post(
                "/login",
                data={"api_key": "test-api-key"},
                follow_redirects=False,
            )
            created = client.post(
                "/api/orders",
                headers=headers,
                json={
                    "customer_name": "Retry Customer",
                    "customer_email": "retry@example.com",
                    "product_description": "Urgent delivery needed today",
                    "priority": "High",
                },
            )
            order_id = created.json()["order_id"]
            with patch("app.main.generate_email_draft", return_value="Retry draft"):
                response = client.post(
                    f"/orders/{order_id}/retry-email",
                    follow_redirects=False,
                )
            self.assertEqual(response.status_code, 409)

    def test_api_created_orders_stay_unpaid_until_sandbox_confirmation(self):
        headers = {"X-API-Key": "test-api-key"}
        with TestClient(app) as client:
            created = client.post(
                "/api/orders",
                headers=headers,
                json={
                    "customer_name": "API Customer",
                    "customer_email": "api@example.com",
                    "product_description": "Routine clothing order",
                    "priority": "Low",
                },
            )
            self.assertEqual(created.status_code, 201)
            self.assertEqual(created.json()["payment_status"], "Unpaid")
            self.assertEqual(created.json()["items"], [])
            paid_create = client.post(
                "/api/orders",
                headers=headers,
                json={
                    "customer_name": "API Customer",
                    "customer_email": "api@example.com",
                    "product_description": "Routine clothing order",
                    "payment_status": "Paid",
                },
            )
            self.assertEqual(paid_create.status_code, 422)

    def test_admin_can_manage_real_product_details(self):
        with TestClient(app) as client:
            client.post(
                "/login",
                data={"api_key": "test-api-key"},
                follow_redirects=False,
            )
            product_data = {
                "name": "Áo cotton shop",
                "category": "Áo thun",
                "description": "Áo cotton màu xanh, phom regular.",
                "price_vnd": "325000",
                "stock": "7",
                "color": "#245678",
                "image_url": "http://example.com/shirt.jpg",
            }
            invalid_image = client.post("/admin/products", data=product_data)
            self.assertEqual(invalid_image.status_code, 422)

            product_data["image_url"] = "https://example.com/shirt.jpg"
            created = client.post(
                "/admin/products", data=product_data, follow_redirects=False
            )
            self.assertEqual(created.status_code, 303)
            products = client.get("/api/products").json()
            product = next(item for item in products if item["name"] == "Áo cotton shop")
            self.assertEqual(product["price_vnd"], 325000)
            self.assertEqual(product["stock"], 7)

            updated = client.post(
                f"/admin/products/{product['product_id']}/edit",
                data={**product_data, "price_vnd": "350000", "stock": "4"},
                follow_redirects=False,
            )
            self.assertEqual(updated.status_code, 303)
            changed = next(
                item
                for item in client.get("/api/products").json()
                if item["product_id"] == product["product_id"]
            )
            self.assertEqual(changed["price_vnd"], 350000)
            self.assertEqual(changed["stock"], 4)

            archived = client.post(
                f"/admin/products/{product['product_id']}/archive",
                follow_redirects=False,
            )
            self.assertEqual(archived.status_code, 303)
            self.assertNotIn(
                product["product_id"],
                [item["product_id"] for item in client.get("/api/products").json()],
            )

    def test_store_checkout_and_sandbox_payment_trigger_high_priority_email(self):
        headers = {"X-API-Key": "test-api-key"}
        with TestClient(app) as client:
            storefront = client.get("/")
            self.assertEqual(storefront.status_code, 200)
            self.assertIn("Áo thun cotton Essential", storefront.text)
            self.assertEqual(client.get("/admin").status_code, 401)
            self.assertEqual(client.get("/api/orders").status_code, 401)
            self.assertEqual(
                client.post(
                    "/login",
                    data={"api_key": "test-api-key"},
                    follow_redirects=False,
                ).status_code,
                303,
            )
            self.assertEqual(client.get("/admin").status_code, 200)

            products = client.get("/api/products").json()
            product_id = products[0]["product_id"]
            original_stock = products[0]["stock"]
            added = client.post(
                f"/cart/add/{product_id}",
                data={"quantity": 2},
                follow_redirects=False,
            )
            self.assertEqual(added.status_code, 303)
            self.assertIn(products[0]["name"], client.get("/cart").text)

            checkout = client.post(
                "/checkout",
                data={
                    "customer_name": "Test Customer",
                    "customer_email": "customer@example.com",
                    "customer_phone": "0901234567",
                    "shipping_address": "123 Test Street, Ho Chi Minh City",
                    "order_note": "Urgent delivery needed today; please prioritize this order.",
                },
                follow_redirects=False,
            )
            self.assertEqual(checkout.status_code, 303)
            payment_url = checkout.headers["location"]
            order_id = int(payment_url.split("/")[2])
            self.assertIn("sandbox", payment_url)
            self.assertIn("Không có tiền thật", client.get(payment_url).text)
            self.assertEqual(client.get("/api/orders", headers=headers).status_code, 200)
            self.assertEqual(
                client.put(
                    f"/api/orders/{order_id}",
                    headers=headers,
                    json={"payment_status": "Paid"},
                ).status_code,
                422,
            )

            with patch(
                "app.main.generate_email_draft",
                return_value="Cảm ơn bạn đã mua hàng.",
            ) as generate_email, patch("app.main.send_gmail") as send_email:
                payment = client.post(
                    f"/checkout/{order_id}/sandbox/confirm",
                    follow_redirects=True,
                )
                self.assertIn("Thanh toán thử thành công", payment.text)
            generate_email.assert_called_once()
            send_email.assert_called_once()
            confirmed = client.get(f"/api/orders/{order_id}", headers=headers).json()
            self.assertEqual(confirmed["payment_status"], "Paid")
            self.assertEqual(confirmed["items"][0]["quantity"], 2)
            self.assertEqual(confirmed["total_vnd"], products[0]["price_vnd"] * 2)
            self.assertEqual(confirmed["logs"][0]["status"], "Sent")

            with patch("app.main.generate_email_draft") as generate_again, patch(
                "app.main.send_gmail"
            ) as send_again:
                client.post(f"/checkout/{order_id}/sandbox/confirm")
            generate_again.assert_not_called()
            send_again.assert_not_called()
            self.assertEqual(
                client.get("/api/products").json()[0]["stock"], original_stock - 2
            )

            client.post(
                f"/cart/add/{product_id}",
                data={"quantity": 1},
                follow_redirects=False,
            )
            routine_checkout = client.post(
                "/checkout",
                data={
                    "customer_name": "Routine Customer",
                    "customer_email": "routine@example.com",
                    "customer_phone": "0901234567",
                    "shipping_address": "456 Test Street, Ho Chi Minh City",
                    "order_note": "No rush; routine order, normal delivery is fine.",
                },
                follow_redirects=False,
            )
            routine_order_id = int(routine_checkout.headers["location"].split("/")[2])
            routine_order = client.get(
                f"/api/orders/{routine_order_id}", headers=headers
            ).json()
            self.assertNotEqual(routine_order["priority"], "High")
            with patch("app.main.generate_email_draft") as generate_routine, patch(
                "app.main.send_gmail"
            ) as send_routine:
                routine_payment = client.post(
                    f"/checkout/{routine_order_id}/sandbox/confirm",
                    follow_redirects=True,
                )
                self.assertIn("Thanh toán thử thành công", routine_payment.text)
            generate_routine.assert_not_called()
            send_routine.assert_not_called()

    def test_api_created_high_order_drafts_email_in_order_logs(self):
        headers = {"X-API-Key": "test-api-key"}
        with TestClient(app) as client:
            with patch(
                "app.main.generate_email_draft",
                return_value="Priority order received and queued.",
            ) as draft_email, patch("app.main.send_gmail") as send_email:
                created = client.post(
                    "/api/orders",
                    headers=headers,
                    json={
                        "customer_name": "VIP Customer",
                        "customer_email": "vip@example.com",
                        "product_description": "Urgent express order needed today",
                    },
                )
            self.assertEqual(created.status_code, 201)
            order_id = created.json()["order_id"]
            self.assertEqual(created.json()["priority"], "High")
            draft_email.assert_called_once()
            send_email.assert_not_called()

            fetched = client.get(f"/api/orders/{order_id}", headers=headers).json()
            self.assertEqual(len(fetched["logs"]), 1)
            self.assertEqual(fetched["logs"][0]["status"], "Drafted")
            self.assertEqual(
                fetched["logs"][0]["email_body"], "Priority order received and queued."
            )
