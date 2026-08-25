import os
import hmac
import smtplib
import sqlite3
import uuid
import re
from functools import wraps
from io import BytesIO
from urllib.parse import urlparse
from datetime import datetime, timezone
from email.message import EmailMessage

from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
from PIL import Image, UnidentifiedImageError
from werkzeug.middleware.proxy_fix import ProxyFix

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, '.env'))
UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER', os.path.join(BASE_DIR, 'static', 'uploads'))
DB_PATH = os.path.join(BASE_DIR, 'fayyaconnect.db')
ALLOWED_IMAGE_FORMATS = {'PNG': 'png', 'JPEG': 'jpg', 'WEBP': 'webp'}
EMAIL_RE = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
Image.MAX_IMAGE_PIXELS = 20_000_000

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY') or 'development-only-change-me'
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///' + DB_PATH).replace('postgres://', 'postgresql://', 1)
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = os.environ.get('SESSION_COOKIE_SECURE', '').lower() == 'true'
app.config['PERMANENT_SESSION_LIFETIME'] = 60 * 60 * 8
app.config['PREFERRED_URL_SCHEME'] = 'https' if app.config['SESSION_COOKIE_SECURE'] else 'http'
if os.environ.get('TRUST_PROXY', '').lower() == 'true':
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

db = SQLAlchemy(app)


class Doctor(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    full_name = db.Column(db.String(120), nullable=False)
    title = db.Column(db.String(60), default='MD')
    specialty = db.Column(db.String(120), nullable=False)
    clinic = db.Column(db.String(180), default='')
    city = db.Column(db.String(100), nullable=False)
    state = db.Column(db.String(80), nullable=False)
    languages = db.Column(db.String(250), default='Afaan Oromo, English')
    oromo_level = db.Column(db.String(50), default='Fluent')
    telehealth = db.Column(db.Boolean, default=False)
    accepting = db.Column(db.Boolean, default=True)
    bio = db.Column(db.Text, default='')
    phone = db.Column(db.String(50), default='')
    website = db.Column(db.String(255), default='')
    license_state = db.Column(db.String(80), default='')
    license_number = db.Column(db.String(100), default='')
    verified = db.Column(db.Boolean, default=False)
    photo = db.Column(db.String(255), default='')

    # Verification workflow fields. Existing databases are migrated at startup.
    verification_status = db.Column(db.String(30), default='draft')
    admin_notes = db.Column(db.Text, default='')
    submitted_at = db.Column(db.String(50), default='')
    reviewed_at = db.Column(db.String(50), default='')

    @property
    def is_public(self):
        return self.verification_status == 'approved' and bool(self.verified)

    def missing_required_fields(self):
        required = {
            'Professional photo': self.photo,
            'Full name': self.full_name,
            'Professional title': self.title,
            'Specialty': self.specialty,
            'Clinic / practice': self.clinic,
            'City': self.city,
            'State': self.state,
            'Languages': self.languages,
            'Biography': self.bio,
            'License state': self.license_state,
            'License number': self.license_number,
        }
        return [label for label, value in required.items() if not str(value or '').strip()]


def utc_now_text():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def logged_in_doctor():
    doctor_id = session.get('doctor_id')
    return db.session.get(Doctor, doctor_id) if doctor_id else None


def admin_is_logged_in():
    return bool(session.get('admin_logged_in'))


def admin_is_configured():
    return bool(
        os.environ.get('ADMIN_EMAIL')
        and (os.environ.get('ADMIN_PASSWORD_HASH') or os.environ.get('ADMIN_PASSWORD'))
    )


def email_is_configured():
    return bool(
        os.environ.get('SMTP_HOST')
        and os.environ.get('SMTP_USERNAME')
        and os.environ.get('SMTP_PASSWORD')
        and os.environ.get('FROM_EMAIL')
    )


@app.context_processor
def inject_user():
    doctor = logged_in_doctor()
    return {
        'logged_in_doctor': doctor,
        'admin_logged_in': admin_is_logged_in(),
        'email_delivery_ready': email_is_configured(),
        'admin_ready': admin_is_configured(),
    }


def send_notification(to_email, subject, body):
    if not email_is_configured():
        return False

    host = os.environ.get('SMTP_HOST')
    port = int(os.environ.get('SMTP_PORT', '587'))
    username = os.environ.get('SMTP_USERNAME')
    password = os.environ.get('SMTP_PASSWORD')
    from_email = os.environ.get('FROM_EMAIL')
    from_name = os.environ.get('FROM_NAME', 'FayyaConnect')
    use_tls = os.environ.get('SMTP_USE_TLS', 'true').lower() == 'true'

    message = EmailMessage()
    message['Subject'] = subject
    message['From'] = f'{from_name} <{from_email}>'
    message['To'] = to_email
    message.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=15) as server:
            if use_tls:
                server.starttls()
            if username:
                server.login(username, password)
            server.send_message(message)
        return True
    except Exception as exc:
        app.logger.warning('Email notification could not be sent: %s', exc)
        return False


