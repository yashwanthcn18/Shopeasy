# models.py — Full 3NF database schema (Avyuktha Ventures / KAPIQ)
# Primary keys: UUID strings (String 36) — work on SQLite and PostgreSQL
# Compat properties on key models let existing templates work without changes.

import uuid
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def new_uuid():
    return str(uuid.uuid4())


# ── Users ─────────────────────────────────────────────────────────────────────
class User(db.Model):
    __tablename__ = 'users'

    user_id      = db.Column(db.String(36), primary_key=True, default=new_uuid)
    email        = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    first_name   = db.Column(db.String(100), nullable=False, default='')
    last_name    = db.Column(db.String(100), nullable=False, default='')
    phone        = db.Column(db.String(20))
    role         = db.Column(db.String(20), nullable=False, default='customer')
    is_active    = db.Column(db.Boolean, nullable=False, default=True)
    is_verified  = db.Column(db.Boolean, default=False)
    verify_token = db.Column(db.String(100))
    created_at   = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    updated_at   = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    deleted_at   = db.Column(db.DateTime(timezone=True))

    # ── Compat properties for existing templates and auth routes ──────────────
    @property
    def id(self):
        return self.user_id

    @property
    def name(self):
        return self.full_name

    @property
    def password(self):
        return self.password_hash

    @password.setter
    def password(self, value):
        self.password_hash = value

    @property
    def full_name(self):
        name = f"{self.first_name} {self.last_name or ''}".strip()
        return name or self.email.split('@')[0]

    def set_name(self, first, last=''):
        self.first_name = first.strip()
        self.last_name  = last.strip()


# ── User Addresses ────────────────────────────────────────────────────────────
class UserAddress(db.Model):
    __tablename__ = 'user_addresses'

    address_id   = db.Column(db.String(36), primary_key=True, default=new_uuid)
    user_id      = db.Column(db.String(36), db.ForeignKey('users.user_id', ondelete='CASCADE'), nullable=False)
    label        = db.Column(db.String(100))          # e.g. "My Tumkur Home"
    addr_type    = db.Column(db.String(20), default='home')  # home / work / other
    name         = db.Column(db.String(200))          # recipient full name
    phone        = db.Column(db.String(20))
    company      = db.Column(db.String(200))
    line1        = db.Column(db.String(255), nullable=False)
    line2        = db.Column(db.String(255))
    city         = db.Column(db.String(100), nullable=False)
    state        = db.Column(db.String(100), nullable=False)
    postal_code  = db.Column(db.String(20), nullable=False)
    country_code = db.Column(db.String(2), nullable=False, default='IN')
    is_default   = db.Column(db.Boolean, nullable=False, default=False)
    created_at   = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    @property
    def id(self):
        return self.address_id

    @property
    def pincode(self):
        return self.postal_code

    @pincode.setter
    def pincode(self, value):
        self.postal_code = value


# Alias so existing app code importing `Address` still works
Address = UserAddress


# ── Categories ────────────────────────────────────────────────────────────────
class Category(db.Model):
    __tablename__ = 'categories'

    category_id        = db.Column(db.String(36), primary_key=True, default=new_uuid)
    parent_category_id = db.Column(db.String(36), db.ForeignKey('categories.category_id', ondelete='SET NULL'))
    name               = db.Column(db.String(150), nullable=False)
    slug               = db.Column(db.String(150), unique=True, nullable=False)
    description        = db.Column(db.Text)
    sort_order         = db.Column(db.SmallInteger, nullable=False, default=0)
    is_active          = db.Column(db.Boolean, nullable=False, default=True)
    created_at         = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Brands ────────────────────────────────────────────────────────────────────
class Brand(db.Model):
    __tablename__ = 'brands'

    brand_id    = db.Column(db.String(36), primary_key=True, default=new_uuid)
    name        = db.Column(db.String(150), unique=True, nullable=False)
    slug        = db.Column(db.String(150), unique=True, nullable=False)
    logo_url    = db.Column(db.String(500))
    website_url = db.Column(db.String(500))
    is_active   = db.Column(db.Boolean, nullable=False, default=True)
    created_at  = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Products ──────────────────────────────────────────────────────────────────
