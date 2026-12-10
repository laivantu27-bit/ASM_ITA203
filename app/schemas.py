from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field
from pydantic import EmailStr


class Priority(str, Enum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class OrderStatus(str, Enum):
    PENDING = "Pending"
    PROCESSING = "Processing"
    COMPLETED = "Completed"
    CANCELLED = "Cancelled"


class PaymentStatus(str, Enum):
    UNPAID = "Unpaid"
    PAID = "Paid"


class OrderCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    customer_name: str = Field(min_length=1, max_length=120)
    customer_email: EmailStr
    product_description: str = Field(min_length=3, max_length=4000)
    priority: Priority | None = None
    status: OrderStatus = OrderStatus.PENDING


class OrderUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    customer_name: str | None = Field(default=None, min_length=1, max_length=120)
    customer_email: EmailStr | None = None
    customer_phone: str | None = Field(default=None, max_length=30)
    shipping_address: str | None = Field(default=None, max_length=1000)
    product_description: str | None = Field(default=None, min_length=3, max_length=4000)
    priority: Priority | None = None
    status: OrderStatus | None = None


class ClassifyRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    product_description: str = Field(min_length=1, max_length=4000)


class OrderLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    log_id: int
    status: str
    recipient_email: str
    email_body: str | None
    error_message: str | None
    created_at: datetime
    sent_at: datetime | None


class OrderItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item_id: int
    product_id: int | None
    product_name: str
    quantity: int
    unit_price_vnd: int


class OrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: int
    customer_name: str
    customer_email: str
    customer_phone: str
    shipping_address: str
    product_description: str
    total_vnd: int
    priority: str
    status: str
    payment_status: str
    created_at: datetime
    updated_at: datetime
    items: list[OrderItemRead] = Field(default_factory=list)
    logs: list[OrderLogRead] = Field(default_factory=list)