def save_photo(file):
    if not file or not file.filename:
        return ''

    name = secure_filename(file.filename)
    if not name:
        raise ValueError('Use PNG, JPG, JPEG, or WEBP.')
    data = file.read()
    if not data:
        raise ValueError('The selected image is empty.')
    try:
        image = Image.open(BytesIO(data))
        image.verify()
        image_format = image.format
    except (UnidentifiedImageError, OSError, SyntaxError):
        raise ValueError('The selected file is not a valid PNG, JPEG, or WEBP image.')
    if image_format not in ALLOWED_IMAGE_FORMATS:
        raise ValueError('Use PNG, JPG, JPEG, or WEBP.')
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    extension = ALLOWED_IMAGE_FORMATS[image_format]
    new_name = f'{uuid.uuid4().hex}.{extension}'
    with open(os.path.join(UPLOAD_FOLDER, new_name), 'wb') as saved:
        saved.write(data)
    return new_name


def delete_uploaded_photo(filename):
    if not filename:
        return
    path = os.path.join(UPLOAD_FOLDER, filename)
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            app.logger.warning('Could not remove uploaded photo %s', path)


def ensure_schema():
    """Add workflow columns to older local SQLite databases without deleting users."""
    if not os.path.exists(DB_PATH):
        return

    connection = sqlite3.connect(DB_PATH)
    try:
        columns = {
            row[1]
            for row in connection.execute('PRAGMA table_info(doctor)').fetchall()
        }
        additions = {
            'verification_status': "TEXT DEFAULT 'draft'",
            'admin_notes': "TEXT DEFAULT ''",
            'submitted_at': "TEXT DEFAULT ''",
            'reviewed_at': "TEXT DEFAULT ''",
        }
        for column, definition in additions.items():
            if column not in columns:
                connection.execute(f'ALTER TABLE doctor ADD COLUMN {column} {definition}')

        # Existing accounts from previous versions must not remain public automatically.
        connection.execute(
            "UPDATE doctor SET verification_status='draft', verified=0 "
            "WHERE verification_status IS NULL OR verification_status=''"
        )
        connection.commit()
    finally:
        connection.close()


def csrf_token():
    token = session.get('_csrf_token')
    if not token:
        token = uuid.uuid4().hex + uuid.uuid4().hex
        session['_csrf_token'] = token
    return token


@app.before_request
def protect_post_requests():
    if request.method == 'POST':
        expected = session.get('_csrf_token', '')
        supplied = request.form.get('_csrf_token', '') or request.headers.get('X-CSRF-Token', '')
        if not expected or not hmac.compare_digest(expected, supplied):
            abort(400, description='The form expired or was invalid. Please go back and try again.')


app.jinja_env.globals['csrf_token'] = csrf_token


def doctor_login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not logged_in_doctor():
            flash('Please log in.', 'error')
            return redirect(url_for('login', next=request.path))
        return view(*args, **kwargs)
    return wrapped


def admin_login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not admin_is_logged_in():
            return redirect(url_for('admin_login', next=request.path))
        return view(*args, **kwargs)
    return wrapped


def safe_next_url(default_endpoint):
    target = request.args.get('next', '')
    parsed = urlparse(target)
    if target.startswith('/') and not target.startswith('//') and not parsed.netloc:
        return target
    return url_for(default_endpoint)


