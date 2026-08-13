from sqlalchemy import (
    Column,
    Integer,
    String,
    DECIMAL,
    DateTime,
    Integer,
    Date,
    func,
    CheckConstraint,
    SmallInteger
)
from database import Base


class Order(Base):
    __tablename__ = "orders"

    order_id = Column(String(30), primary_key=True, index=True, unique=True)
    customer_id = Column(Integer, nullable=True)
    offline_customer_id = Column(Integer, nullable=True)
    address_id = Column(Integer, nullable=False)
    total_items = Column(Integer)
    subtotal = Column(DECIMAL(10, 2))
    discount_percent = Column(DECIMAL(5, 2))
    delivery_charge = Column(DECIMAL(10, 2))
    tax_percent = Column(DECIMAL(5, 2))
    total_amount = Column(DECIMAL(10, 2))
    channel = Column(String(20))
    payment_status = Column(String(20))
    fulfillment_status = Column(SmallInteger)
    delivery_status = Column(String(20))
    delivery_method = Column(String(20))
    awb_number = Column(String(50))
    # Which courier carried the shipment: "delhivery" | "ekart". NULL for orders
    # pushed before the multi-courier rollout — treat NULL as delhivery.
    courier_partner = Column(String(20))
    # Ekart is an aggregator: awb_number holds its tracking_id (used for tracking),
    # while these hold the underlying vendor's waybill (what the label barcode must
    # encode) and the vendor it routed to. Both stay NULL for Delhivery.
    courier_wbn = Column(String(50))
    courier_vendor = Column(String(40))
    # What the courier deducted from the wallet for this shipment — written by
    # services/freight_sync (quote at push, re-priced weekly for Delhivery).
    # The live column really is spelled "frieght"; do not "correct" it, other
    # systems read that name. The attribute stays freight everywhere else.
    freight = Column("frieght", DECIMAL(10, 2))
    created_at = Column(DateTime)
    updated_at = Column(DateTime)
    order_index = Column(Integer, unique=True, nullable=False)
    upload_wbn = Column(String(50))
    order_status = Column(String(10))
    payment_type = Column(String(20))
    gst = Column(DECIMAL(10, 2))
    invoice_number = Column(String(30))
    remarks = Column(String(255))
    invoice_id= Column(String(30))
    utr_number = Column(String(45))
    __table_args__ = (
        CheckConstraint('(customer_id IS NOT NULL) OR (offline_customer_id IS NOT NULL)', name='check_customer_type'),
    )

class DeviceTransaction(Base):
    __tablename__ = "device_transaction"

    auto_id = Column(Integer, primary_key=True, index=True)
    device_srno = Column(String(100), nullable=False)
    model_name = Column(String(100), nullable=False)
    sku_id = Column(String(100))
    order_id = Column(String(50))
    in_out = Column(Integer, nullable=False)
    create_date = Column(Date, nullable=False) # ✅
    price = Column(Integer)
    remarks = Column(String(255))

    