class Product(db.Model):
    __tablename__     = 'products'

    product_id        = db.Column(db.String(36), primary_key=True, default=new_uuid)
    category_id       = db.Column(db.String(36), db.ForeignKey('categories.category_id'), nullable=False)
    brand_id          = db.Column(db.String(36), db.ForeignKey('brands.brand_id', ondelete='SET NULL'))
    name              = db.Column(db.String(255), nullable=False)
    slug              = db.Column(db.String(255), unique=True, nullable=False)
    description       = db.Column(db.Text)
    short_description = db.Column(db.String(500))
    is_active         = db.Column(db.Boolean, nullable=False, default=True)
    created_at        = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    updated_at        = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    deleted_at        = db.Column(db.DateTime(timezone=True))

    category_rel = db.relationship('Category')
    brand_rel    = db.relationship('Brand')
    variants     = db.relationship('ProductVariant', backref='product', lazy='dynamic',
                                   primaryjoin='Product.product_id == ProductVariant.product_id')
    images       = db.relationship('ProductImage', backref='product',
                                   order_by='ProductImage.sort_order',
                                   primaryjoin='Product.product_id == ProductImage.product_id')

    # ── Compat properties ─────────────────────────────────────────────────────
    @property
    def id(self):
        return self.product_id

    @property
    def default_variant(self):
        return ProductVariant.query.filter_by(
            product_id=self.product_id, is_active=True
        ).first()

    @property
    def primary_image(self):
        img = ProductImage.query.filter_by(
            product_id=self.product_id, is_primary=True
        ).first()
        if img:
            return img.url
        img = ProductImage.query.filter_by(product_id=self.product_id).first()
        return img.url if img else None

    @property
    def image_url(self):
        return self.primary_image or ''

    @image_url.setter
    def image_url(self, value):
        if not value:
            return
        img = ProductImage.query.filter_by(product_id=self.product_id, is_primary=True).first()
        if img:
            img.url = value
        else:
            db.session.add(ProductImage(
                product_id=self.product_id, url=value, is_primary=True, alt_text=self.name
            ))

    @property
    def price(self):
        v = self.default_variant
        return float(v.price) if v else 0

    @property
    def compare_price(self):
        v = self.default_variant
        return float(v.compare_price) if v and v.compare_price else None

    @property
    def sku(self):
        v = self.default_variant
        return v.sku if v else ''

    @property
    def discount_percent(self):
        v = self.default_variant
        return v.discount_percent if v else 0

    @property
    def stock(self):
        total = 0
        for v in self.variants.filter_by(is_active=True).all():
            inv = Inventory.query.filter_by(variant_id=v.variant_id).first()
            if inv:
                total += inv.available
        return total

    @property
    def brand(self):
        return self.brand_rel.name if self.brand_rel else ''

    @property
    def category(self):
        return self.category_rel.name if self.category_rel else ''


# ── Attributes ────────────────────────────────────────────────────────────────
class Attribute(db.Model):
    __tablename__ = 'attributes'

    attribute_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    name         = db.Column(db.String(100), unique=True, nullable=False)
    display_name = db.Column(db.String(100), nullable=False)
    created_at   = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Attribute Values ──────────────────────────────────────────────────────────
class AttributeValue(db.Model):
    __tablename__ = 'attribute_values'

    attribute_value_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    attribute_id       = db.Column(db.String(36), db.ForeignKey('attributes.attribute_id', ondelete='CASCADE'), nullable=False)
    value              = db.Column(db.String(100), nullable=False)
    display_order      = db.Column(db.SmallInteger, nullable=False, default=0)
    created_at         = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    attribute = db.relationship('Attribute')

    __table_args__ = (db.UniqueConstraint('attribute_id', 'value'),)


# ── Variant Attributes (junction) ─────────────────────────────────────────────
variant_attributes_table = db.Table(
    'variant_attributes',
    db.Column('variant_id', db.String(36),
              db.ForeignKey('product_variants.variant_id', ondelete='CASCADE'), primary_key=True),
    db.Column('attribute_value_id', db.String(36),
              db.ForeignKey('attribute_values.attribute_value_id', ondelete='CASCADE'), primary_key=True)
)