def valid_website(value):
    if not value:
        return True
    parsed = urlparse(value)
    return parsed.scheme in {'http', 'https'} and bool(parsed.netloc)


def approved_license_conflict(doctor):
    if not doctor.license_state or not doctor.license_number:
        return None
    return Doctor.query.filter(
        Doctor.id != doctor.id,
        Doctor.verification_status == 'approved',
        Doctor.verified.is_(True),
        db.func.lower(Doctor.license_state) == doctor.license_state.lower(),
        db.func.lower(Doctor.license_number) == doctor.license_number.lower(),
    ).first()


def validate_production_config():
    if os.environ.get('FLASK_ENV', '').lower() != 'production':
        return
    problems = []
    if app.config['SECRET_KEY'] == 'development-only-change-me' or len(app.config['SECRET_KEY']) < 32:
        problems.append('SECRET_KEY must be a random value of at least 32 characters')
    if not admin_is_configured():
        problems.append('ADMIN_EMAIL and ADMIN_PASSWORD_HASH must be configured')
    if not app.config['SESSION_COOKIE_SECURE']:
        problems.append('SESSION_COOKIE_SECURE=true is required')
    if problems:
        raise RuntimeError('Unsafe production configuration: ' + '; '.join(problems))


@app.route('/')
def home():
    featured = Doctor.query.filter_by(
        verification_status='approved', verified=True
    ).order_by(Doctor.id.desc()).limit(4).all()
    return render_template('home.html', featured=featured)


@app.route('/doctors')
def doctors():
    specialty = request.args.get('specialty', '').strip()
    location = request.args.get('location', '').strip()
    language = request.args.get('language', '').strip()
    telehealth = request.args.get('telehealth', '')

    query = Doctor.query.filter_by(verification_status='approved', verified=True)

    if specialty:
        query = query.filter(Doctor.specialty.ilike(f'%{specialty}%'))
    if location:
        query = query.filter(
            db.or_(
                Doctor.city.ilike(f'%{location}%'),
                Doctor.state.ilike(f'%{location}%')
            )
        )
    if language:
        query = query.filter(Doctor.languages.ilike(f'%{language}%'))
    if telehealth == 'yes':
        query = query.filter(Doctor.telehealth.is_(True))

    rows = query.order_by(Doctor.full_name.asc()).all()
    return render_template(
        'doctors.html', doctors=rows, specialty=specialty,
        location=location, language=language, telehealth=telehealth
    )


@app.route('/doctor/<int:doctor_id>')
def doctor_profile(doctor_id):
    doctor = db.get_or_404(Doctor, doctor_id)
    current = logged_in_doctor()

    if not doctor.is_public:
        allowed = (current and current.id == doctor.id) or admin_is_logged_in()
        if not allowed:
            abort(404)

    return render_template('doctor_profile.html', doctor=doctor)


@app.route('/about')
def about():
    return render_template('about.html')


@app.route('/for-doctors')
def for_doctors():
    return render_template('for_doctors.html')


@app.route('/doctor/register', methods=['GET', 'POST'])
def register():
    if logged_in_doctor():
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        values = {
            key: request.form.get(key, '').strip()
            for key in ['full_name', 'specialty', 'city', 'state', 'email']
        }
        password = request.form.get('password', '')

        if not all(values.values()) or not password:
            flash('Complete all required account fields.', 'error')
            return render_template('register.html')

        if not EMAIL_RE.fullmatch(values['email']):
            flash('Enter a valid professional email address.', 'error')
            return render_template('register.html'), 400

        if len(password) < 12 or not re.search(r'[A-Za-z]', password) or not re.search(r'\d', password):
            flash('Password must be at least 12 characters and include a letter and a number.', 'error')
            return render_template('register.html')

        if any(len(values[key]) > limit for key, limit in {'full_name': 120, 'specialty': 120, 'city': 100, 'state': 80, 'email': 150}.items()):
            flash('One or more account fields are too long.', 'error')
            return render_template('register.html'), 400

        email = values['email'].lower()
        if Doctor.query.filter_by(email=email).first():
            flash('That email already has an account.', 'error')
            return render_template('register.html')

        doctor = Doctor(
            email=email,
            password_hash=generate_password_hash(password),
            full_name=values['full_name'],
            title=request.form.get('title', 'MD').strip(),
            specialty=values['specialty'],
            city=values['city'],
            state=values['state'],
            languages=request.form.get('languages', 'Afaan Oromo, English').strip(),
            telehealth='telehealth' in request.form,
            verification_status='draft',
            verified=False,
        )

        db.session.add(doctor)
        db.session.commit()
        session['doctor_id'] = doctor.id

        send_notification(
            doctor.email,
            'Welcome to FayyaConnect',
            f'''Hello {doctor.full_name},\n\nYour FayyaConnect provider account has been created.\n\nYour profile is private until you complete the required professional information, submit it for verification, and it is approved.\n\n— FayyaConnect'''
        )

        flash('Account created. Your profile is private until it is completed and approved.', 'success')
        return redirect(url_for('edit_profile'))

    return render_template('register.html')


