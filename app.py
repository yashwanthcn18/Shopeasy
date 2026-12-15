# app.py — Main Flask application. All routes live here.

from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from models import (db, User, UserAddress, Address, Category, Brand,
                    Product, ProductVariant, ProductImage, Attribute, AttributeValue,
                    Warehouse, Inventory, Cart, CartItem,
                    Order, OrderItem, OrderStatusHistory, Payment,
                    Coupon, OrderCoupon, Review, Wishlist, NewsletterSubscriber, new_uuid)
import os, re, random, time, requests, secrets, hmac, hashlib
from authlib.integrations.flask_client import OAuth

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'change-this-secret-key')
app.permanent_session_lifetime = 60 * 60 * 24 * 30
_db_url = os.environ.get('DATABASE_URL', 'sqlite:///shop.db')
# Force psycopg2 driver — replace any postgresql variant with explicit psycopg2 dialect
for _prefix in ('postgresql+psycopg://', 'postgres+psycopg://', 'postgresql://', 'postgres://'):
    if _db_url.startswith(_prefix):
        _db_url = 'postgresql+psycopg2://' + _db_url[len(_prefix):]
        break
app.config['SQLALCHEMY_DATABASE_URI'] = _db_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = os.path.join('static', 'images')
app.config['PREFERRED_URL_SCHEME'] = 'https'
ALLOWED_EXTENSIONS = {'jpg', 'jpeg', 'png', 'webp'}

db.init_app(app)

# ── OAuth ─────────────────────────────────────────────────────────────────────
oauth = OAuth(app)

google = oauth.register(
    name='google',
    client_id=os.environ.get('GOOGLE_CLIENT_ID'),
    client_secret=os.environ.get('GOOGLE_CLIENT_SECRET'),
    server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
    client_kwargs={'scope': 'openid email profile'},
)

facebook = oauth.register(
    name='facebook',
    client_id=os.environ.get('FACEBOOK_APP_ID'),
    client_secret=os.environ.get('FACEBOOK_APP_SECRET'),
    access_token_url='https://graph.facebook.com/oauth/access_token',
    authorize_url='https://www.facebook.com/dialog/oauth',
    api_base_url='https://graph.facebook.com/',
    client_kwargs={'scope': 'email public_profile'},
)


# ── Email helper ──────────────────────────────────────────────────────────────
def send_email(to_email, subject, body):
    api_key    = os.environ.get('MAILJET_API_KEY', '')
    secret_key = os.environ.get('MAILJET_SECRET_KEY', '')
    sender     = os.environ.get('MAIL_USERNAME', '')

    if not api_key or not secret_key:
        app.logger.warning('Mailjet credentials not set')
        return False

    try:
        resp = requests.post(
            'https://api.mailjet.com/v3.1/send',
            auth=(api_key, secret_key),
            json={'Messages': [{'From': {'Email': sender, 'Name': 'KAPIQ'},
                                'To': [{'Email': to_email}],
                                'Subject': subject, 'TextPart': body}]},
            timeout=10
        )
        return resp.status_code == 200
    except Exception as e:
        app.logger.error(f'Email send failed: {e}')
        return False


# ── Cart helpers ──────────────────────────────────────────────────────────────
def _get_cart_no_create():
    """Return the current cart without creating one. Returns None if not found."""
    if 'user_id' in session:
        return Cart.query.filter_by(user_id=str(session['user_id'])).first()
    token = session.get('cart_token')
    if token:
        return Cart.query.filter_by(session_token=token).first()
    return None


def get_or_create_cart():
    """Return the current cart, creating one if needed."""
    if 'user_id' in session:
        uid  = str(session['user_id'])
        cart = Cart.query.filter_by(user_id=uid).first()
        if not cart:
            cart = Cart(user_id=uid)
            db.session.add(cart)
            db.session.commit()
        return cart
    # Guest — use session token
    token = session.get('cart_token')
    if token:
        cart = Cart.query.filter_by(session_token=token).first()
        if cart:
            return cart
    token = secrets.token_urlsafe(32)
    session['cart_token'] = token
    session.modified = True
    cart = Cart(session_token=token)
    db.session.add(cart)
    db.session.commit()
    return cart


def merge_guest_cart(user_id):
    """After login, merge guest DB cart into user's DB cart."""
    token = session.pop('cart_token', None)
    if not token:
        return
    guest_cart = Cart.query.filter_by(session_token=token).first()
    if not guest_cart:
        return

    user_cart = Cart.query.filter_by(user_id=user_id).first()
    if not user_cart:
        # Re-use guest cart as user cart
        guest_cart.user_id      = user_id
        guest_cart.session_token = None
        db.session.commit()
        return

    for item in guest_cart.items.all():
        existing = CartItem.query.filter_by(
            cart_id=user_cart.cart_id, variant_id=item.variant_id
        ).first()
        if existing:
            existing.quantity += item.quantity
        else:
            db.session.add(CartItem(
                cart_id=user_cart.cart_id,
                variant_id=item.variant_id,
                quantity=item.quantity
            ))
    db.session.delete(guest_cart)
    db.session.commit()


# ── Context processor ─────────────────────────────────────────────────────────
@app.context_processor
def inject_cart_count():
    cart = _get_cart_no_create()
    cart_count     = 0
    wishlist_count = 0
    if cart:
        cart_count = db.session.query(
            db.func.coalesce(db.func.sum(CartItem.quantity), 0)
        ).filter_by(cart_id=cart.cart_id).scalar() or 0
    if 'user_id' in session:
        wishlist_count = Wishlist.query.filter_by(user_id=str(session['user_id'])).count()
    return {'cart_count': int(cart_count), 'wishlist_count': wishlist_count}


@app.template_filter('count_orders')
def count_orders(user_id):
    return Order.query.filter_by(user_id=user_id).count()


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


# ── Helper: current logged-in user ───────────────────────────────────────────
def current_user():
    if 'user_id' in session:
        return User.query.get(str(session['user_id']))
    return None


# ── Category / Brand helpers ──────────────────────────────────────────────────
def get_or_create_category(name):
    if not name:
        name = 'General'
    cat = Category.query.filter_by(name=name).first()
    if not cat:
        slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
        base = slug
        i = 0
        while Category.query.filter_by(slug=slug).first():
            i += 1
            slug = f"{base}-{i}"
        cat = Category(name=name, slug=slug)
        db.session.add(cat)
        db.session.flush()
    return cat


def get_or_create_brand(name):
    if not name:
        return None
    brand = Brand.query.filter_by(name=name).first()
    if not brand:
        slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
        base = slug
        i = 0
        while Brand.query.filter_by(slug=slug).first():
            i += 1
            slug = f"{base}-{i}"
        brand = Brand(name=name, slug=slug)
        db.session.add(brand)
        db.session.flush()
    return brand


def get_or_create_warehouse():
    wh = Warehouse.query.first()
    if not wh:
        wh = Warehouse(
            name='Main Warehouse', code='MAIN-01',
            address_line1='C/O N SRINIVASA, AMALDAR GUNDAPPA STREET',
            city='TUMAKURU', state='KARNATAKA', postal_code='572101'
        )
        db.session.add(wh)
        db.session.flush()
    return wh


def generate_order_number():
    from datetime import datetime
    year  = datetime.now().year
    count = Order.query.filter(Order.order_number.like(f'ORD-{year}-%')).count()
    return f'ORD-{year}-{count + 1:05d}'


