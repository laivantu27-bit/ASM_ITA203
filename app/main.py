import hmac
import logging
import os
import re
import smtplib
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Form, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.concurrency import run_in_threadpool
from pydantic import EmailStr
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app.classifier import classify_priority
from app.database import SessionLocal, engine, get_db, initialize_database
from app.llm import generate_email_draft
from app.mailer import send_gmail
from app.models import Order, OrderItem, OrderLog, Product
from app.schemas import (
    ClassifyRequest,
    OrderCreate,
    OrderRead,
    OrderStatus,
    OrderUpdate,
    PaymentStatus,
    Priority,
)

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["vnd"] = lambda value: f"{int(value):,}".replace(",", ".") + " ₫"


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    yield


app = FastAPI(
    title="Smart Order Desk",
    description="Order management with ML classification and paid-order email confirmations.",
    lifespan=lifespan,
)
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("API_KEY") or "local-development-only-change-this",
    same_site="lax",
    https_only=bool(os.getenv("VERCEL")),
)


def require_api_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
    configured_key = os.getenv("API_KEY", "").strip()
    if not configured_key:
        if os.getenv("VERCEL"):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="API_KEY is not configured on the server.",
            )
        return
    if x_api_key is None or not hmac.compare_digest(x_api_key, configured_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid X-API-Key header is required.",
            headers={"WWW-Authenticate": "ApiKey"},
        )


def require_web_key(request: Request) -> None:
    if not os.getenv("API_KEY", "").strip():
        if os.getenv("VERCEL"):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="API_KEY is not configured on the server.",
            )
        return
    if not request.session.get("authenticated"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in with the API key at /login.",
        )