@app.route('/doctor/login', methods=['GET', 'POST'])
def login():
    if logged_in_doctor():
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        doctor = Doctor.query.filter_by(
            email=request.form.get('email', '').strip().lower()
        ).first()

        if not doctor or not check_password_hash(
            doctor.password_hash, request.form.get('password', '')
        ):
            flash('Incorrect email or password.', 'error')
            return render_template('login.html')

        session['doctor_id'] = doctor.id
        session.permanent = True
        session.pop('_csrf_token', None)
        flash('Welcome back.', 'success')
        return redirect(safe_next_url('dashboard'))

    return render_template('login.html')


@app.route('/doctor/logout', methods=['POST'])
def logout():
    session.clear()
    flash('Logged out.', 'success')
    return redirect(url_for('home'))


@app.route('/doctor/dashboard')
@doctor_login_required
def dashboard():
    doctor = logged_in_doctor()

    missing = doctor.missing_required_fields()
    return render_template('dashboard.html', doctor=doctor, missing=missing)


@app.route('/doctor/profile/edit', methods=['GET', 'POST'])
@doctor_login_required
def edit_profile():
    doctor = logged_in_doctor()

    if request.method == 'POST':
        was_approved = doctor.verification_status == 'approved'

        doctor.full_name = request.form.get('full_name', '').strip()
        doctor.title = request.form.get('title', '').strip()
        doctor.specialty = request.form.get('specialty', '').strip()
        doctor.clinic = request.form.get('clinic', '').strip()
        doctor.city = request.form.get('city', '').strip()
        doctor.state = request.form.get('state', '').strip()
        doctor.languages = request.form.get('languages', '').strip()
        doctor.oromo_level = request.form.get('oromo_level', '').strip()
        doctor.telehealth = 'telehealth' in request.form
        doctor.accepting = 'accepting' in request.form
        doctor.bio = request.form.get('bio', '').strip()
        doctor.phone = request.form.get('phone', '').strip()
        doctor.website = request.form.get('website', '').strip()
        doctor.license_state = request.form.get('license_state', '').strip()
        doctor.license_number = request.form.get('license_number', '').strip()

        if not valid_website(doctor.website):
            db.session.rollback()
            flash('Practice website must begin with http:// or https:// and include a valid host.', 'error')
            return render_template('edit_profile.html', doctor=doctor), 400

        try:
            new_photo = save_photo(request.files.get('photo'))
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), 'error')
            return render_template('edit_profile.html', doctor=doctor)

        if new_photo:
            delete_uploaded_photo(doctor.photo)
            doctor.photo = new_photo

        # Approved profiles are pulled from the public directory after edits until re-reviewed.
        if was_approved:
            doctor.verification_status = 'draft'
            doctor.verified = False
            doctor.admin_notes = ''
            doctor.reviewed_at = ''
            flash('Changes saved. Because this profile was previously approved, it is private until re-approved.', 'success')
        elif doctor.verification_status in {'pending', 'rejected'}:
            doctor.verification_status = 'draft'
            doctor.verified = False
            doctor.admin_notes = ''
            doctor.reviewed_at = ''
            flash('Changes saved. Review your profile and submit it for verification when ready.', 'success')
        else:
            flash('Profile saved. It remains private until you submit it for verification.', 'success')

        db.session.commit()

        send_notification(
            doctor.email,
            'Your FayyaConnect profile was updated',
            f'''Hello {doctor.full_name},\n\nYour FayyaConnect provider profile was updated.\n\nYour current verification status is: {doctor.verification_status.title()}.\n\n— FayyaConnect'''
        )
        return redirect(url_for('dashboard'))

    return render_template('edit_profile.html', doctor=doctor)