# ── Product Variants ──────────────────────────────────────────────────────────
class ProductVariant(db.Model):
    __tablename__ = 'product_variants'

    variant_id    = db.Column(db.String(36), primary_key=True, default=new_uuid)
    product_id    = db.Column(db.String(36), db.ForeignKey('products.product_id', ondelete='CASCADE'), nullable=False)
    sku           = db.Column(db.String(100), unique=True, nullable=False)
    price         = db.Column(db.Numeric(12, 2), nullable=False)
    compare_price = db.Column(db.Numeric(12, 2))
    cost_price    = db.Column(db.Numeric(12, 2))
    weight_grams  = db.Column(db.Integer)
    is_active     = db.Column(db.Boolean, nullable=False, default=True)
    created_at    = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    updated_at    = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    attribute_values = db.relationship('AttributeValue', secondary='variant_attributes')

    @property
    def id(self):
        return self.variant_id

    @property
    def discount_percent(self):
        if self.compare_price and self.compare_price > self.price:
            return int((1 - float(self.price) / float(self.compare_price)) * 100)
        return 0

    @property
    def variant_label(self):
        parts = [f"{av.attribute.display_name}: {av.value}" for av in self.attribute_values]
        return ', '.join(parts) if parts else ''


# ── Product Images ─────────────────────────────────────────────────────────────
class ProductImage(db.Model):
    __tablename__ = 'product_images'

    image_id   = db.Column(db.String(36), primary_key=True, default=new_uuid)
    product_id = db.Column(db.String(36), db.ForeignKey('products.product_id', ondelete='CASCADE'), nullable=False)
    variant_id = db.Column(db.String(36), db.ForeignKey('product_variants.variant_id', ondelete='SET NULL'))
    url        = db.Column(db.String(500), nullable=False)
    alt_text   = db.Column(db.String(255))
    sort_order = db.Column(db.SmallInteger, nullable=False, default=0)
    is_primary = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Warehouses ────────────────────────────────────────────────────────────────
class Warehouse(db.Model):
    __tablename__ = 'warehouses'

    warehouse_id  = db.Column(db.String(36), primary_key=True, default=new_uuid)
    name          = db.Column(db.String(150), unique=True, nullable=False)
    code          = db.Column(db.String(20), unique=True, nullable=False)
    address_line1 = db.Column(db.String(255), nullable=False)
    address_line2 = db.Column(db.String(255))
    city          = db.Column(db.String(100), nullable=False)
    state         = db.Column(db.String(100), nullable=False)
    postal_code   = db.Column(db.String(20), nullable=False)
    country_code  = db.Column(db.String(2), nullable=False, default='IN')
    is_active     = db.Column(db.Boolean, nullable=False, default=True)
    created_at    = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Inventory ──────────────────────────────────────────────────────────────────
class Inventory(db.Model):
    __tablename__ = 'inventory'

    inventory_id      = db.Column(db.String(36), primary_key=True, default=new_uuid)
    variant_id        = db.Column(db.String(36), db.ForeignKey('product_variants.variant_id'), nullable=False)
    warehouse_id      = db.Column(db.String(36), db.ForeignKey('warehouses.warehouse_id'), nullable=False)
    quantity          = db.Column(db.Integer, nullable=False, default=0)
    reserved          = db.Column(db.Integer, nullable=False, default=0)
    reorder_threshold = db.Column(db.Integer)
    updated_at        = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    __table_args__ = (db.UniqueConstraint('variant_id', 'warehouse_id'),)

    @property
    def available(self):
        return max(0, self.quantity - self.reserved)


# ── Carts ─────────────────────────────────────────────────────────────────────
class Cart(db.Model):
    __tablename__ = 'carts'

    cart_id       = db.Column(db.String(36), primary_key=True, default=new_uuid)
    user_id       = db.Column(db.String(36), db.ForeignKey('users.user_id', ondelete='SET NULL'))
    session_token = db.Column(db.String(255), unique=True)
    expires_at    = db.Column(db.DateTime(timezone=True))
    created_at    = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    updated_at    = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    items = db.relationship('CartItem', backref='cart', lazy='dynamic', cascade='all, delete-orphan')


# ── Cart Items ─────────────────────────────────────────────────────────────────
class CartItem(db.Model):
    __tablename__ = 'cart_items'

    cart_item_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    cart_id      = db.Column(db.String(36), db.ForeignKey('carts.cart_id', ondelete='CASCADE'), nullable=False)
    variant_id   = db.Column(db.String(36), db.ForeignKey('product_variants.variant_id', ondelete='CASCADE'), nullable=False)
    quantity     = db.Column(db.Integer, nullable=False, default=1)
    added_at     = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    variant = db.relationship('ProductVariant')

    __table_args__ = (db.UniqueConstraint('cart_id', 'variant_id'),)

    # ── Compat properties for cart.html / cart_data ───────────────────────────
    @property
    def id(self):
        return self.cart_item_id

    @property
    def product(self):
        return self.variant.product if self.variant else None

    @property
    def price(self):
        return float(self.variant.price) if self.variant else 0