# ── Seed default products if none exist ──────────────────────────────────────
def seed_products():
    if Product.query.count() > 0:
        return

    wh = get_or_create_warehouse()
    cat = get_or_create_category('Medal Holders')
    brand = get_or_create_brand('KAPIQ')

    samples = [
        ('The Medal Holder Lite',
         'Plastic casing, wall mount with 3-pin nail. Pack of 4 holders.',
         'Wall mount medal holder, Pack of 4', 599, 699, 'MH-LITE-001',
         '/static/images/medal-lite-3.jpg', 50),
        ('The Magnetic Medal Holder',
         'Magnetic attachment for easy medal display. No nails needed. Pack of 4.',
         'Magnetic medal holder, Pack of 4', 799, 999, 'MH-MAG-001',
         '', 50),
        ('The Minimalist Medal Holder',
         'Clean, minimal design. Slim profile, wall mount. Pack of 4.',
         'Minimalist medal holder, Pack of 4', 849, 999, 'MH-MIN-001',
         '', 50),
        ('The Fridge Magnetic Medal Holder',
         'Sticks to any magnetic surface like a fridge. No drilling needed. Pack of 4.',
         'Fridge magnetic medal holder, Pack of 4', 699, 899, 'MH-FRIDGE-001',
         '', 50),
    ]

    for name, desc, short_desc, price, compare_price, sku, img_url, stock in samples:
        slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
        p = Product(
            category_id=cat.category_id, brand_id=brand.brand_id,
            name=name, slug=slug, description=desc, short_description=short_desc
        )
        db.session.add(p)
        db.session.flush()

        if img_url:
            db.session.add(ProductImage(
                product_id=p.product_id, url=img_url,
                alt_text=name, is_primary=True
            ))

        v = ProductVariant(product_id=p.product_id, sku=sku,
                           price=price, compare_price=compare_price)
        db.session.add(v)
        db.session.flush()

        db.session.add(Inventory(
            variant_id=v.variant_id, warehouse_id=wh.warehouse_id,
            quantity=stock, reserved=0
        ))

    db.session.commit()


# ── Migration: old schema → new schema ───────────────────────────────────────
def migrate_old_data():
    if Product.query.count() > 0:
        return  # already migrated

    app.logger.info('Starting data migration from old schema…')
    wh = get_or_create_warehouse()

    # ── Migrate products ──────────────────────────────────────────────────────
    try:
        old_products = db.session.execute(db.text('SELECT * FROM product')).fetchall()
    except Exception:
        app.logger.info('No old product table, skipping product migration')
        old_products = []

    cats   = {}
    brands = {}

    for old_p in old_products:
        try:
            cat_name   = getattr(old_p, 'category', None) or 'General'
            brand_name = getattr(old_p, 'brand', None)

            if cat_name not in cats:
                cats[cat_name] = get_or_create_category(cat_name)
            cat = cats[cat_name]

            if brand_name not in brands:
                brands[brand_name] = get_or_create_brand(brand_name)
            brand = brands[brand_name]

            slug = re.sub(r'[^a-z0-9]+', '-', (old_p.name or '').lower()).strip('-') or new_uuid()
            base = slug
            i = 0
            while Product.query.filter_by(slug=slug).first():
                i += 1
                slug = f"{base}-{i}"

            p = Product(
                category_id=cat.category_id,
                brand_id=brand.brand_id if brand else None,
                name=old_p.name,
                slug=slug,
                description=getattr(old_p, 'description', None),
                short_description=getattr(old_p, 'short_description', None),
                is_active=getattr(old_p, 'is_active', True) or True,
            )
            db.session.add(p)
            db.session.flush()

            img_url = getattr(old_p, 'image_url', None)
            if img_url:
                db.session.add(ProductImage(
                    product_id=p.product_id, url=img_url,
                    alt_text=old_p.name, is_primary=True
                ))

            old_sku = getattr(old_p, 'sku', None)
            sku     = old_sku or f"SKU-{p.product_id[:8].upper()}"
            if ProductVariant.query.filter_by(sku=sku).first():
                sku = f"{sku}-{p.product_id[:4]}"

            v = ProductVariant(
                product_id    = p.product_id,
                sku           = sku,
                price         = float(old_p.price or 0),
                compare_price = float(old_p.compare_price) if getattr(old_p, 'compare_price', None) else None,
                is_active     = True,
            )
            db.session.add(v)
            db.session.flush()

            stock = int(getattr(old_p, 'stock', 10) or 10)
            db.session.add(Inventory(
                variant_id=v.variant_id, warehouse_id=wh.warehouse_id,
                quantity=stock, reserved=0
            ))
        except Exception as e:
            app.logger.warning(f'Product migration error for {getattr(old_p, "name", "?")}: {e}')

    # ── Migrate users ─────────────────────────────────────────────────────────
    try:
        old_users = db.session.execute(db.text('SELECT * FROM "user"')).fetchall()
        for old_u in old_users:
            if User.query.filter_by(email=old_u.email).first():
                continue
            fn = getattr(old_u, 'first_name', None)
            ln = getattr(old_u, 'last_name', None)
            n  = getattr(old_u, 'name', '') or ''
            if not fn:
                parts = n.split()
                fn = parts[0] if parts else ''
                ln = ' '.join(parts[1:]) if len(parts) > 1 else ''
            u = User(
                email         = old_u.email,
                password_hash = old_u.password,
                first_name    = fn or '',
                last_name     = ln or '',
                phone         = getattr(old_u, 'phone', None),
                role          = getattr(old_u, 'role', 'customer') or 'customer',
                is_active     = getattr(old_u, 'is_active', True) or True,
                is_verified   = getattr(old_u, 'is_verified', True) or True,
                verify_token  = getattr(old_u, 'verify_token', None),
            )
            db.session.add(u)
    except Exception as e:
        app.logger.warning(f'User migration error: {e}')

    # ── Migrate addresses ─────────────────────────────────────────────────────
    try:
        old_addrs = db.session.execute(db.text('SELECT * FROM address')).fetchall()
        for oa in old_addrs:
            owner = User.query.filter(
                db.text("user_id IN (SELECT user_id FROM users WHERE email = "
                        "(SELECT email FROM \"user\" WHERE id = :uid))")
            ).params(uid=oa.user_id).first()
            if not owner:
                continue
            db.session.add(UserAddress(
                user_id     = owner.user_id,
                name        = getattr(oa, 'name', ''),
                phone       = getattr(oa, 'phone', None),
                line1       = getattr(oa, 'line1', '') or '',
                line2       = getattr(oa, 'line2', None),
                city        = getattr(oa, 'city', '') or '',
                state       = getattr(oa, 'state', '') or '',
                postal_code = getattr(oa, 'pincode', '') or '',
                is_default  = getattr(oa, 'is_default', False) or False,
            ))
    except Exception as e:
        app.logger.warning(f'Address migration error: {e}')

    try:
        db.session.commit()
        app.logger.info('Data migration completed.')
    except Exception as e:
        db.session.rollback()
        app.logger.error(f'Migration commit failed: {e}')