@app.route('/doctor/profile/submit', methods=['POST'])
@doctor_login_required
def submit_profile():
    doctor = logged_in_doctor()

    missing = doctor.missing_required_fields()
    if missing:
        flash('Complete all required profile fields before submitting for verification.', 'error')
        return redirect(url_for('dashboard'))

    if doctor.verification_status == 'approved':
        flash('Your profile is already approved and public.', 'success')
        return redirect(url_for('dashboard'))
    if doctor.verification_status == 'pending':
        flash('Your profile is already waiting for review.', 'success')
        return redirect(url_for('dashboard'))

    doctor.verification_status = 'pending'
    doctor.verified = False
    doctor.submitted_at = utc_now_text()
    doctor.reviewed_at = ''
    doctor.admin_notes = ''
    db.session.commit()

    send_notification(
        doctor.email,
        'FayyaConnect verification submission received',
        f'''Hello {doctor.full_name},\n\nYour provider profile was submitted for verification. It remains private while the submission is reviewed.\n\nYou will receive another notification after a decision is made.\n\n— FayyaConnect'''
    )

    flash('Profile submitted for verification. It will stay private until approved.', 'success')
    return redirect(url_for('dashboard'))


@app.route('/doctor/account/delete', methods=['GET', 'POST'])
@doctor_login_required
def delete_account():
    doctor = logged_in_doctor()

    if request.method == 'POST':
        password = request.form.get('password', '')
        confirmation = request.form.get('confirmation', '').strip().upper()

        if not check_password_hash(doctor.password_hash, password):
            flash('Your password is incorrect. The account was not deleted.', 'error')
            return render_template('delete_account.html', doctor=doctor)

        if confirmation != 'DELETE':
            flash('Type DELETE exactly to confirm.', 'error')
            return render_template('delete_account.html', doctor=doctor)

        email = doctor.email
        full_name = doctor.full_name
        photo = doctor.photo

        db.session.delete(doctor)
        db.session.commit()
        delete_uploaded_photo(photo)
        session.clear()

        send_notification(
            email,
            'Your FayyaConnect account was deleted',
            f'''Hello {full_name},\n\nYour FayyaConnect provider account and directory profile were deleted.\n\n— FayyaConnect'''
        )

        flash('Your provider account and profile have been deleted.', 'success')
        return redirect(url_for('home'))

    return render_template('delete_account.html', doctor=doctor)


@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if admin_is_logged_in():
        return redirect(url_for('admin_dashboard'))

    if request.method == 'POST':
        if not admin_is_configured():
            flash('Admin login is not configured. Set ADMIN_EMAIL and ADMIN_PASSWORD first.', 'error')
            return render_template('admin_login.html')

        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        expected_email = os.environ.get('ADMIN_EMAIL', '').strip().lower()
        password_hash = os.environ.get('ADMIN_PASSWORD_HASH', '')
        password_ok = check_password_hash(password_hash, password) if password_hash else hmac.compare_digest(password, os.environ.get('ADMIN_PASSWORD', ''))
        if not hmac.compare_digest(email, expected_email) or not password_ok:
            flash('Incorrect admin email or password.', 'error')
            return render_template('admin_login.html')

        session['admin_logged_in'] = True
        session.permanent = True
        session.pop('_csrf_token', None)
        flash('Admin access granted.', 'success')
        return redirect(url_for('admin_dashboard'))

    return render_template('admin_login.html')


@app.route('/admin/logout', methods=['POST'])
def admin_logout():
    session.clear()
    flash('Admin logged out.', 'success')
    return redirect(url_for('home'))