def _make_order(db: Session, payload: OrderCreate) -> Order:
    priority = payload.priority.value if payload.priority else classify_priority(
        payload.product_description
    )
    order = Order(
        customer_name=payload.customer_name.strip(),
        customer_email=str(payload.customer_email),
        product_description=payload.product_description.strip(),
        priority=priority,
        status=payload.status.value,
        payment_status=PaymentStatus.UNPAID.value,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


def _queue_order_email(db: Session, order: Order) -> int | None:
    sent_log = db.scalar(
        select(OrderLog.log_id)
        .where(OrderLog.order_id == order.order_id, OrderLog.status == "Sent")
        .limit(1)
    )
    if sent_log is not None:
        return None
    log_entry = OrderLog(
        order_id=order.order_id,
        recipient_email=order.customer_email,
        status="Pending",
    )
    db.add(log_entry)
    db.flush()
    return log_entry.log_id


def _send_order_email_task(log_id: int) -> None:
    with SessionLocal() as db:
        log_entry = db.get(OrderLog, log_id)
        if log_entry is None:
            logger.error("Order email log %s disappeared before its background task ran.", log_id)
            return
        try:
            order = db.get(Order, log_entry.order_id)
            if (
                order is None
                or order.priority != Priority.HIGH.value
                or order.payment_status != PaymentStatus.PAID.value
            ):
                log_entry.status = "Skipped"
                log_entry.error_message = "Order is not a paid high-priority order."
                db.commit()
                return

            generated_email = generate_email_draft(
                order.order_id,
                order.customer_name,
                order.product_description,
                order.total_vnd,
            )
            subject = f"Order #{order.order_id} payment confirmation"
            email_body = generated_email.strip()
            log_entry.email_body = email_body
            log_entry.status = "Sending"
            log_entry.error_message = None
            db.commit()

            send_gmail(log_entry.recipient_email, subject, email_body)
            log_entry.status = "Sent"
            log_entry.sent_at = datetime.now(timezone.utc)
            db.commit()
        except (
            httpx.HTTPError,
            smtplib.SMTPException,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            log_entry.status = "Failed"
            log_entry.error_message = str(exc)[:1000]
            db.commit()
            logger.exception("Order confirmation email failed for log %s.", log_id)


def _draft_order_email_task(log_id: int) -> None:
    """Generate an OpenAI/LLM email draft for a High-priority order without sending Gmail."""
    with SessionLocal() as db:
        log_entry = db.get(OrderLog, log_id)
        if log_entry is None:
            logger.error("Order email log %s disappeared before its draft task ran.", log_id)
            return
        try:
            order = db.get(Order, log_entry.order_id)
            if order is None or order.priority != Priority.HIGH.value:
                log_entry.status = "Skipped"
                log_entry.error_message = "Order is not a high-priority order."
                db.commit()
                return

            generated_email = generate_email_draft(
                order.order_id,
                order.customer_name,
                order.product_description,
                order.total_vnd,
                paid=False,
            )
            log_entry.email_body = generated_email.strip()
            log_entry.status = "Drafted"
            log_entry.error_message = None
            db.commit()
        except (
            httpx.HTTPError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            log_entry.status = "Failed"
            log_entry.error_message = str(exc)[:1000]
            db.commit()
            logger.exception("Order email drafting failed for log %s.", log_id)


def _schedule_order_email(background_tasks: BackgroundTasks, log_id: int) -> None:
    background_tasks.add_task(_send_order_email_task, log_id)


def _schedule_order_email_draft(
    background_tasks: BackgroundTasks, db: Session, order: Order
) -> None:
    if order.priority != Priority.HIGH.value:
        return
    log_entry = OrderLog(
        order_id=order.order_id,
        recipient_email=order.customer_email,
        status="Pending",
    )
    db.add(log_entry)
    db.commit()
    db.refresh(log_entry)
    background_tasks.add_task(_draft_order_email_task, log_entry.log_id)


def _validate_product_image_url(image_url: str | None) -> str | None:
    value = (image_url or "").strip()
    if not value:
        return None
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.netloc:
        raise HTTPException(
            status_code=422,
            detail="Ảnh sản phẩm phải dùng URL HTTPS công khai.",
        )
    return value


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(
        request=request, name="login.html", context={"error": None}
    )


@app.post("/login", response_class=HTMLResponse)
def login(request: Request, api_key: Annotated[str, Form()]):
    configured_key = os.getenv("API_KEY", "").strip()
    if not configured_key and not os.getenv("VERCEL"):
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    if not configured_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API_KEY is not configured on the server.",
        )
    if not hmac.compare_digest(api_key, configured_key):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Invalid API key. Please try again."},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    request.session.clear()
    request.session["authenticated"] = True
    return RedirectResponse("/admin", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/", response_class=HTMLResponse)
def storefront(request: Request, db: Session = Depends(get_db)):
    products = db.scalars(
        select(Product).where(Product.active.is_(True)).order_by(Product.product_id)
    ).all()
    cart = request.session.get("cart", {})
    cart_count = sum(value for value in cart.values() if isinstance(value, int))
    return templates.TemplateResponse(
        request=request,
        name="store.html",
        context={"products": products, "cart_count": cart_count},
    )


@app.get("/api/products")
def list_products(db: Session = Depends(get_db)):
    products = db.scalars(
        select(Product).where(Product.active.is_(True)).order_by(Product.product_id)
    ).all()
    return [
        {
            "product_id": product.product_id,
            "name": product.name,
            "category": product.category,
            "description": product.description,
            "price_vnd": product.price_vnd,
            "stock": product.stock,
        }
        for product in products
    ]


@app.post("/cart/add/{product_id}")
def add_to_cart(
    product_id: int,
    request: Request,
    quantity: Annotated[int, Form()] = 1,
    db: Session = Depends(get_db),
):
    product = db.scalar(
        select(Product).where(Product.product_id == product_id, Product.active.is_(True))
    )
    if product is None or product.stock <= 0:
        raise HTTPException(status_code=404, detail="Sản phẩm hiện không có hàng.")
    if quantity < 1 or quantity > min(product.stock, 10):
        raise HTTPException(status_code=422, detail="Số lượng không hợp lệ.")
    cart = request.session.get("cart", {})
    current_quantity = cart.get(str(product_id), 0)
    if not isinstance(current_quantity, int):
        current_quantity = 0
    if current_quantity + quantity > min(product.stock, 10):
        raise HTTPException(status_code=422, detail="Số lượng vượt quá tồn kho.")
    cart[str(product_id)] = current_quantity + quantity
    request.session["cart"] = cart
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


def _load_cart(request: Request, db: Session) -> tuple[list[dict[str, object]], int]:
    cart = request.session.get("cart", {})
    items: list[dict[str, object]] = []
    total = 0
    if not isinstance(cart, dict):
        request.session.pop("cart", None)
        return items, total
    for key, quantity in cart.items():
        if not key.isdecimal() or not isinstance(quantity, int) or quantity < 1:
            continue
        product = db.get(Product, int(key))
        if product is None or not product.active:
            continue
        line_total = product.price_vnd * quantity
        items.append(
            {
                "product": product,
                "quantity": quantity,
                "line_total": line_total,
            }
        )
        total += line_total
    return items, total


@app.get("/cart", response_class=HTMLResponse)
def view_cart(request: Request, db: Session = Depends(get_db)):
    items, total = _load_cart(request, db)
    return templates.TemplateResponse(
        request=request,
        name="cart.html",
        context={"items": items, "total": total},
    )


@app.post("/cart/set/{product_id}")
def set_cart_quantity(
    product_id: int,
    request: Request,
    quantity: Annotated[int, Form()],
    db: Session = Depends(get_db),
):
    cart = request.session.get("cart", {})
    if quantity <= 0:
        cart.pop(str(product_id), None)
    else:
        product = db.get(Product, product_id)
        if product is None or not product.active:
            raise HTTPException(status_code=404, detail="Sản phẩm không tồn tại.")
        if quantity > min(product.stock, 10):
            raise HTTPException(status_code=422, detail="Số lượng vượt quá tồn kho.")
        cart[str(product_id)] = quantity
    request.session["cart"] = cart
    return RedirectResponse("/cart", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/cart/remove/{product_id}")
def remove_from_cart(product_id: int, request: Request):
    cart = request.session.get("cart", {})
    cart.pop(str(product_id), None)
    request.session["cart"] = cart
    return RedirectResponse("/cart", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/checkout", response_class=HTMLResponse)
def checkout_page(request: Request, db: Session = Depends(get_db)):
    items, total = _load_cart(request, db)
    if not items:
        return RedirectResponse("/cart", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request=request,
        name="checkout.html",
        context={"items": items, "total": total, "error": None},
    )


@app.post("/checkout")
def checkout(
    request: Request,
    customer_name: Annotated[str, Form(min_length=1, max_length=120)],
    customer_email: Annotated[EmailStr, Form()],
    customer_phone: Annotated[str, Form(min_length=8, max_length=30)],
    shipping_address: Annotated[str, Form(min_length=8, max_length=1000)],
    order_note: Annotated[str, Form(max_length=500)] = "",
    db: Session = Depends(get_db),
):
    items, total = _load_cart(request, db)
    if not items:
        raise HTTPException(status_code=400, detail="Giỏ hàng đang trống.")
    product_descriptions: list[str] = []
    for item in items:
        product = item["product"]
        quantity = item["quantity"]
        if product.stock < quantity:
            raise HTTPException(
                status_code=409,
                detail=f"Sản phẩm {product.name} không còn đủ số lượng.",
            )
        product_descriptions.append(
            f"{quantity} x {product.name}: {product.description}"
        )
    if order_note.strip():
        product_descriptions.append(f"Customer order note: {order_note.strip()}")
    description = "\n".join(product_descriptions)
    try:
        priority = classify_priority(description)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    order = Order(
        customer_name=customer_name.strip(),
        customer_email=str(customer_email),
        customer_phone=customer_phone.strip(),
        shipping_address=shipping_address.strip(),
        product_description=description,
        total_vnd=total,
        priority=priority,
        status=OrderStatus.PENDING.value,
        payment_status=PaymentStatus.UNPAID.value,
    )
    db.add(order)
    db.flush()
    for item in items:
        product = item["product"]
        db.add(
            OrderItem(
                order_id=order.order_id,
                product_id=product.product_id,
                product_name=product.name,
                quantity=item["quantity"],
                unit_price_vnd=product.price_vnd,
            )
        )
    db.commit()
    request.session["cart"] = {}
    request.session["last_checkout_order_id"] = order.order_id
    return RedirectResponse(
        f"/checkout/{order.order_id}/sandbox", status_code=status.HTTP_303_SEE_OTHER
    )


@app.get("/checkout/{order_id}/sandbox", response_class=HTMLResponse)
def sandbox_payment_page(order_id: int, request: Request, db: Session = Depends(get_db)):
    if request.session.get("last_checkout_order_id") != order_id:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng.")
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.order_id == order_id)
    )
    if order is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng.")
    return templates.TemplateResponse(
        request=request, name="sandbox_payment.html", context={"order": order}
    )


@app.post("/checkout/{order_id}/sandbox/confirm")
def confirm_sandbox_payment(
    order_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    if request.session.get("last_checkout_order_id") != order_id:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng.")
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.order_id == order_id)
        .with_for_update()
    )
    if order is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng.")
    if order.payment_status == PaymentStatus.PAID.value:
        return RedirectResponse(
            f"/checkout/{order_id}/sandbox", status_code=status.HTTP_303_SEE_OTHER
        )
    for item in order.items:
        if item.product_id is None:
            raise HTTPException(status_code=409, detail="Sản phẩm trong đơn không hợp lệ.")
        changed = db.execute(
            update(Product)
            .where(
                Product.product_id == item.product_id,
                Product.active.is_(True),
                Product.stock >= item.quantity,
            )
            .values(stock=Product.stock - item.quantity)
        )
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"Sản phẩm {item.product_name} vừa hết hàng.",
            )
    order.payment_status = PaymentStatus.PAID.value
    order.status = OrderStatus.PROCESSING.value
    log_id = (
        _queue_order_email(db, order)
        if order.priority == Priority.HIGH.value
        else None
    )
    db.commit()
    if log_id is not None:
        _schedule_order_email(background_tasks, log_id)
    return RedirectResponse(
        f"/checkout/{order_id}/sandbox", status_code=status.HTTP_303_SEE_OTHER
    )


@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(
    request: Request,
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    orders = db.scalars(
        select(Order)
        .options(selectinload(Order.logs), selectinload(Order.items))
        .order_by(Order.created_at.desc())
    ).all()
    counts = {
        "total": len(orders),
        "high": sum(order.priority == Priority.HIGH.value for order in orders),
        "pending": sum(order.status == "Pending" for order in orders),
    }
    return templates.TemplateResponse(
        request=request,
        name="admin_orders.html",
        context={"orders": orders, "counts": counts},
    )


@app.get("/admin/products", response_class=HTMLResponse)
def admin_products(
    request: Request,
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    products = db.scalars(
        select(Product).order_by(Product.active.desc(), Product.product_id)
    ).all()
    return templates.TemplateResponse(
        request=request,
        name="admin_products.html",
        context={"products": products},
    )


@app.get("/admin/products/new", response_class=HTMLResponse)
def new_product_page(request: Request, _: None = Depends(require_web_key)):
    return templates.TemplateResponse(
        request=request,
        name="product_form.html",
        context={"product": None},
    )


@app.post("/admin/products")
def create_product(
    name: Annotated[str, Form(min_length=2, max_length=160)],
    category: Annotated[str, Form(min_length=2, max_length=80)],
    description: Annotated[str, Form(min_length=3, max_length=2000)],
    price_vnd: Annotated[int, Form(ge=0)],
    stock: Annotated[int, Form(ge=0)],
    color: Annotated[str, Form()],
    image_url: Annotated[str, Form()] = "",
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        raise HTTPException(status_code=422, detail="Mã màu phải có dạng #RRGGBB.")
    product = Product(
        name=name.strip(),
        category=category.strip(),
        description=description.strip(),
        price_vnd=price_vnd,
        stock=stock,
        color=color,
        image_url=_validate_product_image_url(image_url),
        active=True,
    )
    db.add(product)
    db.commit()
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/admin/products/{product_id}/edit", response_class=HTMLResponse)
def edit_product_page(
    product_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm.")
    return templates.TemplateResponse(
        request=request,
        name="product_form.html",
        context={"product": product},
    )


@app.post("/admin/products/{product_id}/edit")
def update_product(
    product_id: int,
    name: Annotated[str, Form(min_length=2, max_length=160)],
    category: Annotated[str, Form(min_length=2, max_length=80)],
    description: Annotated[str, Form(min_length=3, max_length=2000)],
    price_vnd: Annotated[int, Form(ge=0)],
    stock: Annotated[int, Form(ge=0)],
    color: Annotated[str, Form()],
    image_url: Annotated[str, Form()] = "",
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm.")
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        raise HTTPException(status_code=422, detail="Mã màu phải có dạng #RRGGBB.")
    product.name = name.strip()
    product.category = category.strip()
    product.description = description.strip()
    product.price_vnd = price_vnd
    product.stock = stock
    product.color = color
    product.image_url = _validate_product_image_url(image_url)
    db.commit()
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/products/{product_id}/archive")
def archive_product(
    product_id: int,
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm.")
    product.active = False
    db.commit()
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/admin/products/{product_id}/activate")
def activate_product(
    product_id: int,
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm.")
    product.active = True
    db.commit()
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/orders/new", response_class=HTMLResponse)
def new_order_page(request: Request, _: None = Depends(require_web_key)):
    return templates.TemplateResponse(
        request=request, name="order_form.html", context={"order": None, "error": None}
    )


@app.post("/orders")
def create_order_from_form(
    customer_name: Annotated[str, Form()],
    customer_email: Annotated[str, Form()],
    product_description: Annotated[str, Form()],
    priority: Annotated[Literal["Auto", "High", "Medium", "Low"], Form()],
    background_tasks: BackgroundTasks,
    _: None = Depends(require_web_key),
    db: Session = Depends(get_db),
):
    selected_priority = None if priority == "Auto" else Priority(priority)
    order = _make_order(
        db,
        OrderCreate(
            customer_name=customer_name,
            customer_email=customer_email,
            product_description=product_description,
            priority=selected_priority,
        ),
    )
    _schedule_order_email_draft(background_tasks, db, order)
    return RedirectResponse("/admin", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/orders/{order_id}/edit", response_class=HTMLResponse)
def edit_order_page(
    order_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    return templates.TemplateResponse(
        request=request, name="order_form.html", context={"order": order, "error": None}
    )


@app.post("/orders/{order_id}/edit")
def update_order_from_form(
    order_id: int,
    customer_name: Annotated[str, Form()],
    customer_email: Annotated[str, Form()],
    product_description: Annotated[str, Form()],
    priority: Annotated[Literal["Auto", "High", "Medium", "Low"], Form()],
    order_status: Annotated[
        Literal["Pending", "Processing", "Completed", "Cancelled"], Form()
    ],
    _: None = Depends(require_web_key),
    db: Session = Depends(get_db),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    order.customer_name = customer_name.strip()
    order.customer_email = customer_email.strip()
    order.product_description = product_description.strip()
    order.priority = (
        classify_priority(product_description)
        if priority == "Auto"
        else Priority(priority).value
    )
    order.status = OrderStatus(order_status).value
    db.commit()
    db.refresh(order)
    return RedirectResponse("/admin", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/orders/{order_id}/retry-email")
def retry_order_email(
    order_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.logs))
        .where(Order.order_id == order_id)
    )
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    if (
        order.priority != Priority.HIGH.value
        or order.payment_status != PaymentStatus.PAID.value
    ):
        raise HTTPException(
            status_code=409,
            detail="Chỉ gửi lại email cho đơn High đã thanh toán.",
        )

    existing = next(
        (log for log in reversed(order.logs) if log.status == "Failed"),
        None,
    )
    if existing is None:
        raise HTTPException(status_code=409, detail="Không có email thất bại để gửi lại.")
    existing.status = "Pending"
    existing.error_message = None
    db.commit()
    _schedule_order_email(background_tasks, existing.log_id)
    return RedirectResponse("/admin", status_code=status.HTTP_303_SEE_OTHER)


@app.post("/orders/{order_id}/delete")
def delete_order_from_form(
    order_id: int,
    db: Session = Depends(get_db),
    _: None = Depends(require_web_key),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    db.delete(order)
    db.commit()
    return RedirectResponse("/admin", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/api/orders", response_model=list[OrderRead], dependencies=[Depends(require_api_key)])
def list_orders(db: Session = Depends(get_db)):
    return db.scalars(
        select(Order)
        .options(selectinload(Order.logs), selectinload(Order.items))
        .order_by(Order.created_at.desc())
    ).all()


@app.post(
    "/api/orders",
    response_model=OrderRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_key)],
)
def create_order(
    payload: OrderCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    order = _make_order(db, payload)
    _schedule_order_email_draft(background_tasks, db, order)
    return db.scalar(
        select(Order)
        .options(selectinload(Order.logs), selectinload(Order.items))
        .where(Order.order_id == order.order_id)
    )


@app.get(
    "/api/orders/{order_id}",
    response_model=OrderRead,
    dependencies=[Depends(require_api_key)],
)
def get_order(order_id: int, db: Session = Depends(get_db)):
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.logs), selectinload(Order.items))
        .where(Order.order_id == order_id)
    )
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    return order


@app.put(
    "/api/orders/{order_id}",
    response_model=OrderRead,
    dependencies=[Depends(require_api_key)],
)
def update_order(
    order_id: int,
    payload: OrderUpdate,
    db: Session = Depends(get_db),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    changes = payload.model_dump(exclude_unset=True)
    if "customer_name" in changes and changes["customer_name"] is not None:
        order.customer_name = changes["customer_name"].strip()
    if "customer_email" in changes and changes["customer_email"] is not None:
        order.customer_email = str(changes["customer_email"])
    if "customer_phone" in changes and changes["customer_phone"] is not None:
        order.customer_phone = changes["customer_phone"].strip()
    if "shipping_address" in changes and changes["shipping_address"] is not None:
        order.shipping_address = changes["shipping_address"].strip()
    if "product_description" in changes and changes["product_description"] is not None:
        order.product_description = changes["product_description"].strip()
    if "priority" in changes:
        order.priority = (
            changes["priority"].value
            if changes["priority"] is not None
            else classify_priority(order.product_description)
        )
    if "status" in changes and changes["status"] is not None:
        order.status = changes["status"].value
    db.commit()
    db.refresh(order)
    return db.scalar(
        select(Order)
        .options(selectinload(Order.logs), selectinload(Order.items))
        .where(Order.order_id == order_id)
    )


@app.delete(
    "/api/orders/{order_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_api_key)],
)
def delete_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    db.delete(order)
    db.commit()


@app.post(
    "/api/classify",
    dependencies=[Depends(require_api_key)],
)
async def classify_order(payload: ClassifyRequest):
    description = payload.product_description.strip()
    try:
        priority = await run_in_threadpool(classify_priority, description)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"priority": priority}