# ═════════════════════════════════════════════════════════════════════════════
#  AUTH
# ═════════════════════════════════════════════════════════════════════════════

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        first_name = request.form.get('first_name', '').strip()
        last_name  = request.form.get('last_name', '').strip()
        name       = request.form.get('name', '').strip()
        email      = request.form['email']
        password   = request.form['password']

        if first_name:
            display_name = f"{first_name} {last_name}".strip()
        else:
            display_name = name
            first_name   = name.split()[0] if name else ''
            last_name    = ' '.join(name.split()[1:]) if len(name.split()) > 1 else ''

        if User.query.filter_by(email=email).first():
            flash('Email already registered. Please log in.')
            return redirect(url_for('login'))

        hashed = generate_password_hash(password)
        token  = secrets.token_urlsafe(32)
        user   = User(
            email         = email,
            password_hash = hashed,
            first_name    = first_name,
            last_name     = last_name,
            is_verified   = False,
            verify_token  = token,
        )
        db.session.add(user)
        db.session.commit()

        link = url_for('verify_email', token=token, _external=True)
        sent = send_email(
            email,
            'KAPIQ — Please verify your email',
            f"Hi {display_name},\n\nClick below to verify your KAPIQ account:\n\n{link}\n\n— KAPIQ Team"
        )

        if sent:
            flash('Account created! Check your inbox for the verification link.')
        else:
            flash('Account created but verification email failed. Contact support.')
        return redirect(url_for('login'))

    return render_template('signup.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email    = request.form['email']
        password = request.form['password']

        user = User.query.filter_by(email=email).first()

        if not user or not check_password_hash(user.password_hash, password):
            flash('Invalid email or password.')
            return redirect(url_for('login'))

        if not user.is_verified:
            flash('Please verify your email first.')
            return redirect(url_for('login'))

        session.permanent   = True
        session['user_id']  = user.user_id
        merge_guest_cart(user.user_id)
        flash(f'Welcome back, {user.full_name}!', 'login_success')
        next_page = request.args.get('next') or request.form.get('next')
        if next_page == 'checkout':
            return redirect(url_for('checkout'))
        return redirect(url_for('home'))

    return render_template('login.html')


@app.route('/resend-verification', methods=['POST'])
def resend_verification():
    email = request.form.get('email', '').strip()
    user  = User.query.filter_by(email=email).first()
    if user and not user.is_verified:
        token = secrets.token_urlsafe(32)
        user.verify_token = token
        db.session.commit()
        link = url_for('verify_email', token=token, _external=True)
        send_email(email, 'KAPIQ — Verify your email',
                   f"Hi {user.full_name},\n\nNew verification link:\n\n{link}\n\n— KAPIQ Team")
    flash('If that email exists and is unverified, a new link has been sent.')
    return redirect(url_for('login'))


@app.route('/auth/google')
def google_login():
    redirect_uri = os.environ.get(
        'GOOGLE_REDIRECT_URI',
        url_for('google_callback', _external=True, _scheme='https')
    )
    return google.authorize_redirect(redirect_uri)


@app.route('/auth/google/callback')
def google_callback():
    try:
        token     = google.authorize_access_token()
        user_info = token.get('userinfo')
        email     = user_info['email']
        name      = user_info.get('name', email.split('@')[0])
    except Exception as e:
        app.logger.error(f'Google OAuth error: {e}')
        flash('Google login failed. Please try again.')
        return redirect(url_for('login'))

    user = User.query.filter_by(email=email).first()
    if not user:
        parts = name.split()
        user = User(
            email         = email,
            password_hash = generate_password_hash(secrets.token_hex(16)),
            first_name    = parts[0] if parts else '',
            last_name     = ' '.join(parts[1:]) if len(parts) > 1 else '',
            is_verified   = True,
        )
        db.session.add(user)
        db.session.commit()
    elif not user.is_verified:
        user.is_verified = True
        db.session.commit()

    session.permanent  = True
    session['user_id'] = user.user_id
    merge_guest_cart(user.user_id)
    return redirect(url_for('home'))


@app.route('/auth/facebook')
def facebook_login():
    redirect_uri = url_for('facebook_callback', _external=True)
    return facebook.authorize_redirect(redirect_uri)


@app.route('/auth/facebook/callback')
def facebook_callback():
    try:
        facebook.authorize_access_token()
        resp      = facebook.get('me?fields=id,name,email')
        user_info = resp.json()
        email     = user_info.get('email')
        name      = user_info.get('name', 'User')
    except Exception as e:
        app.logger.error(f'Facebook OAuth error: {e}')
        flash('Facebook login failed. Please try again.')
        return redirect(url_for('login'))

    if not email:
        flash('Facebook did not share your email. Please use email/password login.')
        return redirect(url_for('login'))

    user = User.query.filter_by(email=email).first()
    if not user:
        parts = name.split()
        user = User(
            email         = email,
            password_hash = generate_password_hash(secrets.token_hex(16)),
            first_name    = parts[0] if parts else '',
            last_name     = ' '.join(parts[1:]) if len(parts) > 1 else '',
            is_verified   = True,
        )
        db.session.add(user)
        db.session.commit()
    elif not user.is_verified:
        user.is_verified = True
        db.session.commit()

    session.permanent  = True
    session['user_id'] = user.user_id
    merge_guest_cart(user.user_id)
    return redirect(url_for('home'))


@app.route('/verify-email/<token>')
def verify_email(token):
    user = User.query.filter_by(verify_token=token).first()
    if not user:
        flash('Invalid or already used verification link.')
        return redirect(url_for('login'))
    user.is_verified  = True
    user.verify_token = None
    db.session.commit()
    flash('Email verified! You can now log in.')
    return redirect(url_for('home'))


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/guest-login')
def guest_login():
    if 'guest_cart' not in session:
        session['guest_cart'] = {}
    return redirect(url_for('home'))


@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form['email'].strip()
        user  = User.query.filter_by(email=email).first()
        if not user:
            flash('No account found with that email.')
            return redirect(url_for('forgot_password'))

        otp = str(random.randint(100000, 999999))
        session['otp']        = otp
        session['otp_email']  = email
        session['otp_expiry'] = time.time() + 300

        sent = send_email(email, 'KAPIQ — Password Reset OTP',
                          f"Your OTP: {otp}\n\nValid for 5 minutes. — KAPIQ Team")
        if not sent:
            flash('Could not send email. Please check MAIL credentials.')
            return redirect(url_for('forgot_password'))
        flash(f'OTP sent to {email}.')
        return redirect(url_for('verify_otp'))

    return render_template('forgot_password.html')


@app.route('/verify-otp', methods=['GET', 'POST'])
def verify_otp():
    if 'otp' not in session:
        return redirect(url_for('forgot_password'))

    if request.method == 'POST':
        entered = request.form['otp'].strip()
        if time.time() > session.get('otp_expiry', 0):
            session.pop('otp', None)
            flash('OTP expired. Request a new one.')
            return redirect(url_for('forgot_password'))
        if entered != session['otp']:
            flash('Incorrect OTP.')
            return redirect(url_for('verify_otp'))
        session['otp_verified'] = True
        session.pop('otp', None)
        return redirect(url_for('reset_password'))

    return render_template('verify_otp.html')


@app.route('/reset-password', methods=['GET', 'POST'])
def reset_password():
    if not session.get('otp_verified'):
        return redirect(url_for('forgot_password'))

    if request.method == 'POST':
        email        = session.get('otp_email')
        new_password = request.form['new_password']
        user = User.query.filter_by(email=email).first()
        if user:
            user.password_hash = generate_password_hash(new_password)
            db.session.commit()
        session.pop('otp_verified', None)
        session.pop('otp_email', None)
        flash('Password updated. Please log in.')
        return redirect(url_for('login'))

    return render_template('reset_password.html')


# ── Profile ───────────────────────────────────────────────────────────────────
@app.route('/profile')
def profile_redirect():
    return redirect('/account')


@app.route('/account', methods=['GET', 'POST'])
def profile():
    user = current_user()
    if not user:
        return redirect(url_for('login'))

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'update_details':
            first = request.form.get('first_name', '').strip()
            last  = request.form.get('last_name', '').strip()
            if first:
                user.first_name = first
                user.last_name  = last
            user.phone = request.form.get('phone', '').strip()
            new_pw = request.form.get('password', '').strip()
            if new_pw:
                user.password_hash = generate_password_hash(new_pw)
            db.session.commit()
            flash('Account details updated.')

        elif action == 'change_email':
            new_email = request.form.get('email', '').strip().lower()
            if not new_email:
                flash('Email cannot be empty.')
            elif new_email == user.email:
                flash('That is already your current email.')
            elif User.query.filter_by(email=new_email).first():
                flash('That email is already used by another account.')
            else:
                token = secrets.token_urlsafe(32)
                user.verify_token = token
                user.is_verified  = False
                user.email        = new_email
                db.session.commit()
                link = url_for('verify_email', token=token, _external=True, _scheme='https')
                send_email(new_email, 'KAPIQ — Verify your new email',
                           f'Hi {user.full_name},\n\nVerify your new email:\n{link}')
                session.clear()
                flash('Email changed. Verify your new email before logging in again.')
                return redirect(url_for('login'))

        return redirect(url_for('profile'))

    user_orders = Order.query.filter_by(user_id=user.user_id).order_by(Order.created_at.desc()).all()
    addresses   = UserAddress.query.filter_by(user_id=user.user_id).order_by(UserAddress.is_default.desc()).all()
    return render_template('profile.html', user=user, orders=user_orders, addresses=addresses)


@app.route('/account/order/<order_id>')
def order_detail(order_id):
    user = current_user()
    if not user:
        return redirect(url_for('login'))
    order = Order.query.filter_by(order_id=order_id, user_id=user.user_id).first_or_404()
    return render_template('order_detail.html', user=user, order=order)


@app.route('/account/addresses/add', methods=['POST'])
def add_address():
    user = current_user()
    if not user:
        return redirect(url_for('login'))
    make_default = request.form.get('is_default') == '1'
    if make_default:
        UserAddress.query.filter_by(user_id=user.user_id).update({'is_default': False})
    first = request.form.get('first_name', '').strip()
    last  = request.form.get('last_name', '').strip()
    addr = UserAddress(
        user_id     = user.user_id,
        label       = request.form.get('label', '').strip() or None,
        addr_type   = request.form.get('addr_type', 'home'),
        name        = f"{first} {last}".strip() or request.form.get('name', '').strip(),
        phone       = request.form.get('phone', '').strip() or None,
        company     = request.form.get('company', '').strip() or None,
        line1       = request.form.get('line1', '').strip(),
        line2       = request.form.get('line2', '').strip() or None,
        city        = request.form.get('city', '').strip(),
        state       = request.form.get('state', '').strip(),
        postal_code = request.form.get('pincode', '').strip(),
        country_code= 'IN',
        is_default  = make_default,
    )
    db.session.add(addr)
    db.session.commit()
    flash('Address saved.')
    return redirect(url_for('profile') + '#addresses')


@app.route('/account/addresses/delete/<addr_id>', methods=['POST'])
def delete_address(addr_id):
    user = current_user()
    if not user:
        return redirect(url_for('login'))
    addr = UserAddress.query.filter_by(address_id=addr_id, user_id=user.user_id).first_or_404()
    db.session.delete(addr)
    db.session.commit()
    flash('Address removed.')
    return redirect(url_for('profile') + '#addresses')


@app.route('/account/addresses/default/<addr_id>', methods=['POST'])
def set_default_address(addr_id):
    user = current_user()
    if not user:
        return redirect(url_for('login'))
    UserAddress.query.filter_by(user_id=user.user_id).update({'is_default': False})
    addr = UserAddress.query.filter_by(address_id=addr_id, user_id=user.user_id).first_or_404()
    addr.is_default = True
    db.session.commit()
    return redirect(url_for('profile') + '#addresses')


@app.route('/newsletter/subscribe', methods=['POST'])
def newsletter_subscribe():
    email = request.form.get('email', '').strip()
    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return jsonify(success=False, message='Invalid email address.')
    if NewsletterSubscriber.query.filter_by(email=email).first():
        return jsonify(success=True, message='You are already subscribed!')
    db.session.add(NewsletterSubscriber(email=email))
    db.session.commit()
    return jsonify(success=True, message='Thanks for subscribing!')


# ── Static pages ──────────────────────────────────────────────────────────────
@app.route('/about')
def about():
    return render_template('pages/about.html', user=current_user())

@app.route('/privacy')
def privacy():
    return render_template('pages/privacy.html', user=current_user())

@app.route('/refund')
def refund():
    return render_template('pages/refund.html', user=current_user())

@app.route('/terms')
def terms():
    return render_template('pages/terms.html', user=current_user())

@app.route('/contact')
def contact():
    return render_template('pages/contact.html', user=current_user())


# ═════════════════════════════════════════════════════════════════════════════
#  HOME
# ═════════════════════════════════════════════════════════════════════════════

@app.route('/')
def home():
    q    = request.args.get('q', '').strip()
    sort = request.args.get('sort', '')

    query = Product.query.filter_by(is_active=True).filter(Product.deleted_at == None)
    if q:
        query = query.filter(
            Product.name.ilike(f'%{q}%') | Product.description.ilike(f'%{q}%')
        )

    products = query.all()

    # Sort by variant price via Python (works across SQLite and PostgreSQL)
    if sort == 'low':
        products = sorted(products, key=lambda p: p.price)
    elif sort == 'high':
        products = sorted(products, key=lambda p: p.price, reverse=True)

    wishlist_ids = []
    if 'user_id' in session:
        wishlist_ids = [w.product_id for w in Wishlist.query.filter_by(user_id=str(session['user_id'])).all()]

    return render_template('home.html', products=products, user=current_user(),
                           q=q, sort=sort, wishlist_ids=wishlist_ids)


@app.route('/product/<product_id>')
def product_detail(product_id):
    product = Product.query.filter_by(product_id=product_id, is_active=True).first_or_404()
    in_wishlist = False
    if 'user_id' in session:
        in_wishlist = bool(Wishlist.query.filter_by(
            user_id=str(session['user_id']), product_id=product_id
        ).first())

    variants = Product.query.filter_by(
        category_id=product.category_id, is_active=True
    ).filter(Product.deleted_at == None).all()

    related = Product.query.filter(
        Product.product_id != product_id,
        Product.category_id != product.category_id,
        Product.is_active == True,
        Product.deleted_at == None
    ).limit(4).all()

    from datetime import datetime, timedelta
    delivery_date = (datetime.now() + timedelta(days=7)).strftime('%A, %d %b')

    return render_template('product_detail.html', product=product, user=current_user(),
                           in_wishlist=in_wishlist, related=related,
                           variants=variants, delivery_date=delivery_date)


# ═════════════════════════════════════════════════════════════════════════════
#  CART
# ═════════════════════════════════════════════════════════════════════════════

@app.route('/cart/data')
def cart_data():
    cart = _get_cart_no_create()
    if not cart:
        return jsonify(items=[], total=0)

    items = cart.items.all()
    total = sum(float(i.variant.price) * i.quantity for i in items if i.variant)
    result = []
    for i in items:
        if not i.variant:
            continue
        result.append({
            'id':       i.cart_item_id,
            'name':     i.variant.product.name if i.variant.product else '',
            'price':    float(i.variant.price),
            'quantity': i.quantity,
            'subtotal': float(i.variant.price) * i.quantity,
            'image':    i.variant.product.image_url if i.variant.product else '',
        })
    return jsonify(items=result, total=total)


@app.route('/buy-now/<product_id>')
def buy_now(product_id):
    if 'user_id' not in session:
        flash('Please log in to continue.')
        return redirect(url_for('login', next=f'/buy-now/{product_id}'))
    product = Product.query.filter_by(product_id=product_id, is_active=True).first_or_404()
    variant = product.default_variant
    if not variant:
        flash('This product is unavailable.')
        return redirect(request.referrer or url_for('home'))
    # Store buy-now item in session — bypasses cart
    session['buy_now'] = {
        'variant_id':   variant.variant_id,
        'product_name': product.name,
        'price':        float(variant.price),
        'quantity':     1,
    }
    session.modified = True
    return redirect(url_for('checkout'))


@app.route('/cart/add/<product_id>')
def add_to_cart(product_id):
    product = Product.query.filter_by(product_id=product_id, is_active=True).first_or_404()
    variant = product.default_variant
    if not variant:
        flash('This product is unavailable.')
        return redirect(request.referrer or url_for('home'))

    cart = get_or_create_cart()
    item = CartItem.query.filter_by(cart_id=cart.cart_id, variant_id=variant.variant_id).first()
    if item:
        item.quantity += 1
    else:
        db.session.add(CartItem(
            cart_id=cart.cart_id, variant_id=variant.variant_id, quantity=1
        ))
    db.session.commit()
    return redirect(request.referrer or url_for('home'))


@app.route('/cart/update/<item_id>/<action>')
def update_cart(item_id, action):
    item = CartItem.query.get_or_404(item_id)
    if action == 'increase':
        item.quantity += 1
        db.session.commit()
    elif action == 'decrease':
        if item.quantity > 1:
            item.quantity -= 1
            db.session.commit()
        else:
            db.session.delete(item)
            db.session.commit()
    return redirect(url_for('cart'))


@app.route('/cart/remove/<item_id>')
def remove_from_cart(item_id):
    item = CartItem.query.get_or_404(item_id)
    db.session.delete(item)
    db.session.commit()
    return redirect(url_for('cart'))


# Keep legacy guest routes pointing to the same handlers (both now DB-based)
@app.route('/cart/update-guest/<product_id>/<action>')
def update_guest_cart(product_id, action):
    cart = _get_cart_no_create()
    if cart:
        product = Product.query.get(product_id)
        if product and product.default_variant:
            item = CartItem.query.filter_by(
                cart_id=cart.cart_id, variant_id=product.default_variant.variant_id
            ).first()
            if item:
                return update_cart(item.cart_item_id, action)
    return redirect(url_for('cart'))


@app.route('/cart/remove-guest/<product_id>')
def remove_guest_cart(product_id):
    cart = _get_cart_no_create()
    if cart:
        product = Product.query.get(product_id)
        if product and product.default_variant:
            item = CartItem.query.filter_by(
                cart_id=cart.cart_id, variant_id=product.default_variant.variant_id
            ).first()
            if item:
                db.session.delete(item)
                db.session.commit()
    return redirect(url_for('cart'))


@app.route('/cart')
def cart():
    cart_obj   = _get_cart_no_create()
    is_guest   = 'user_id' not in session
    items      = cart_obj.items.all() if cart_obj else []
    total      = sum(float(i.variant.price) * i.quantity for i in items if i.variant)
    return render_template('cart.html', items=items, total=total,
                           user=current_user(), is_guest=is_guest)


# ═════════════════════════════════════════════════════════════════════════════
#  WISHLIST
# ═════════════════════════════════════════════════════════════════════════════

@app.route('/wishlist')
def wishlist():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    items = Wishlist.query.filter_by(user_id=str(session['user_id'])).all()
    return render_template('wishlist.html', items=items, user=current_user())


@app.route('/wishlist/add/<product_id>')
def wishlist_add(product_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    user_id = str(session['user_id'])
    if not Wishlist.query.filter_by(user_id=user_id, product_id=product_id).first():
        db.session.add(Wishlist(user_id=user_id, product_id=product_id))
        db.session.commit()
    return redirect(request.referrer or url_for('home'))


@app.route('/wishlist/remove/<product_id>')
def wishlist_remove(product_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    item = Wishlist.query.filter_by(
        user_id=str(session['user_id']), product_id=product_id
    ).first()
    if item:
        db.session.delete(item)
        db.session.commit()
    return redirect(request.referrer or url_for('wishlist'))


# ═════════════════════════════════════════════════════════════════════════════
#  CHECKOUT  (COD — Razorpay integration done separately)
# ═════════════════════════════════════════════════════════════════════════════

INDIAN_STATES = [
    'Andaman and Nicobar Islands','Andhra Pradesh','Arunachal Pradesh','Assam','Bihar',
    'Chandigarh','Chhattisgarh','Dadra and Nagar Haveli and Daman and Diu','Delhi',
    'Goa','Gujarat','Haryana','Himachal Pradesh','Jammu and Kashmir','Jharkhand',
    'Karnataka','Kerala','Ladakh','Lakshadweep','Madhya Pradesh','Maharashtra',
    'Manipur','Meghalaya','Mizoram','Nagaland','Odisha','Puducherry','Punjab',
    'Rajasthan','Sikkim','Tamil Nadu','Telangana','Tripura','Uttar Pradesh',
    'Uttarakhand','West Bengal',
]

@app.route('/checkout', methods=['GET'])
def checkout():
    if 'user_id' not in session:
        flash('Please log in or create an account to complete your order.')
        return redirect(url_for('login', next='checkout'))

    user_id   = str(session['user_id'])
    user      = current_user()
    addresses = UserAddress.query.filter_by(user_id=user_id).order_by(UserAddress.is_default.desc()).all()

    # Buy Now flow — single item, qty 1, from session
    if 'buy_now' in session:
        bn = session['buy_now']
        variant = ProductVariant.query.get(bn['variant_id'])

        class _BuyNowItem:
            pass

        fake = _BuyNowItem()
        fake.id       = bn['variant_id']
        fake.quantity = 1
        fake.price    = bn['price']
        fake.variant  = variant

        class _P:
            pass
        p = _P(); p.name = bn['product_name']; p.price = bn['price']
        fake.product = p

        total = bn['price']
        return render_template('checkout.html', items=[fake], total=total,
                               user=user, addresses=addresses, is_buy_now=True,
                               indian_states=INDIAN_STATES)

    # Normal cart checkout
    cart_obj = _get_cart_no_create()
    items    = cart_obj.items.all() if cart_obj else []

    if not items:
        flash('Your cart is empty.')
        return redirect(url_for('cart'))

    total = sum(float(i.variant.price) * i.quantity for i in items if i.variant)
    return render_template('checkout.html', items=items, total=total,
                           user=user, addresses=addresses, is_buy_now=False,
                           indian_states=INDIAN_STATES)


@app.route('/checkout/place-order', methods=['POST'])
def place_order():
    if 'user_id' not in session:
        return jsonify(error='Not logged in'), 401

    user_id  = str(session['user_id'])
    is_buy_now = 'buy_now' in session

    if is_buy_now:
        bn = session['buy_now']
        variant = ProductVariant.query.get(bn['variant_id'])

        class _FakeItem:
            pass
        fi = _FakeItem()
        fi.quantity = 1
        fi.variant  = variant
        items = [fi] if variant else []
    else:
        cart_obj = _get_cart_no_create()
        items    = cart_obj.items.all() if cart_obj else []

    if not items:
        return jsonify(error='Cart is empty'), 400

    first      = request.form.get('ship_first_name', '').strip()
    last       = request.form.get('ship_last_name', '').strip()
    ship_name  = f"{first} {last}".strip() or request.form.get('ship_name', '').strip()
    ship_line1 = request.form.get('ship_line1', '').strip()
    ship_line2 = request.form.get('ship_line2', '').strip() or None
    ship_city  = request.form.get('ship_city', '').strip()
    ship_state = request.form.get('ship_state', '').strip()
    ship_pin   = request.form.get('ship_pin', '').strip()

    if not all([ship_name, ship_line1, ship_city, ship_state, ship_pin]):
        flash('Please fill in all required shipping fields.')
        return redirect(url_for('checkout'))

    subtotal = sum(float(i.variant.price) * i.quantity for i in items if i.variant)

    order = Order(
        user_id              = user_id,
        order_number         = generate_order_number(),
        status               = 'pending',
        currency             = 'INR',
        subtotal             = subtotal,
        discount_amount      = 0,
        tax_amount           = 0,
        shipping_amount      = 0,
        total_amount         = subtotal,
        ship_to_name         = ship_name,
        ship_to_line1        = ship_line1,
        ship_to_line2        = ship_line2,
        ship_to_city         = ship_city,
        ship_to_state        = ship_state,
        ship_to_postal_code  = ship_pin,
        ship_to_country_code = 'IN',
    )
    db.session.add(order)
    db.session.flush()

    for i in items:
        if not i.variant:
            continue
        db.session.add(OrderItem(
            order_id      = order.order_id,
            variant_id    = i.variant.variant_id,
            product_name  = i.variant.product.name if i.variant.product else '',
            variant_sku   = i.variant.sku,
            variant_label = i.variant.variant_label,
            unit_price    = i.variant.price,
            quantity      = i.quantity,
            line_total    = float(i.variant.price) * i.quantity,
        ))

    db.session.add(OrderStatusHistory(
        order_id        = order.order_id,
        status          = 'pending',
        previous_status = None,
        note            = 'Order placed',
    ))

    # Clear cart or buy-now session
    if is_buy_now:
        session.pop('buy_now', None)
    else:
        if cart_obj:
            db.session.delete(cart_obj)
        session.pop('cart_token', None)

    db.session.commit()

    flash(f'Order {order.order_number} placed successfully! We will contact you to confirm.')
    return redirect(url_for('profile') + '#orders')


# Keep old Razorpay routes stub (will be properly integrated later)
@app.route('/checkout/create-order', methods=['POST'])
def create_razorpay_order():
    return jsonify(error='Payment gateway not configured yet. Please use Place Order.'), 503


@app.route('/checkout/verify-payment', methods=['POST'])
def verify_payment():
    return jsonify(error='Payment gateway not configured yet.'), 503


@app.route('/orders')
def orders():
    return redirect(url_for('profile') + '#orders')


# ═════════════════════════════════════════════════════════════════════════════
#  ADMIN
# ═════════════════════════════════════════════════════════════════════════════

def admin_required():
    return session.get('is_admin') is True


# ── DB-Viewer-only access (read-only, separate from admin) ───────────────────
DB_VIEWER_USERS = {
    'vivek111': os.environ.get('DB_VIEWER_PASS_VIVEK', 'vivek@kapiq123'),
}

def db_viewer_required():
    return session.get('is_admin') is True or session.get('is_db_viewer') is True

@app.route('/db-viewer/login', methods=['GET', 'POST'])
def db_viewer_login():
    if request.method == 'POST':
        uname = request.form.get('username', '')
        passwd = request.form.get('password', '')
        if uname in DB_VIEWER_USERS and DB_VIEWER_USERS[uname] == passwd:
            session.permanent = True
            session['is_db_viewer'] = True
            session['db_viewer_user'] = uname
            return redirect(url_for('db_viewer_page'))
        flash('Wrong username or password.')
    return render_template('db_viewer_login.html')

@app.route('/db-viewer')
def db_viewer_page():
    if not db_viewer_required():
        return redirect(url_for('db_viewer_login'))
    # reuse the same logic as admin_db_viewer but render standalone template
    PER_PAGE = 50
    tables = []
    try:
        with db.engine.connect() as conn:
            try:
                result = conn.execute(db.text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' ORDER BY table_name"
                ))
                table_names = [r[0] for r in result]
            except Exception:
                result = conn.execute(db.text(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                ))
                table_names = [r[0] for r in result]
            for tname in table_names:
                try:
                    cnt = conn.execute(db.text(f'SELECT COUNT(*) FROM "{tname}"')).scalar()
                except Exception:
                    cnt = '?'
                try:
                    try:
                        ccnt = conn.execute(db.text(
                            "SELECT COUNT(*) FROM information_schema.columns "
                            f"WHERE table_name='{tname}' AND table_schema='public'"
                        )).scalar()
                    except Exception:
                        ccnt = conn.execute(db.text(f'PRAGMA table_info("{tname}")')).rowcount
                except Exception:
                    ccnt = '?'
                tables.append({'name': tname, 'row_count': cnt, 'col_count': ccnt})
    except Exception as e:
        flash(f'DB error: {e}')

    selected = request.args.get('table', '')
    search = request.args.get('search', '').strip()
    page = max(1, int(request.args.get('page', 1)))
    columns = []; rows = []; total_rows = 0; total_pages = 1

    if selected:
        try:
            with db.engine.connect() as conn:
                try:
                    col_result = conn.execute(db.text(
                        "SELECT column_name FROM information_schema.columns "
                        f"WHERE table_name='{selected}' AND table_schema='public' "
                        "ORDER BY ordinal_position"
                    ))
                    columns = [r[0] for r in col_result]
                except Exception:
                    pragma = conn.execute(db.text(f'PRAGMA table_info("{selected}")')).fetchall()
                    columns = [r[1] for r in pragma]

                where = ''
                if search and columns:
                    clauses = ' OR '.join([f'CAST("{c}" AS TEXT) ILIKE :q' for c in columns])
                    where = f' WHERE {clauses}'
                params = {'q': f'%{search}%'} if search else {}
                try:
                    total_rows = conn.execute(db.text(f'SELECT COUNT(*) FROM "{selected}"' + where), params).scalar() or 0
                except Exception:
                    total_rows = 0
                total_pages = max(1, (total_rows + PER_PAGE - 1) // PER_PAGE)
                offset = (page - 1) * PER_PAGE
                try:
                    data = conn.execute(db.text(f'SELECT * FROM "{selected}"' + where + f' LIMIT {PER_PAGE} OFFSET {offset}'), params).fetchall()
                    rows = [list(r) for r in data]
                except Exception:
                    if search and columns:
                        clauses2 = ' OR '.join([f'CAST("{c}" AS TEXT) LIKE :q' for c in columns])
                        where2 = f' WHERE {clauses2}'
                        total_rows = conn.execute(db.text(f'SELECT COUNT(*) FROM "{selected}"' + where2), params).scalar() or 0
                        total_pages = max(1, (total_rows + PER_PAGE - 1) // PER_PAGE)
                        data = conn.execute(db.text(f'SELECT * FROM "{selected}"' + where2 + f' LIMIT {PER_PAGE} OFFSET {offset}'), params).fetchall()
                        rows = [list(r) for r in data]
        except Exception as e:
            flash(f'Error reading table: {e}')

    return render_template('db_viewer_page.html',
        tables=tables, selected=selected, columns=columns, rows=rows,
        total_rows=total_rows, page=page, total_pages=total_pages, search=search,
        viewer_user=session.get('db_viewer_user', ''))

@app.route('/db-viewer/logout')
def db_viewer_logout():
    session.pop('is_db_viewer', None)
    session.pop('db_viewer_user', None)
    return redirect(url_for('db_viewer_login'))

# ─────────────────────────────────────────────────────────────────────────────

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        if os.path.exists('admin_credentials.txt'):
            with open('admin_credentials.txt') as f:
                lines      = f.read().splitlines()
                saved_user = lines[0]
                saved_pass = lines[1]
        else:
            saved_user = 'admin'
            saved_pass = 'admin@yash@12345'

        if request.form['username'] == saved_user and request.form['password'] == saved_pass:
            session.permanent   = True
            session['is_admin'] = True
            return redirect(url_for('admin_dashboard'))
        flash('Wrong username or password.')
    return render_template('admin/login.html')


@app.route('/admin/logout')
def admin_logout():
    session.pop('is_admin', None)
    return redirect(url_for('admin_login'))


@app.route('/admin/db')
def admin_db_viewer():
    if not admin_required():
        return redirect(url_for('admin_login'))

    PER_PAGE = 50

    # List all tables with row count and column count
    tables = []
    try:
        with db.engine.connect() as conn:
            # Works for both SQLite and PostgreSQL
            try:
                result = conn.execute(db.text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' ORDER BY table_name"
                ))
                table_names = [r[0] for r in result]
            except Exception:
                # SQLite fallback
                result = conn.execute(db.text(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                ))
                table_names = [r[0] for r in result]

            for tname in table_names:
                try:
                    cnt = conn.execute(db.text(f'SELECT COUNT(*) FROM "{tname}"')).scalar()
                except Exception:
                    cnt = '?'
                try:
                    try:
                        ccnt = conn.execute(db.text(
                            "SELECT COUNT(*) FROM information_schema.columns "
                            f"WHERE table_name='{tname}' AND table_schema='public'"
                        )).scalar()
                    except Exception:
                        ccnt = conn.execute(db.text(f'PRAGMA table_info("{tname}")')).rowcount
                except Exception:
                    ccnt = '?'
                tables.append({'name': tname, 'row_count': cnt, 'col_count': ccnt})
    except Exception as e:
        flash(f'DB error: {e}')

    selected   = request.args.get('table', '')
    search     = request.args.get('search', '').strip()
    page       = max(1, int(request.args.get('page', 1)))
    columns    = []
    rows       = []
    total_rows = 0
    total_pages = 1

    if selected:
        try:
            with db.engine.connect() as conn:
                # Get columns
                try:
                    col_result = conn.execute(db.text(
                        "SELECT column_name FROM information_schema.columns "
                        f"WHERE table_name='{selected}' AND table_schema='public' "
                        "ORDER BY ordinal_position"
                    ))
                    columns = [r[0] for r in col_result]
                except Exception:
                    pragma = conn.execute(db.text(f'PRAGMA table_info("{selected}")')).fetchall()
                    columns = [r[1] for r in pragma]

                # Build query with optional search
                where = ''
                if search and columns:
                    clauses = ' OR '.join([f'CAST("{c}" AS TEXT) ILIKE :q' for c in columns])
                    where = f' WHERE {clauses}'

                params = {'q': f'%{search}%'} if search else {}

                try:
                    total_rows = conn.execute(
                        db.text(f'SELECT COUNT(*) FROM "{selected}"' + where), params
                    ).scalar() or 0
                except Exception:
                    total_rows = 0

                total_pages = max(1, (total_rows + PER_PAGE - 1) // PER_PAGE)
                offset = (page - 1) * PER_PAGE

                try:
                    data = conn.execute(
                        db.text(f'SELECT * FROM "{selected}"' + where +
                                f' LIMIT {PER_PAGE} OFFSET {offset}'), params
                    ).fetchall()
                    rows = [list(r) for r in data]
                except Exception:
                    # SQLite doesn't have ILIKE — retry with LIKE
                    if search and columns:
                        clauses2 = ' OR '.join([f'CAST("{c}" AS TEXT) LIKE :q' for c in columns])
                        where2 = f' WHERE {clauses2}'
                        total_rows = conn.execute(
                            db.text(f'SELECT COUNT(*) FROM "{selected}"' + where2), params
                        ).scalar() or 0
                        total_pages = max(1, (total_rows + PER_PAGE - 1) // PER_PAGE)
                        data = conn.execute(
                            db.text(f'SELECT * FROM "{selected}"' + where2 +
                                    f' LIMIT {PER_PAGE} OFFSET {offset}'), params
                        ).fetchall()
                        rows = [list(r) for r in data]
        except Exception as e:
            flash(f'Error reading table: {e}')

    return render_template('admin/db_viewer.html',
        tables=tables, selected=selected,
        columns=columns, rows=rows,
        total_rows=total_rows, page=page,
        total_pages=total_pages, search=search)


@app.route('/admin/change-password', methods=['GET', 'POST'])
def admin_change_password():
    if not admin_required():
        return redirect(url_for('admin_login'))

    if request.method == 'POST':
        with open('admin_credentials.txt', 'w') as f:
            f.write(f"{request.form['username']}\n{request.form['password']}")
        session.pop('is_admin', None)
        flash('Password changed. Please log in with new credentials.')
        return redirect(url_for('admin_login'))

    return render_template('admin/change_password.html')


@app.route('/admin')
def admin_dashboard():
    if not admin_required():
        return redirect(url_for('admin_login'))

    stats = {
        'products' : Product.query.filter_by(is_active=True).count(),
        'orders'   : Order.query.count(),
        'users'    : User.query.count(),
        'revenue'  : db.session.query(db.func.sum(Order.total_amount)).scalar() or 0,
    }
    recent_orders = Order.query.order_by(Order.created_at.desc()).limit(5).all()
    return render_template('admin/dashboard.html', stats=stats, recent_orders=recent_orders)


@app.route('/admin/products')
def admin_products():
    if not admin_required():
        return redirect(url_for('admin_login'))
    products = Product.query.filter(Product.deleted_at == None).all()
    return render_template('admin/products.html', products=products)


@app.route('/admin/products/add', methods=['GET', 'POST'])
def admin_add_product():
    if not admin_required():
        return redirect(url_for('admin_login'))

    if request.method == 'POST':
        name        = request.form['name']
        description = request.form.get('description', '')
        price       = float(request.form['price'])
        stock       = int(request.form.get('stock', 10))

        compare_price = request.form.get('compare_price')
        cat   = get_or_create_category(request.form.get('category', '').strip() or 'General')
        brand = get_or_create_brand(request.form.get('brand', '').strip() or None)

        slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
        base = slug
        i = 0
        while Product.query.filter_by(slug=slug).first():
            i += 1
            slug = f"{base}-{i}"

        product = Product(
            category_id       = cat.category_id,
            brand_id          = brand.brand_id if brand else None,
            name              = name,
            slug              = slug,
            description       = description,
            short_description = request.form.get('short_description', ''),
        )
        db.session.add(product)
        db.session.flush()

        for i in range(1, 5):
            file = request.files.get(f'image_file_{i}')
            url_input = request.form.get(f'image_url_{i}', '').strip()
            img_url = ''
            if file and allowed_file(file.filename):
                filename = secure_filename(file.filename)
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
                img_url = f'/static/images/{filename}'
            elif url_input:
                img_url = url_input
            if img_url:
                db.session.add(ProductImage(
                    product_id=product.product_id, url=img_url,
                    alt_text=name, is_primary=(i == 1)
                ))

        sku = (request.form.get('sku', '').strip() or
               f"SKU-{product.product_id[:8].upper()}")
        if ProductVariant.query.filter_by(sku=sku).first():
            sku = f"{sku}-{product.product_id[:4]}"

        variant = ProductVariant(
            product_id    = product.product_id,
            sku           = sku,
            price         = price,
            compare_price = float(compare_price) if compare_price else None,
        )
        db.session.add(variant)
        db.session.flush()

        wh = get_or_create_warehouse()
        db.session.add(Inventory(
            variant_id=variant.variant_id, warehouse_id=wh.warehouse_id,
            quantity=stock, reserved=0
        ))

        db.session.commit()
        flash('Product added.')
        return redirect(url_for('admin_products'))

    return render_template('admin/product_form.html', product=None)


@app.route('/admin/products/edit/<product_id>', methods=['GET', 'POST'])
def admin_edit_product(product_id):
    if not admin_required():
        return redirect(url_for('admin_login'))

    product = Product.query.filter_by(product_id=product_id).first_or_404()
    variant = product.default_variant

    if request.method == 'POST':
        cat   = get_or_create_category(request.form.get('category', '').strip() or 'General')
        brand = get_or_create_brand(request.form.get('brand', '').strip() or None)

        product.name              = request.form['name']
        product.description       = request.form.get('description', '')
        product.short_description = request.form.get('short_description', '')
        product.category_id       = cat.category_id
        product.brand_id          = brand.brand_id if brand else None

        compare_price = request.form.get('compare_price')

        if variant:
            variant.price         = float(request.form['price'])
            variant.compare_price = float(compare_price) if compare_price else None
            new_sku = request.form.get('sku', '').strip()
            if new_sku and new_sku != variant.sku:
                if not ProductVariant.query.filter(
                    ProductVariant.sku == new_sku,
                    ProductVariant.variant_id != variant.variant_id
                ).first():
                    variant.sku = new_sku
        else:
            sku = (request.form.get('sku', '').strip() or
                   f"SKU-{product.product_id[:8].upper()}")
            v = ProductVariant(
                product_id    = product.product_id,
                sku           = sku,
                price         = float(request.form['price']),
                compare_price = float(compare_price) if compare_price else None,
            )
            db.session.add(v)
            db.session.flush()
            wh = get_or_create_warehouse()
            db.session.add(Inventory(
                variant_id=v.variant_id, warehouse_id=wh.warehouse_id,
                quantity=int(request.form.get('stock', 10)), reserved=0
            ))

        # Update stock on inventory
        if variant:
            inv = Inventory.query.filter_by(variant_id=variant.variant_id).first()
            if inv:
                inv.quantity = int(request.form.get('stock', inv.quantity))
            else:
                wh = get_or_create_warehouse()
                db.session.add(Inventory(
                    variant_id=variant.variant_id, warehouse_id=wh.warehouse_id,
                    quantity=int(request.form.get('stock', 10)), reserved=0
                ))

        existing_imgs = ProductImage.query.filter_by(product_id=product.product_id)\
                            .order_by(ProductImage.is_primary.desc()).all()

        for i in range(1, 5):
            img_record = existing_imgs[i-1] if len(existing_imgs) >= i else None

            if request.form.get(f'delete_image_{i}') == '1' and img_record:
                db.session.delete(img_record)
                continue

            file = request.files.get(f'image_file_{i}')
            url_input = request.form.get(f'image_url_{i}', '').strip()
            new_url = ''
            if file and allowed_file(file.filename):
                filename = secure_filename(file.filename)
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
                new_url = f'/static/images/{filename}'
            elif url_input:
                new_url = url_input

            if new_url:
                if img_record:
                    img_record.url = new_url
                else:
                    db.session.add(ProductImage(
                        product_id=product.product_id, url=new_url,
                        alt_text=product.name, is_primary=(i == 1)
                    ))

        db.session.commit()
        flash('Product updated.')
        return redirect(url_for('admin_products'))

    return render_template('admin/product_form.html', product=product)


@app.route('/admin/products/delete/<product_id>')
def admin_delete_product(product_id):
    if not admin_required():
        return redirect(url_for('admin_login'))

    product = Product.query.filter_by(product_id=product_id).first_or_404()
    product.is_active  = False
    product.deleted_at = db.func.now()
    db.session.commit()
    flash('Product deleted.')
    return redirect(url_for('admin_products'))


@app.route('/admin/orders')
def admin_orders():
    if not admin_required():
        return redirect(url_for('admin_login'))
    all_orders = Order.query.order_by(Order.created_at.desc()).all()
    return render_template('admin/orders.html', orders=all_orders)


@app.route('/admin/orders/status/<order_id>', methods=['POST'])
def admin_update_status(order_id):
    if not admin_required():
        return redirect(url_for('admin_login'))

    order          = Order.query.filter_by(order_id=order_id).first_or_404()
    prev_status    = order.status
    order.status   = request.form['status']
    db.session.add(OrderStatusHistory(
        order_id        = order.order_id,
        status          = order.status,
        previous_status = prev_status,
        note            = f'Status changed by admin',
    ))
    db.session.commit()
    flash(f'Order {order.order_number} updated to {order.status}.')
    return redirect(url_for('admin_orders'))


@app.route('/admin/users')
def admin_users():
    if not admin_required():
        return redirect(url_for('admin_login'))
    users = User.query.filter(User.deleted_at == None).all()
    return render_template('admin/users.html', users=users)


@app.route('/admin/users/delete/<user_id>', methods=['POST'])
def admin_delete_user(user_id):
    if not admin_required():
        return redirect(url_for('admin_login'))

    user = User.query.filter_by(user_id=user_id).first_or_404()
    # Soft delete
    user.deleted_at = db.func.now()
    user.is_active  = False
    db.session.commit()
    flash(f'User {user.full_name} deactivated.')
    return redirect(url_for('admin_users'))


# ═════════════════════════════════════════════════════════════════════════════
#  STARTUP
# ═════════════════════════════════════════════════════════════════════════════

with app.app_context():
    # Fix wishlist table columns if they are still integer type (old schema)
    # Drop and recreate so db.create_all() builds it with the correct VARCHAR(36) cols
    with db.engine.connect() as _conn:
        try:
            # Check column type — if it returns a row then it's still integer
            _r = _conn.execute(db.text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name='wishlist' AND column_name='product_id' "
                "AND data_type='integer'"
            )).fetchone()
            if _r:
                _conn.execute(db.text('DROP TABLE IF EXISTS wishlist CASCADE'))
                _conn.commit()
                app.logger.info('Dropped old integer-typed wishlist table for recreation')
        except Exception:
            pass  # SQLite or table doesn't exist yet — fine

    db.create_all()

    # Add new columns to user_addresses if they don't exist yet (PostgreSQL only)
    with db.engine.connect() as _conn:
        for _col, _type in [('addr_type', 'VARCHAR(20)'), ('company', 'VARCHAR(200)'), ('label', 'VARCHAR(100)')]:
            try:
                _exists = _conn.execute(db.text(
                    "SELECT 1 FROM information_schema.columns "
                    f"WHERE table_name='user_addresses' AND column_name='{_col}'"
                )).fetchone()
                if not _exists:
                    _conn.execute(db.text(f'ALTER TABLE user_addresses ADD COLUMN {_col} {_type}'))
                    _conn.commit()
                    app.logger.info(f'Added column {_col} to user_addresses')
            except Exception:
                pass

    migrate_old_data()
    # Mark existing unverified users (no token) as verified so they aren't locked out
    User.query.filter_by(verify_token=None, is_verified=False).update({'is_verified': True})
    db.session.commit()
    seed_products()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=10000)