@app.route('/admin')
@admin_login_required
def admin_dashboard():

    pending = Doctor.query.filter_by(verification_status='pending').order_by(Doctor.id.asc()).all()
    approved = Doctor.query.filter_by(verification_status='approved', verified=True).order_by(Doctor.full_name.asc()).all()
    rejected = Doctor.query.filter_by(verification_status='rejected').order_by(Doctor.id.desc()).limit(20).all()
    return render_template('admin_dashboard.html', pending=pending, approved=approved, rejected=rejected)


@app.route('/admin/doctor/<int:doctor_id>/review')
@admin_login_required
def admin_review(doctor_id):
    doctor = db.get_or_404(Doctor, doctor_id)
    return render_template('admin_review.html', doctor=doctor, missing=doctor.missing_required_fields(), license_conflict=approved_license_conflict(doctor))


@app.route('/admin/doctor/<int:doctor_id>/approve', methods=['POST'])
@admin_login_required
def admin_approve(doctor_id):
    doctor = db.get_or_404(Doctor, doctor_id)
    if doctor.verification_status != 'pending':
        flash('Only a submitted profile that is pending review can be approved.', 'error')
        return redirect(url_for('admin_review', doctor_id=doctor.id))
    if approved_license_conflict(doctor):
        flash('This license is already attached to an approved provider. Resolve the conflict before approval.', 'error')
        return redirect(url_for('admin_review', doctor_id=doctor.id))
    missing = doctor.missing_required_fields()
    if missing:
        flash('This profile is incomplete and cannot be approved.', 'error')
        return redirect(url_for('admin_review', doctor_id=doctor.id))

    doctor.verification_status = 'approved'
    doctor.verified = True
    doctor.admin_notes = request.form.get('admin_notes', '').strip()
    doctor.reviewed_at = utc_now_text()
    db.session.commit()

    send_notification(
        doctor.email,
        'Your FayyaConnect profile was approved',
        f'''Hello {doctor.full_name},\n\nYour FayyaConnect provider profile was approved and is now visible in the public directory.\n\n— FayyaConnect'''
    )

    flash(f'{doctor.full_name} was approved and published.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/doctor/<int:doctor_id>/reject', methods=['POST'])
@admin_login_required
def admin_reject(doctor_id):
    doctor = db.get_or_404(Doctor, doctor_id)
    if doctor.verification_status != 'pending':
        flash('Only a submitted profile that is pending review can be returned for changes.', 'error')
        return redirect(url_for('admin_review', doctor_id=doctor.id))
    notes = request.form.get('admin_notes', '').strip()
    if not notes:
        flash('Add a reason before rejecting the submission.', 'error')
        return redirect(url_for('admin_review', doctor_id=doctor.id))

    doctor.verification_status = 'rejected'
    doctor.verified = False
    doctor.admin_notes = notes
    doctor.reviewed_at = utc_now_text()
    db.session.commit()

    send_notification(
        doctor.email,
        'Update on your FayyaConnect verification submission',
        f'''Hello {doctor.full_name},\n\nYour provider profile needs changes before it can be published.\n\nReviewer note:\n{notes}\n\nPlease sign in, update the profile, and submit again.\n\n— FayyaConnect'''
    )

    flash(f'{doctor.full_name} was returned for changes.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.errorhandler(413)
def too_large(error):
    flash('Image must be under 5 MB.', 'error')
    return redirect(url_for('edit_profile'))


@app.errorhandler(400)
def bad_request(error):
    return render_template('error.html', code=400, title='That request could not be completed', message=getattr(error, 'description', 'Please check the form and try again.')), 400


@app.errorhandler(404)
def not_found(error):
    return render_template('error.html', code=404, title='Page not found', message='The page is unavailable or is not public.'), 404


@app.errorhandler(500)
def server_error(error):
    db.session.rollback()
    return render_template('error.html', code=500, title='Something went wrong', message='Please try again later.'), 500


@app.after_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    return response


@app.route('/health')
def health():
    db.session.execute(db.text('SELECT 1'))
    return {'status': 'ok'}


def initialize_app():
    validate_production_config()
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    with app.app_context():
        db.create_all()
        if app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite:'):
            ensure_schema()


initialize_app()


if __name__ == '__main__':
    app.run(host=os.environ.get('HOST', '127.0.0.1'), port=int(os.environ.get('PORT', '5000')), debug=os.environ.get('FLASK_DEBUG', '').lower() == 'true')