# ── Orders ─────────────────────────────────────────────────────────────────────
class Order(db.Model):
    __tablename__ = 'orders'

    order_id             = db.Column(db.String(36), primary_key=True, default=new_uuid)
    user_id              = db.Column(db.String(36), db.ForeignKey('users.user_id', ondelete='SET NULL'))
    order_number         = db.Column(db.String(50), unique=True, nullable=False)
    status               = db.Column(db.String(30), nullable=False, default='pending')
    currency             = db.Column(db.String(3), nullable=False, default='INR')
    subtotal             = db.Column(db.Numeric(12, 2), nullable=False)
    discount_amount      = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    tax_amount           = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    shipping_amount      = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    total_amount         = db.Column(db.Numeric(12, 2), nullable=False)
    notes                = db.Column(db.Text)
    ship_to_name         = db.Column(db.String(200), nullable=False)
    ship_to_line1        = db.Column(db.String(255), nullable=False)
    ship_to_line2        = db.Column(db.String(255))
    ship_to_city         = db.Column(db.String(100), nullable=False)
    ship_to_state        = db.Column(db.String(100), nullable=False)
    ship_to_postal_code  = db.Column(db.String(20), nullable=False)
    ship_to_country_code = db.Column(db.String(2), nullable=False, default='IN')
    created_at           = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    updated_at           = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    items          = db.relationship('OrderItem', backref='order', lazy='dynamic')
    status_history = db.relationship('OrderStatusHistory', backref='order',
                                     order_by='OrderStatusHistory.created_at.desc()')
    payments       = db.relationship('Payment', backref='order')

    # ── Compat properties ─────────────────────────────────────────────────────
    @property
    def id(self):
        return self.order_id

    @property
    def total(self):
        return float(self.total_amount)

    @property
    def address(self):
        parts = [self.ship_to_name, self.ship_to_line1]
        if self.ship_to_line2:
            parts.append(self.ship_to_line2)
        parts += [self.ship_to_city, self.ship_to_state, self.ship_to_postal_code]
        return ', '.join(p for p in parts if p)

    @property
    def payment_status(self):
        p = Payment.query.filter_by(order_id=self.order_id).order_by(Payment.created_at.desc()).first()
        return p.status if p else 'unpaid'

    @property
    def fulfillment_status(self):
        return self.status


# ── Order Items ────────────────────────────────────────────────────────────────
class OrderItem(db.Model):
    __tablename__ = 'order_items'

    order_item_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    order_id      = db.Column(db.String(36), db.ForeignKey('orders.order_id'), nullable=False)
    variant_id    = db.Column(db.String(36), db.ForeignKey('product_variants.variant_id', ondelete='SET NULL'))
    product_name  = db.Column(db.String(255), nullable=False)
    variant_sku   = db.Column(db.String(100), nullable=False)
    variant_label = db.Column(db.String(255))
    unit_price    = db.Column(db.Numeric(12, 2), nullable=False)
    quantity      = db.Column(db.Integer, nullable=False)
    line_total    = db.Column(db.Numeric(12, 2), nullable=False)
    created_at    = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    variant = db.relationship('ProductVariant')

    # ── Compat properties ─────────────────────────────────────────────────────
    @property
    def id(self):
        return self.order_item_id

    @property
    def price(self):
        return float(self.unit_price)

    @property
    def product(self):
        # Returns a thin object with .name and .price for template compat
        name  = self.product_name
        price = float(self.unit_price)

        class _P:
            pass
        p       = _P()
        p.name  = name
        p.price = price
        return p


# ── Order Status History ───────────────────────────────────────────────────────
class OrderStatusHistory(db.Model):
    __tablename__ = 'order_status_history'

    history_id         = db.Column(db.String(36), primary_key=True, default=new_uuid)
    order_id           = db.Column(db.String(36), db.ForeignKey('orders.order_id', ondelete='CASCADE'), nullable=False)
    status             = db.Column(db.String(30), nullable=False)
    previous_status    = db.Column(db.String(30))
    note               = db.Column(db.Text)
    changed_by_user_id = db.Column(db.String(36), db.ForeignKey('users.user_id', ondelete='SET NULL'))
    created_at         = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Payments ───────────────────────────────────────────────────────────────────
class Payment(db.Model):
    __tablename__ = 'payments'

    payment_id              = db.Column(db.String(36), primary_key=True, default=new_uuid)
    order_id                = db.Column(db.String(36), db.ForeignKey('orders.order_id'), nullable=False)
    provider                = db.Column(db.String(50), nullable=False, default='manual')
    provider_transaction_id = db.Column(db.String(255), unique=True)
    payment_method          = db.Column(db.String(50), nullable=False, default='cod')
    amount                  = db.Column(db.Numeric(12, 2), nullable=False)
    currency                = db.Column(db.String(3), nullable=False, default='INR')
    status                  = db.Column(db.String(30), nullable=False, default='initiated')
    failure_reason          = db.Column(db.String(255))
    gateway_response        = db.Column(db.JSON)
    created_at              = db.Column(db.DateTime(timezone=True), server_default=db.func.now())
    updated_at              = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Coupons ────────────────────────────────────────────────────────────────────
class Coupon(db.Model):
    __tablename__ = 'coupons'

    coupon_id           = db.Column(db.String(36), primary_key=True, default=new_uuid)
    code                = db.Column(db.String(50), unique=True, nullable=False)
    description         = db.Column(db.String(255))
    discount_type       = db.Column(db.String(20), nullable=False)   # percent / fixed
    discount_value      = db.Column(db.Numeric(12, 2), nullable=False)
    min_order_value     = db.Column(db.Numeric(12, 2))
    max_discount_amount = db.Column(db.Numeric(12, 2))
    max_uses            = db.Column(db.Integer)
    uses_count          = db.Column(db.Integer, nullable=False, default=0)
    valid_from          = db.Column(db.DateTime(timezone=True), nullable=False)
    valid_until         = db.Column(db.DateTime(timezone=True))
    is_active           = db.Column(db.Boolean, nullable=False, default=True)
    created_at          = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Order Coupons (junction) ───────────────────────────────────────────────────
class OrderCoupon(db.Model):
    __tablename__ = 'order_coupons'

    order_id         = db.Column(db.String(36), db.ForeignKey('orders.order_id', ondelete='CASCADE'), primary_key=True)
    coupon_id        = db.Column(db.String(36), db.ForeignKey('coupons.coupon_id'), primary_key=True)
    discount_applied = db.Column(db.Numeric(12, 2), nullable=False)
    applied_at       = db.Column(db.DateTime(timezone=True), server_default=db.func.now())


# ── Reviews ────────────────────────────────────────────────────────────────────
class Review(db.Model):
    __tablename__ = 'reviews'

    review_id            = db.Column(db.String(36), primary_key=True, default=new_uuid)
    product_id           = db.Column(db.String(36), db.ForeignKey('products.product_id', ondelete='CASCADE'), nullable=False)
    user_id              = db.Column(db.String(36), db.ForeignKey('users.user_id', ondelete='CASCADE'), nullable=False)
    order_item_id        = db.Column(db.String(36), db.ForeignKey('order_items.order_item_id', ondelete='SET NULL'))
    rating               = db.Column(db.SmallInteger, nullable=False)
    title                = db.Column(db.String(255))
    body                 = db.Column(db.Text)
    is_verified_purchase = db.Column(db.Boolean, nullable=False, default=False)
    is_published         = db.Column(db.Boolean, nullable=False, default=False)
    created_at           = db.Column(db.DateTime(timezone=True), server_default=db.func.now())

    __table_args__ = (db.UniqueConstraint('product_id', 'user_id'),)


# ── Wishlist ───────────────────────────────────────────────────────────────────
class Wishlist(db.Model):
    __tablename__ = 'wishlist'

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.String(36), db.ForeignKey('users.user_id'), nullable=False)
    product_id = db.Column(db.String(36), db.ForeignKey('products.product_id'), nullable=False)

    product = db.relationship('Product')


# ── Newsletter Subscriber ──────────────────────────────────────────────────────
class NewsletterSubscriber(db.Model):
    __tablename__ = 'newsletter_subscribers'

    id    = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(150), unique=True, nullable=False)
